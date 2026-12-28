"""Installer tests use a fixture repository and a throwaway HOME with spaces."""
import importlib.util
import os
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ('delegate-work', 'review-fix-loop', 'hill-climb', 'catch-up', 'my-writing-style', 'gmail', 'whatsapp')
AGENTS = ('scout', 'worker', 'designer', 'advisor', 'reviewer')


class InstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / 'fixture repo'
        self.repo.mkdir()
        shutil.copy2(ROOT / 'install.sh', self.repo / 'install.sh')
        shutil.copytree(ROOT / 'hooks', self.repo / 'hooks', ignore=shutil.ignore_patterns('__pycache__'))
        self.write_repo('instructions/CLAUDE.md', 'fixture instructions\n')
        self.write_repo('instructions/AGENTS.md', 'shared rules\n')
        self.write_repo('instructions/modes/astra-led.md', 'fixture mode\n')
        self.write_repo('instructions/modes/neon-led.md', 'fixture mode\n')
        self.write_repo('instructions/modes/orchestration.md', 'fixture rules\n')
        for agent in AGENTS:
            self.write_repo(f'agents/{agent}.md', f'{agent}\n')
        for skill in SKILLS:
            self.write_repo(f'skills/{skill}/SKILL.md', f'{skill}\n')
        for tool in ('heavy', 'mac-gui-run', 'scratch-tidy', 'chrome-relaunch-when-quiet',
                     'chrome-show-window', 'mac-slot', 'openai-use', 'emulator-gate', 'op', 'vault-meta'):
            self.write_repo(f'bin/{tool}', '#!/bin/sh\nexit 99\n')
        self.home = self.base / 'home with spaces'
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home))

    def write_repo(self, relative, text):
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def install(self, *flags, script=None, ok=True):
        result = subprocess.run(
            ['/bin/bash', str(script or self.repo / 'install.sh'), *flags],
            env=self.env, text=True, capture_output=True, timeout=20)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def assert_link(self, relative, source):
        link = self.home / relative
        self.assertTrue(link.is_symlink(), link)
        self.assertEqual(os.readlink(link), str(self.repo / source))

    def test_default_links_and_idempotency(self):
        self.install()
        self.assert_link('.claude/CLAUDE.md', 'instructions/CLAUDE.md')
        self.assert_link('.claude/AGENTS.md', 'instructions/AGENTS.md')
        self.assert_link('.claude/hooks/agent_slot.py', 'hooks/agent_slot.py')
        self.assert_link('.claude/hooks/orchestration_mode.py', 'hooks/orchestration_mode.py')
        for agent in AGENTS:
            self.assert_link(f'.claude/agents/{agent}.md', f'agents/{agent}.md')
        for skill in SKILLS:
            self.assert_link(f'.claude/skills/{skill}', f'skills/{skill}')
        self.assertFalse((self.home / '.agents').exists())
        self.assertFalse((self.home / '.codex').exists())
        self.assertFalse((self.home / '.local').exists())
        rerun = self.install()
        self.assertTrue(all(line.startswith('ok ') for line in rerun.stdout.splitlines()))
        self.assertEqual(list(self.home.rglob('*.bak-*')), [])

    def test_file_and_directory_backups(self):
        conflict = self.home / '.claude/CLAUDE.md'
        conflict.parent.mkdir()
        conflict.write_text('keep file')
        directory = self.home / '.claude/skills/delegate-work'
        directory.mkdir(parents=True)
        (directory / 'old').write_text('keep directory')
        self.install()
        self.assert_link('.claude/CLAUDE.md', 'instructions/CLAUDE.md')
        self.assert_link('.claude/skills/delegate-work', 'skills/delegate-work')
        backups = list(conflict.parent.glob('CLAUDE.md.bak-*'))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r'^CLAUDE\.md\.bak-\d{8}-\d{6}$')
        self.assertEqual(backups[0].read_text(), 'keep file')
        saved_directory = list(directory.parent.glob('delegate-work.bak-*'))
        self.assertEqual(len(saved_directory), 1)
        self.assertEqual((saved_directory[0] / 'old').read_text(), 'keep directory')
        self.install()
        self.assertEqual(len(list(conflict.parent.glob('CLAUDE.md.bak-*'))), 1)

    def test_dry_run_changes_nothing(self):
        conflict = self.home / '.claude/CLAUDE.md'
        conflict.parent.mkdir()
        conflict.write_text('keep file')
        before = sorted(str(path.relative_to(self.home)) for path in self.home.rglob('*'))
        result = self.install('--dry-run', '--codex', '--with-heavy')
        self.assertIn('would back up', result.stdout)
        self.assertIn('would link', result.stdout)
        self.assertEqual(conflict.read_text(), 'keep file')
        after = sorted(str(path.relative_to(self.home)) for path in self.home.rglob('*'))
        self.assertEqual(before, after)
        self.assertFalse((self.home / '.agents').exists())

    def test_optional_links(self):
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{"keep": true}\n')
        self.install('--codex', '--with-heavy')
        for skill in SKILLS:
            self.assert_link(f'.agents/skills/{skill}', f'skills/{skill}')
        self.assert_link('.codex/AGENTS.md', 'instructions/AGENTS.md')
        self.assert_link('.local/bin/heavy', 'bin/heavy')
        self.assertEqual(settings.read_text(), '{"keep": true}\n')

    def test_dry_run_does_not_create_home(self):
        self.home.rmdir()
        self.install('--dry-run')
        self.assertFalse(self.home.exists())

    def test_discovers_additional_skills(self):
        self.write_repo('skills/extra skill/SKILL.md', 'extra\n')
        self.write_repo('skills/not-a-skill/README.md', 'ignore\n')
        self.install('--codex')
        self.assert_link('.claude/skills/extra skill', 'skills/extra skill')
        self.assert_link('.agents/skills/extra skill', 'skills/extra skill')
        self.assertFalse((self.home / '.claude/skills/not-a-skill').exists())

    def test_missing_source_aborts_before_touching_home(self):
        for relative, flags in (
            ('instructions/CLAUDE.md', ()),
            ('agents/reviewer.md', ()),
            ('bin/heavy', ('--with-heavy',)),
        ):
            with self.subTest(relative=relative):
                source = self.repo / relative
                content = source.read_text()
                source.unlink()
                result = self.install(*flags, ok=False)
                self.assertIn('Missing repo item', result.stderr)
                self.assertEqual(list(self.home.iterdir()), [])
                source.write_text(content)

    def test_no_skills_aborts_before_touching_home(self):
        shutil.rmtree(self.repo / 'skills')
        self.install(ok=False)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_replaces_directory_symlink_without_descending(self):
        target = self.base / 'untouched'
        target.mkdir()
        sentinel = target / 'sentinel'
        sentinel.write_text('safe')
        link = self.home / '.claude/skills/delegate-work'
        link.parent.mkdir(parents=True)
        link.symlink_to(target, target_is_directory=True)
        self.install()
        self.assertEqual(list(target.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(), 'safe')
        self.assert_link('.claude/skills/delegate-work', 'skills/delegate-work')

    def test_replaces_dangling_symlink(self):
        link = self.home / '.claude/CLAUDE.md'
        link.parent.mkdir()
        link.symlink_to(self.base / 'missing')
        self.install()
        self.assert_link('.claude/CLAUDE.md', 'instructions/CLAUDE.md')

    def test_refuses_parent_symlink_before_any_writes(self):
        target = self.base / 'untouched'
        target.mkdir()
        (self.home / '.claude').symlink_to(target, target_is_directory=True)
        result = self.install(ok=False)
        self.assertIn('parent symlink', result.stderr)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [self.home / '.claude'])

    def test_install_through_relative_symlink(self):
        entry = self.base / 'entry'
        entry.symlink_to(os.path.relpath(self.repo / 'install.sh', entry.parent))
        self.install(script=entry)
        self.assert_link('.claude/CLAUDE.md', 'instructions/CLAUDE.md')

    def test_no_gnu_only_link_flags(self):
        binary = self.base / 'commands'
        binary.mkdir()
        for command in ('ln', 'mv', 'readlink'):
            real = shutil.which(command)
            self.assertIsNotNone(real)
            shim = binary / command
            shim.write_text(
                '#!/bin/sh\nfor arg do\n'
                'case "$arg" in -*T*|-f) exit 97;; esac\ndone\n'
                f'exec "{real}" "$@"\n')
            shim.chmod(0o755)
        self.env['PATH'] = str(binary) + os.pathsep + self.env['PATH']
        self.install()

    def test_link_failure_restores_backup(self):
        binary = self.base / 'commands'
        binary.mkdir()
        shim = binary / 'ln'
        shim.write_text('#!/bin/sh\nexit 1\n')
        shim.chmod(0o755)
        self.env['PATH'] = str(binary) + os.pathsep + self.env['PATH']
        target = self.home / '.claude/CLAUDE.md'
        target.parent.mkdir()
        target.write_text('restore me')
        self.install(ok=False)
        self.assertEqual(target.read_text(), 'restore me')
        self.assertEqual(list(target.parent.glob('*.bak-*')), [])
        self.assertEqual(list(target.parent.glob('*.link-*')), [])

    def test_unknown_option_changes_nothing(self):
        result = self.install('--unknown', ok=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_t3_installs_instructions_and_merges_hooks(self):
        provider = '.t3/userdata/providers/antigravity/provider one'
        neon = self.home / provider / 'config/hooks.json'
        neon.parent.mkdir(parents=True)
        neon.write_text('{"custom": {"Stop": []}}')
        # The old link's target must survive: the parts replace the link itself.
        (self.home / '.gemini').mkdir()
        (self.home / '.gemini/AGENTS.md').write_text('my own rules')
        (self.home / 'old-rules.md').write_text('keep me')
        (self.home / '.gemini/GEMINI.md').symlink_to(self.home / 'old-rules.md')
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        existing = {'env': {'KEEP': 'yes'}, 'hooks': {'Stop': [{'hooks': [
            {'type': 'command', 'command': 'custom-hook'}]}]}}
        settings.write_text(json.dumps(existing))
        self.install('--t3')
        self.assert_link('.t3/codex-home/AGENTS.md', 'instructions/AGENTS.md')
        self.assert_link('.claude/agent-instructions', 'instructions')
        parts = [(self.home / provider / name).read_text() for name in ('GEMINI.md', 'AGENTS.md')]
        self.assertEqual(''.join(parts), 'shared rules\n')
        self.assertEqual(os.readlink(self.home / provider / 'AGENTS.md'), str(self.home / '.gemini/AGENTS.md'))
        self.assertEqual((self.home / 'old-rules.md').read_text(), 'keep me')
        # A user's own rule file is backed up before the parts replace it.
        self.assertEqual([path.read_text() for path in (self.home / '.gemini').glob('AGENTS.md.bak-*')],
                         ['my own rules'])
        self.assert_link(provider + '/config/skills/review-fix-loop', 'skills/review-fix-loop')
        # Neon's Stop hook rewrites a stale part and leaves current ones alone.
        (self.home / '.gemini/AGENTS.md').write_text('stale')
        current = (self.home / '.gemini/GEMINI.md').stat().st_mtime_ns
        subprocess.run(['python3', str(self.home / '.claude/hooks/gemini_rules.py')], env=self.env, check=True)
        self.assertEqual((self.home / '.gemini/AGENTS.md').read_text(), parts[1])
        self.assertEqual((self.home / '.gemini/GEMINI.md').stat().st_mtime_ns, current)
        self.assert_link('.local/bin/heavy', 'bin/heavy')
        self.assert_link('.local/bin/chrome-relaunch-when-quiet', 'bin/chrome-relaunch-when-quiet')
        for tool in ('mac-slot', 'openai-use'):
            self.assert_link(f'.local/bin/{tool}', f'bin/{tool}')
        self.assert_link('.agents/skills/delegate-work', 'skills/delegate-work')
        for hook in ('background_job_guard.py', 'orchestration_mode.py', 'signin_handoff_check.py',
                     'chrome_tab_cleanup_check.py', 'secret_file_guard.py', 'agent_slot.py', 'antigravity_idle_stop.py',
                     'scratch_delete_guard.py', 'placement_guard.py', 'gemini_rules.py'):
            self.assert_link(f'.claude/hooks/{hook}', f'hooks/{hook}')
        data = json.loads(settings.read_text())
        self.assertEqual(data['env'], existing['env'])
        self.assertEqual(data['hooks']['Stop'][0], existing['hooks']['Stop'][0])
        self.assertEqual(len(data['hooks']['Stop']), 2)
        self.assertIn("'", data['hooks']['Stop'][1]['hooks'][0]['command'])
        # The tab cleanup nudge reads Codex rollouts, so only Codex runs it.
        self.assertNotIn('chrome_tab_cleanup_check.py', json.dumps(data))
        self.assertTrue(data['hooks']['SubagentStart'][0]['hooks'][0]['command'].endswith("agent_slot.py' start"))
        for guard in ('secret_file_guard.py', 'scratch_delete_guard.py', 'placement_guard.py',
                      "orchestration_mode.py' --guard"):
            self.assertIn(guard, json.dumps(data['hooks']['PreToolUse']))
        for relative in ('.codex/hooks.json', '.t3/codex-home/hooks.json'):
            hooks = json.loads((self.home / relative).read_text())['hooks']
            # Group order keeps each registration's trusted key.
            self.assertEqual([group['hooks'][0]['command'].rsplit('/', 1)[-1].rstrip("'")
                              for group in hooks['PreToolUse']], ['secret_file_guard.py', 'scratch_delete_guard.py'])
            stop = hooks['Stop']
            self.assertEqual([len(item['hooks']) for item in stop], [1, 1])
            commands = [item['hooks'][0]['command'] for item in stop]
            self.assertEqual([command.rsplit('/', 1)[-1].rstrip("'") for command in commands],
                             ['signin_handoff_check.py', 'chrome_tab_cleanup_check.py'])
            self.assertTrue(all(command.startswith("python3 '") for command in commands))
        backup = list(settings.parent.glob('settings.json.bak-*'))
        self.assertEqual(len(backup), 1)
        self.assertEqual(json.loads(backup[0].read_text()), existing)
        before = settings.read_bytes()
        self.install('--t3')
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual(list(settings.parent.glob('settings.json.bak-*')), backup)
        merged = json.loads(neon.read_text())
        self.assertEqual(merged['custom'], {'Stop': []})
        self.assertEqual(len(merged['idle-stop']['Stop']), 1)
        self.assertIn('antigravity_idle_stop.py', merged['idle-stop']['Stop'][0]['command'])
        self.assertIn('gemini_rules.py', merged['rules-refresh']['Stop'][0]['command'])
        scratch = merged['scratch-delete']['PreToolUse'][0]
        self.assertEqual(scratch['matcher'], 'run_command')
        self.assertTrue(scratch['hooks'][0]['command'].startswith("python3 '"))
        self.assertEqual(len(list(neon.parent.glob('hooks.json.bak-*'))), 1)

    def test_codex_trust_covers_only_starter_hooks(self):
        spec = importlib.util.spec_from_file_location('codex_hook_trust', ROOT / 'hooks/codex_hook_trust.py')
        trust = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(trust)
        hooks = os.path.expanduser('~/.claude/hooks/')
        self.assertTrue(trust.ours('python3 ' + shlex.quote(hooks + 'scratch_delete_guard.py')))
        self.assertTrue(trust.ours('python3 ~/.claude/hooks/secret_file_guard.py'))
        for command in ('python3 ' + hooks + 'my_hook.py', 'python3 /tmp/secret_file_guard.py',
                        'python3 ~/.claude/hooks/secret_file_guard.py; true'):
            self.assertFalse(trust.ours(command), command)

    def test_gemini_rules_split_at_headings_within_the_limit(self):
        spec = importlib.util.spec_from_file_location('gemini_rules', ROOT / 'hooks/gemini_rules.py')
        rules = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rules)
        section = '## A\n' + 'x' * 15000 + '\n'
        self.assertEqual(rules.split('intro\n' + section + section), ['intro\n' + section, section])
        self.assertEqual(rules.split('short\n'), ['short\n', ''])
        with self.assertRaises(SystemExit):
            rules.split(section * 4)
        # The real rules still fit Antigravity's two files.
        self.assertEqual(len(rules.split((ROOT / 'instructions/AGENTS.md').read_text())), 2)

    def test_t3_rules_and_op_require_opt_in(self):
        rules = self.home / '.codex/rules'
        rules.mkdir(parents=True)
        shared = self.home / '.t3/codex-home/rules'
        local = self.home / '.local/bin/op'
        local.parent.mkdir(parents=True)
        local.write_text('original')
        self.install('--t3')
        self.assertFalse(shared.exists())
        self.assertEqual(local.read_text(), 'original')
        self.install('--t3', '--with-codex-rules', '--with-op')
        self.assertEqual(shared.resolve(), rules)
        self.assert_link('.local/bin/op', 'bin/op')
        self.assertEqual(next(local.parent.glob('op.bak-*')).read_text(), 'original')
        shared.unlink()
        shared.mkdir()
        self.install('--t3', '--with-codex-rules')
        self.assertFalse(shared.is_symlink())

    @unittest.skipUnless(sys.platform == 'linux', 'only Linux gates the emulator')
    def test_gates_the_android_emulator_again_after_an_sdk_update(self):
        self.install('--with-emulator-gate', ok=False)
        self.assertEqual(list(self.home.iterdir()), [])
        emulator = self.home / 'Android/Sdk/emulator/emulator'
        emulator.parent.mkdir(parents=True)
        for version in ('one', 'two'):
            emulator.unlink(missing_ok=True)
            emulator.write_text(version)
            self.install('--t3')
            self.install('--with-emulator-gate', '--dry-run')
            self.assertEqual(emulator.read_text(), version)
            self.install('--with-emulator-gate')
            self.assert_link('Android/Sdk/emulator/emulator', 'bin/emulator-gate')
            self.assertEqual(emulator.with_name('emulator.real').read_text(), version)
        self.assertIn(f'ok {emulator}', self.install('--with-emulator-gate').stdout)
        # A moved checkout relinks; someone else's launcher link stays.
        emulator.unlink()
        emulator.symlink_to('/old checkout/bin/emulator-gate')
        self.install('--with-emulator-gate')
        self.assert_link('Android/Sdk/emulator/emulator', 'bin/emulator-gate')
        emulator.unlink()
        emulator.symlink_to(emulator.with_name('emulator.real'))
        self.assertIn('not the gate', self.install('--with-emulator-gate', ok=False).stderr)
        self.assertEqual(os.readlink(emulator), str(emulator.with_name('emulator.real')))

    def test_hooks_are_opt_in(self):
        self.install('--with-hooks')
        self.assertTrue((self.home / '.claude/settings.json').exists())
        self.assertFalse((self.home / '.codex').exists())
        self.assertFalse((self.home / '.t3').exists())

    def test_codex_hook_upgrade_keeps_one_entry_per_hook(self):
        template = self.repo / 'hooks/codex-hooks.json'
        current = template.read_text()
        template.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{
            'type': 'command', 'command': 'python3 ~/.claude/hooks/signin_handoff_check.py',
            'timeout': 5}]}]}}))
        self.install('--codex', '--with-hooks')
        template.write_text(current)
        self.install('--codex', '--with-hooks')
        stop = json.loads((self.home / '.codex/hooks.json').read_text())['hooks']['Stop']
        names = [hook['command'].rsplit('/', 1)[-1].rstrip("'") for item in stop for hook in item['hooks']]
        self.assertEqual(sorted(names), ['chrome_tab_cleanup_check.py', 'signin_handoff_check.py'])

    def test_t3_dry_run_writes_nothing(self):
        result = self.install('--t3', '--dry-run')
        self.assertIn('would merge hooks', result.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_invalid_config_aborts_before_any_links(self):
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        for text in ('{broken', '[]', '{"hooks": []}', '{"hooks": {"Stop": {}}}'):
            settings.write_text(text)
            self.install('--t3', ok=False)
            self.assertEqual(settings.read_text(), text)
            self.assertEqual(list(self.home.rglob('*')), [settings.parent, settings])

    def test_config_symlinks_and_parent_symlinks_are_refused(self):
        external = self.base / 'external'
        external.mkdir()
        saved = external / 'saved.json'
        saved.write_text('{}')
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        settings.symlink_to(saved)
        self.install('--t3', ok=False)
        self.assertEqual(saved.read_text(), '{}')
        self.assertFalse((self.home / '.agents').exists())
        settings.unlink()
        (self.home / '.t3').symlink_to(external)
        self.install('--t3', ok=False)
        self.assertEqual(list(external.iterdir()), [saved])
        self.assertFalse((self.home / '.agents').exists())

    def test_hook_source_preflight(self):
        (self.repo / 'hooks/codex-hooks.json').unlink()
        self.install('--t3', ok=False)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
