"""Scratch-delete guard regressions use command strings only."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HOOK = Path(__file__).resolve().parents[1] / 'scratch_delete_guard.py'
spec = importlib.util.spec_from_file_location('scratch_delete_guard', HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
S = guard.HOME + '/.cache/agent-scratch'


def denied(command, cwd='/home/x/repo'):
    return guard.deletes_protected(command, {'cwd': cwd, 'vars': {'HOME': guard.HOME}})


class ScratchDeleteGuard(unittest.TestCase):
    def setUp(self):
        # No real services: each test sees only the units it creates.
        units = patch.object(guard, '_units', {})
        units.start()
        self.addCleanup(units.stop)

    def test_paths_user_services_use_are_denied(self):
        with tempfile.TemporaryDirectory() as units:
            Path(units, 'demo-proxy.service').write_text(
                '[Service]\nWorkingDirectory=%h/.cache/agent-scratch/proj/demo\n'
                'ExecStart=/usr/bin/node /home/x/.cache/agent-scratch/proj/tools/proxy.mjs\n')
            with patch.object(guard, 'UNIT_DIRS', (units,)), patch.object(guard, '_units', None):
                for command, deny in [('rm -rf ~/.cache/agent-scratch/proj/demo', True),
                                      ('rm -rf ~/.cache/agent-scratch/proj/demo/certs', True),
                                      ('rm -rf ~/.cache/agent-scratch/proj/tools', True),
                                      ('rm -rf ~/.cache/agent-scratch/proj/de*', True),
                                      ('rm -f ~/.cache/agent-scratch/proj/tools/proxy.mjs', True),
                                      ('rm -rf ~/.cache/agent-scratch/proj/ui-base', False),
                                      ('rm -rf ~/.cache/agent-scratch/proj/review-*', False),
                                      ('rm -f ~/.cache/agent-scratch/proj/tools/notes.md', False)]:
                    self.assertEqual(bool(denied(command)), deny, command)
                self.assertEqual(denied('rm -rf ~/.cache/agent-scratch/proj/tools'),
                                 'demo-proxy.service')

    def test_real_slip_and_variants_are_denied(self):
        for command in [
            # The Neon cleanup that deleted a project's scratch (2026-12-19).
            f'rm -rf {S}/example-app-next /tmp/ea-verify-fault-wt /tmp/ea-verify-fault-bi '
            '/tmp/ea-check-dates-bi.tsbuildinfo',
            'rm -rf ~/.cache/agent-scratch/example-app-next/',
            'rm -fr "$HOME/.cache/agent-scratch/example-api"',
            'sudo -n rm -r --force ${HOME}/.cache/agent-scratch/example-api/.',
            'rm -rf ~/.cache/agent-scratch',
            'rm -rf ~/.cache/agent-scratch/*',
            'rm -rf ~/.cache/agent-scratch/example-api/*',
            'rm -rf ~/.cache/agent-scratch/example-api/sub/..',
            'rm -rf ~/.cache/agent-scratch/{example-api,example-api-next}',
            'rm -rf ~/.cache/* ~/.cache',
            'rm -rf ~',
            'D=~/.cache/agent-scratch/example-api; rm -rf "${D:?}"',
            'D=~/.cache/agent-scratch/example-api\nrm -rf "${D:?}"/*',
            'cd ~/.cache/agent-scratch && rm -rf example-api',
            'cd ~/.cache/agent-scratch/example-api; timeout 30 rm -rf .',
            'find ~/.cache/agent-scratch -maxdepth 1 -mtime +7 -exec rm -rf {} +',
            'find ~/.cache/agent-scratch/example-api -mindepth 1 -delete',
            'find ~/.cache/agent-scratch -maxdepth 1 -mtime +7 | xargs rm -rf',
            '# clean up\nrm -rf ~/.cache/agent-scratch/example-app-next',
            'ls # note\nrm -rf ~/.cache/agent-scratch/example-api',
            'find ~/.cache/agent-scratch -maxdepth 1 -mtime +7 | xargs -I {} rm -rf {}',
            'ls -d ~/.cache/agent-scratch/example-api/* | xargs -n 1 rm -rf',
            'timeout -s KILL 30 rm -rf ~/.cache/agent-scratch/example-api',
            "timeout 30 ssh host 'rm -rf ~/.cache/agent-scratch/example-api'",
            'find ~/.cache/agent-scratch -maxdepth 1 -mtime +7 |\n  xargs rm -rf',
            'ssh host rm -rf ~/.cache/agent-scratch/example-api',
            "cat <<'EOF' | bash\nrm -rf ~/.cache/agent-scratch/example-api\nEOF",
            # Shared parents: cleanups of <project>/reviews wiped other threads' passes.
            'rm -rf ~/.cache/agent-scratch/example-api-next/reviews',
            'rm -rf ~/.cache/agent-scratch/example-api-next/workers/*',
            'rm -rf ~/.cache/agent-scratch/example-api-next/rev*',
            "node -e \"require('fs').rmSync('" + S + "/example-api', {recursive: true})\"",
            "bash -c 'rm -rf ~/.cache/agent-scratch/example-api'",
            "ssh dev-laptop 'cd ~/Projects && rm -rf ~/.cache/agent-scratch/example-api'",
            "ssh host bash <<'EOF'\nrm -rf ~/.cache/agent-scratch/example-api\nEOF",
            "python3 -c \"import shutil; shutil.rmtree('/home/x/.cache/agent-scratch')\"".replace(
                '/home/x', guard.HOME),
            "python3 - <<'EOF'\nimport shutil, os\n"
            "shutil.rmtree(os.path.expanduser('~/.cache/agent-scratch/example-api'))\nEOF",
        ]:
            self.assertTrue(denied(command), command)
        self.assertTrue(denied('rm -rf example-api', cwd=S))
        self.assertTrue(denied('rm -rf .', cwd=S + '/example-api'))

    def test_task_owned_paths_and_other_commands_pass(self):
        for command in [
            'rm -rf ~/.cache/agent-scratch/example-api/reviews/scratch-guard',
            'rm -rf ~/.cache/agent-scratch/example-api/review-* ~/.cache/agent-scratch/example-api/workers/run-3',
            'rm -f ~/.cache/agent-scratch/example-api/brief.md ~/.cache/agent-scratch/example-api/*.log',
            'rm ~/.cache/agent-scratch/example-api',
            'D=~/.cache/agent-scratch/example-api/reviews/scratch-guard; rm -rf "${D:?}"',
            'rm -rf "${UNKNOWN:?}"/*',
            'find ~/.cache/agent-scratch/example-api/reviews/scratch-guard -name "*.log" -delete',
            'find ~/.cache/agent-scratch -maxdepth 2 -name brief.md',
            'ls ~/.cache/agent-scratch | head',
            'du -sh ~/.cache/agent-scratch/*',
            'rm -rf /tmp/ea-verify-fault-wt node_modules dist',
            'rm -rf ~/.cache/agent-scratch/example-api-next/reviews/review-pass-*',
            'rm -rf ~/.cache/agent-scratch/example-api/*/node_modules ~/*/node_modules',
            'D=~/.cache/agent-scratch/example-api/reviews/x; rm -rf "${D%/*}"',
            "cat > notes.md <<'EOF'\nshutil.rmtree('~/.cache/agent-scratch/example-api')\nEOF",
            "git commit -m \"Never call shutil.rmtree('~/.cache/agent-scratch/example-api')\"",
            "cat > notes.md <<'EOF' && python3 check.py\nshutil.rmtree('~/.cache/agent-scratch/example-api')\nEOF",
            # A Python edit script whose strings only mention such a call.
            "python3 - <<'EOF'\nnew = \"shutil.rmtree('~/.cache/agent-scratch/example-api')\"\nEOF",
            'git commit -m "Never rm -rf ~/.cache/agent-scratch/example-api"',
            "cat > notes.md <<'EOF'\nrm -rf ~/.cache/agent-scratch/example-api\nEOF",
            'cd ~/.cache/agent-scratch/example-api && rm -rf reviews/scratch-guard',
        ]:
            self.assertFalse(denied(command), command)

    def test_hook_output_for_each_client(self):
        command = 'rm -rf ~/.cache/agent-scratch/example-app-next'
        for event, expected in [
            ({'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': '/tmp'},
             lambda out: out['hookSpecificOutput']['permissionDecision'] == 'deny'),
            ({'toolCall': {'name': 'run_command', 'args': {'CommandLine': command}},
              'cwd': '/tmp', 'hookEventName': 'PreToolUse'},
             lambda out: out['decision'] == 'deny' and set(out) == {'decision', 'reason'}),
        ]:
            result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event),
                                    capture_output=True, text=True, check=True)
            self.assertTrue(expected(json.loads(result.stdout)), result.stdout)
        for event in [{'tool_name': 'Bash', 'tool_input': {'command': 'rm -rf build'}}, 'garbage']:
            result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event),
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
