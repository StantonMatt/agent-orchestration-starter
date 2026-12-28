"""Background-job guard regressions use command strings only."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


HOOK = Path(__file__).resolve().parents[1] / 'background_job_guard.py'
spec = importlib.util.spec_from_file_location('background_job_guard', HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def bash(command, background=False):
    return {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
            'tool_input': {'command': command, 'run_in_background': background}}


class BackgroundJobGuard(unittest.TestCase):
    def test_real_slip_is_denied(self):
        # The command that orphaned a review pass on 2026-11-22.
        slip = ('~/.cache/agent-scratch/example-api/bin/gcal5-focused-review.sh knowledge-share-copy '
                'share-copy 2 > /dev/null 2>&1 &\ndisown; sleep 1; cat /tmp/x.output | cut -c1-3000')
        self.assertTrue(guard.should_deny(bash(slip)))

    def test_detached_launches_are_denied(self):
        for command in [
            'python3 ~/.claude/skills/review-fix-loop/scripts/run_review_pass.py --repo r &',
            'nohup python3 scripts/run_worker.py --brief b',
            'setsid -f ~/bin/ci-wait.sh 93 3600',
            'cd /x && heavy pnpm build & echo started',
            'python3 run_chrome.py --brief b & disown',
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)

    def test_tracked_and_unrelated_commands_pass(self):
        for command in [
            'python3 ~/.claude/skills/review-fix-loop/scripts/run_review_pass.py --repo r',
            '~/bin/ci-wait.sh 93 3600',
            'heavy pnpm build && echo done',
            'heavy pnpm build > out.log 2>&1',
            'heavy pnpm build &> out.log',
            'sleep 1 & wait',
            'git fetch && git status',
            'echo "use run_review_pass.py & friends"',
            "grep -n 'heavy &' notes.md",
            "cat > brief.md <<'EOF'\nrun ci-wait.sh 93 &\nEOF",
            'ls ~/.heavy-cache',
        ]:
            self.assertFalse(guard.should_deny(bash(command)), command)

    def test_review_round_1_findings(self):
        # S1: an unrelated background command doesn't make a foreground job detached.
        self.assertFalse(guard.should_deny(bash('sleep 1 & wait; heavy pnpm build')))
        # S2: a heredoc header's own `&` still detaches the job.
        self.assertTrue(guard.should_deny(bash('heavy python3 - <<EOF &\nprint(1)\nEOF')))
        # S3: `<<` needs the exact delimiter; indented lookalikes stay heredoc text.
        self.assertFalse(guard.should_deny(bash('cat <<EOF\nintro\n  EOF\nheavy pnpm build &\nEOF')))
        self.assertFalse(guard.should_deny(bash('cat <<-EOF\n\theavy pnpm build &\n\tEOF')))
        self.assertTrue(guard.should_deny(bash('(cd /x && heavy pnpm build) &')))
        self.assertTrue(guard.should_deny(bash('FOO=1 nohup ci-wait.sh 9 3600')))

    def test_review_round_2_findings(self):
        # S4: a trailing `&` backgrounds the whole pipeline / and-or list.
        self.assertTrue(guard.should_deny(bash('heavy pnpm build | tee build.log &')))
        self.assertTrue(guard.should_deny(bash('heavy pnpm build && echo done &')))
        self.assertFalse(guard.should_deny(bash('sleep 1 & heavy pnpm build | tee b.log')))
        # S5: here-strings and quoted `<<EOF` mentions don't start a heredoc.
        self.assertTrue(guard.should_deny(bash('cat <<< status\nheavy pnpm build &')))
        self.assertTrue(guard.should_deny(bash('echo "<<EOF"\nheavy pnpm build &')))
        # S6: detachers through wrappers or absolute paths.
        self.assertTrue(guard.should_deny(bash('env FOO=1 nohup python3 run_worker.py --brief b')))
        self.assertTrue(guard.should_deny(bash('/usr/bin/setsid ci-wait.sh 9 3600')))

    def test_review_round_3_findings(self):
        # S4: a newline after && || | continues the list.
        self.assertTrue(guard.should_deny(bash('heavy pnpm build &&\necho done &')))
        self.assertTrue(guard.should_deny(bash('heavy pnpm build |\n  tee b.log &')))
        # S7: detachers count only as the job's own wrapper.
        self.assertFalse(guard.should_deny(bash('command -v nohup && heavy pnpm build')))
        self.assertFalse(guard.should_deny(bash('heavy pytest tests/nohup/test_example.py')))
        self.assertTrue(guard.should_deny(bash('FOO=1 /usr/bin/nohup heavy pnpm build')))
        # S8: `&` inside a group backgrounds only the group's own list.
        self.assertFalse(guard.should_deny(bash('heavy pnpm build && (sleep 1 & wait)')))
        self.assertTrue(guard.should_deny(bash('(heavy pnpm build &)')))

    def test_other_tools_pass(self):
        self.assertFalse(guard.should_deny({'tool_name': 'Read', 'tool_input': {'file_path': 'x &'}}))

    def test_outer_background_applies_to_every_subshell_list(self):
        for command in [
            '(heavy pnpm build; echo done) &',
            '(heavy pnpm build\necho done) &',
            '(echo start; (heavy pnpm build; echo done)) &',
            '(sleep 1 & heavy pnpm build) &',
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)
        self.assertFalse(guard.should_deny(bash('(heavy pnpm build; echo done)')))
        self.assertFalse(guard.should_deny(bash('(heavy pnpm build; sleep 1 & wait)')))

    def test_quoted_job_paths_are_recognized(self):
        for command in [
            'python3 "$HOME/.claude/skills/review-fix-loop/scripts/run_review_pass.py" --repo /repo &',
            "python3 '/path with spaces/run_worker.py' &",
            '"$HOME/bin/heavy" pnpm build &',
            'nohup python3 "scripts/run_worker.py" --brief b',
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)
        self.assertFalse(guard.should_deny(bash('python3 "scripts/run_worker.py"')))

    def test_plain_read_tools_may_mention_jobs(self):
        for command in [
            'echo run_worker.py &',
            'rg -n run_review_pass.py skills/ &',
            'echo heavy pnpm build &',
            'echo "run_worker.py" &',
        ]:
            self.assertFalse(guard.should_deny(bash(command)), command)
        for tool in ['echo', 'printf', 'rg', 'grep', 'cat', 'head', 'tail',
                     'less', 'ls', 'wc',
                     'git grep', 'git log', 'git show']:
            with self.subTest(tool=tool):
                self.assertFalse(guard.should_deny(bash(f'{tool} run_worker.py &')))
                self.assertFalse(guard.should_deny(bash(f'FOO=1 BAR="two words" {tool} heavy &')))

    def test_read_tools_cannot_hide_execution(self):
        for command in [
            r'find . -exec heavy pnpm build \; &',
            r'find . -execdir heavy pnpm build \; &',
            r'find . -ok heavy pnpm build \; &',
            "sed 'e heavy pnpm build' &",
            "awk 'BEGIN {system(\"heavy pnpm build\")}' &",
            'echo $(heavy pnpm build) &',
            'echo "$(heavy pnpm build)" &',
            'echo `heavy pnpm build` &',
            'cat <(heavy pnpm build) &',
            'cat >(heavy pnpm build) &',
            'echo x | xargs heavy pnpm build &',
            'echo heavy pnpm build | sh &',
            'printf "heavy pnpm build" | bash &',
            'echo heavy | cat | xargs pnpm build &',
        ]:
            with self.subTest(command=command):
                self.assertTrue(guard.should_deny(bash(command)))
        for command in [
            'echo heavy | cat &',
            'printf "run_worker.py" | grep worker | wc -l &',
            'git log --oneline | rg heavy &',
        ]:
            self.assertFalse(guard.should_deny(bash(command)), command)

    def test_s11_only_active_shell_expansions_disable_read_exemption(self):
        for command in [
            "echo '$(heavy pnpm build)' &",
            "echo '`heavy pnpm build`' &",
            "echo '<(heavy pnpm build)' &",
            "echo '>(heavy pnpm build)' &",
            'echo "<(heavy pnpm build)" &',
            'echo ">(heavy pnpm build)" &',
            r'echo "\$(heavy pnpm build)" &',
            r'echo "\`heavy pnpm build\`" &',
        ]:
            with self.subTest(command=command):
                self.assertFalse(guard.should_deny(bash(command)))
        for command in [
            'echo "$(heavy pnpm build)" &',
            'echo "`heavy pnpm build`" &',
            r'echo "\\$(heavy pnpm build)" &',
            r'echo "\\`heavy pnpm build`" &',
        ]:
            with self.subTest(command=command):
                self.assertTrue(guard.should_deny(bash(command)))

    def test_s12_fallback_preserves_markers_when_quote_context_is_uncertain(self):
        command = "printf $'x'; cat <<EOF\n'\nEOF\nheavy pnpm build 'hello # world' &"
        self.assertTrue(guard.should_deny(bash(command)))
        with patch.object(guard, 'parsed_should_deny', side_effect=ValueError('fallback')):
            self.assertTrue(guard.should_deny(bash(command)))
            self.assertTrue(guard.should_deny(bash("heavy pnpm build # &\n'")))

    def test_quoted_detachers_and_split_job_names(self):
        for command in [
            '"/usr/bin/nohup" heavy pnpm build',
            "'/usr/bin/nohup' heavy pnpm build",
            'nohu"p" heavy pnpm build',
            '"/usr/bin/setsid" he\'avy pnpm build',
            "nohup 'he'avy pnpm build",
            r'no\hup he\avy pnpm build',
            'nohu\\\np he\\\navy pnpm build',
            "'he'avy pnpm build &",
            "heavy pnpm build; 'dis'own",
        ]:
            with self.subTest(command=command):
                self.assertTrue(guard.should_deny(bash(command)))
                with patch.object(guard, 'parsed_should_deny', side_effect=ValueError('fallback')):
                    self.assertTrue(guard.should_deny(bash(command)))

    def test_fallback_strips_comments_before_normalizing_quotes(self):
        with patch.object(guard, 'parsed_should_deny', side_effect=ValueError('fallback')):
            for command in [
                "'he'avy pnpm build # nohup &",
                'echo done # "nohup" heavy pnpm build',
            ]:
                self.assertFalse(guard.should_deny(bash(command)), command)
            self.assertTrue(guard.should_deny(bash('"nohup" he\'avy "#target"')))

    def test_other_commands_conservatively_count_job_arguments(self):
        for command in [
            'nohup echo run_worker.py',
            'python3 unrelated.py run_worker.py &',
            'python3 -c "print(1)" run_worker.py &',
            'git status heavy &',
            'echo done && heavy pnpm build &',
            '(echo start; heavy pnpm build) &',
            'rg heavy files | heavy pnpm build &',
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)

    def test_review_s1_through_s8_are_denied(self):
        cases = {
            'S1 heredoc quotes': "cat <<EOF\n'\nEOF\nheavy pnpm build 'hello # world' &",
            'S2 ANSI-C quotes': r"heavy pnpm build $'can\'t' &",
            'S3 timeout': 'timeout 3600 heavy pnpm build &',
            'S3 nice': 'nice -n 10 heavy pnpm build &',
            'S3 sudo': 'sudo -n heavy pnpm build &',
            'S4 leading redirection': '>build.log heavy pnpm build &',
            'S5 conditional': 'if true; then heavy pnpm build & fi',
            'S6 command': 'command heavy pnpm build -v &',
            'S7 exec': 'exec -a build heavy pnpm build &',
            'S8 shell options': 'bash -o pipefail ci-wait.sh 93 &',
        }
        for name, command in cases.items():
            with self.subTest(case=name):
                self.assertTrue(guard.should_deny(bash(command)))
                result = subprocess.run([sys.executable, str(HOOK)],
                                        input=json.dumps(bash(command)),
                                        capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['permissionDecision'],
                                 'deny')

    def test_parse_errors_fall_back_to_raw_command(self):
        for command in [
            "heavy pnpm build 'unterminated &",
            'cat <<EOF\nheavy pnpm build &',
            r"heavy pnpm build $'can\'t' &",
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)
        for error in (ValueError('bad shell quote'), RuntimeError('unexpected parser failure')):
            with patch.object(guard, 'parsed_should_deny', side_effect=error):
                for marker in ['&', 'nohup', 'setsid', 'disown']:
                    self.assertTrue(guard.should_deny(bash(f'heavy pnpm build {marker}')))
                self.assertFalse(guard.should_deny(bash('heavy pnpm build && echo done')))
                self.assertFalse(guard.should_deny(bash('sleep 1 &')))

    def test_shell_comments_are_not_commands(self):
        for command in [
            'heavy pnpm build # example &',
            'heavy pnpm build # ; disown',
            'echo done # heavy pnpm build &',
            'echo done # <<EOF\nheavy pnpm build',
        ]:
            self.assertFalse(guard.should_deny(bash(command)), command)
        for command in [
            'heavy pnpm build # example &\nheavy pnpm build &',
            'heavy pnpm build "# example" &',
            "heavy pnpm build '# example' &",
            'heavy pnpm build \\#example &',
            'heavy pnpm build target#example &',
        ]:
            self.assertTrue(guard.should_deny(bash(command)), command)

    def test_heredoc_body_is_not_parsed_as_shell_quotes(self):
        self.assertTrue(guard.should_deny(bash(
            "cat <<EOF\nunmatched ' in body\nEOF\nheavy pnpm build &")))
        self.assertFalse(guard.should_deny(bash(
            "cat <<EOF\nunmatched ' in body\nEOF\nheavy pnpm build # example &")))

    def test_long_fixed_sleeps_are_denied(self):
        for command in [
            'sleep 120; ci-wait.sh 322',  # The example-api orchestrator's real slip.
            'sleep 30',
            'sleep 2m',
            'sleep 1h',
            'sleep 45s',
            'sleep 30.5',
            'sleep 0.5m',
            'sleep 20 15',
            'git push && sleep 60',
            'sleep 60 && gh pr checks 9',
            'false || sleep 90',
            'cd /x\nsleep 60\ngh run view',
            'for i in 1 2; do echo $i; done; sleep 60',
            'if true; then echo a; elif false; then echo b; fi; sleep 60',
            'sleep 60 # wait for CI',
        ]:
            with self.subTest(command=command):
                self.assertTrue(guard.long_sleep(bash(command)))
                self.assertTrue(guard.long_sleep(bash(command, background=True)))
        result = subprocess.run([sys.executable, str(HOOK)],
                                input=json.dumps(bash('sleep 120; ci-wait.sh 322')),
                                capture_output=True, text=True, check=True)
        self.assertIn('fixed sleep', json.loads(result.stdout)['hookSpecificOutput']
                      ['permissionDecisionReason'])

    def test_short_looped_and_quoted_sleeps_pass(self):
        for command in [
            'sleep 29',
            'sleep 5; gh pr checks 9',
            'while ! gh pr checks 9; do sleep 60; done',
            'until curl -sf localhost:3000; do\n  sleep 30\ndone',
            'for i in 1 2 3; do\n  gh run view\n  sleep 60\ndone',
            'if ! ready; then\n  sleep 60\nfi',
            '(sleep 60; echo done)',
            '{ sleep 60; echo done; }',
            'sleep 60 &',
            'sleep 60 | cat',
            'echo sleep 60',
            "echo 'sleep 60'; grep -n 'sleep 120' notes.md",
            'grep sleep 60',
            '# sleep 60\necho hi',
            "cat <<'EOF'\nsleep 60\nEOF",
            'timeout 60 gh run watch 9',
            'sleepwatch 60',
            'sleep "$DELAY"',
            'sleep $DELAY',
            'FOO=1 sleep 60',
            'while ! ready; do case $state in pending) : ;; esac; sleep 60; done',
            'printf x |\n sleep 60',
        ]:
            with self.subTest(command=command):
                self.assertFalse(guard.long_sleep(bash(command)))
                self.assertFalse(guard.should_deny(bash(command)))
        self.assertFalse(guard.long_sleep({'tool_name': 'Read', 'tool_input': {'command': 'sleep 60'}}))

    def test_self_matching_pkill(self):
        cases = [
            # A background command previously killed its own shell.
            ("pkill -INT -f 'load-20261209/local-proof/run_proof.py'; sleep 2; "
             "pgrep -af run_proof || echo stopped", True),
            ('pkill --full "node server.js"', True),
            ('kill $(pgrep -f run_proof.py)', True),
            ('pgrep -f run_proof | xargs kill', True),
            ("pkill -f '[r]un_proof.py'", False),
            ('kill 123', False),
            ('pkill run_proof', False),
            ('pgrep -af run_proof', False),
            # Review round 1: newlines end a command, text and redirections aren't patterns.
            ("pkill -f run_proof.py\npgrep -af '[p]ython.*run_proof.py'", True),
            ('sudo -n pkill -f run_proof.py', True),
            ('echo pkill -f run_proof.py', False),
            ("cat <<'EOF'\npkill -f run_proof.py\nEOF", False),
            ("pkill -f '[r]un_proof.py' >/dev/null 2>&1", False),
            ("pkill -f '[r]un_proof.py' 2>/dev/null", False),
            # Review round 2: punctuation runs, comments and numeric patterns.
            ('cd /repo;\npkill -f run_proof.py', True),
            ('cd /repo &&\n\npkill -f run_proof.py', True),
            ('echo ready # done\npkill -f run_proof.py', True),
            ('pkill -f 8408 >/dev/null', True),
            ("pkill -f '[r]un_proof.py' &>/dev/null", False),
            ("pkill -f 'run_proof.py'>/dev/null", True),
        ]
        for command, deny in cases:
            with self.subTest(command=command):
                self.assertEqual(guard.self_kill(bash(command)), deny)
        result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(bash(cases[0][0])),
                                capture_output=True, text=True, check=True)
        self.assertIn('[r]un_proof.py', json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason'])

    @unittest.skipUnless(os.path.exists('/proc/self/environ'), 'reads /proc')
    def test_kill_reaching_other_threads(self):
        tag = f'guardtest{os.getpid()}'
        clean = {k: v for k, v in os.environ.items() if k not in ('T3CODE_THREAD_ID', 'CLAUDE_CODE_SESSION_ID')}

        def start(name, **ids):
            # The child drops its own ids, as Chrome's do, and is found through its parent's.
            process = subprocess.Popen(
                ['bash', '-c', 'env -u T3CODE_THREAD_ID -u CLAUDE_CODE_SESSION_ID python3 -c '
                 '"import time; print(1, flush=True); time.sleep(60)" "$0"; :', f'{tag}-{name}.mjs'],
                env={**clean, **ids}, stdout=subprocess.PIPE, start_new_session=True)
            self.addCleanup(lambda: (os.killpg(process.pid, 9), process.wait(), process.stdout.close()))
            process.stdout.readline()
            return process.pid

        mine = start('driver', T3CODE_THREAD_ID='me', CLAUDE_CODE_SESSION_ID='old-session')
        theirs = start('driver', T3CODE_THREAD_ID='them')
        start('own', T3CODE_THREAD_ID='me')
        start('service')
        pattern = f"'[g]{tag[1:]}-%s.mjs'"
        driver, own, service = (pattern % name for name in ('driver', 'own', 'service'))
        cases = [
            # A cleanup that would also close other threads' browsers.
            (f'cd /x\npkill -f {driver}; rm -f d.sock', True),
            (f'pkill -9 -f {driver}', True),
            (f'for i in 1; do sudo -n pkill --signal INT -f {driver}; done', True),
            (f'kill -9 $(pgrep -f {driver})', True),
            (f'kill "$(pgrep -f {driver})"', True),
            (f'kill "$(pgrep -f "{driver[1:-1]}")"', True),
            (f'echo "$(pgrep -f {driver})"', False),
            (f'pkill -f "$(echo {driver})"', False),
            (f'pgrep -f {driver} | xargs -r kill', True),
            (f'pkill -f {service}', True),
            (f'pkill -f {own}', False),
            (f'pkill -P {theirs}', True),
            (f'pkill -P {mine}', False),
            (f'kill {mine}; pgrep -af {driver} || echo stopped', False),
            (f'for p in $(pgrep -f {driver}); do test -d /proc/$p/cwd/x && kill $p; done', False),
            (f'kill $(pgrep -f {driver} | grep -vx {theirs})', False),
            (f'pkill -0 -f {driver}', False),
            (f'kill -0 $(pgrep -f {driver})', False),
            (f"ssh mac 'pkill -f {driver[1:-1]}'", False),
            (f'pkill -f {tag}-none', False),
            ('pkill -f "port=$p"', False),
            (f'echo pkill -f {driver}', False),
        ]
        with patch.dict(os.environ, {'T3CODE_THREAD_ID': 'me'}):
            for command, deny in cases:
                with self.subTest(command=command):
                    self.assertEqual(bool(guard.foreign_kill(bash(command))), deny)
            reason = guard.foreign_kill(bash(cases[0][0]))
            self.assertRegex(reason, rf'{theirs} \(thread them\)')
            self.assertRegex(reason, rf'This thread started: (\d+ )*{mine}\b')
            result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(bash(cases[0][0])),
                                    capture_output=True, text=True, check=True)
            self.assertIn('(thread them)', json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason'])
        # Outside T3 the session id decides.
        with patch.dict(os.environ, clean, clear=True):
            self.assertTrue(guard.foreign_kill({**bash(cases[0][0]), 'session_id': 'old-session'}))
            self.assertIsNone(guard.foreign_kill({**bash(f'pkill -P {mine}'), 'session_id': 'old-session'}))

    def test_mac_prompt(self):
        cases = [
            # A command that opens a "System Events" prompt on the Mac.
            ('timeout 80 ssh -o BatchMode=yes dev-laptop "f=\\$(osascript -e \'tell application '
             '\\"System Events\\" to name of first process whose frontmost is true\')"', True),
            ('tar cf - . | timeout 80 ssh dev-laptop "osascript -e beep"', True),
            ("ssh dev-laptop python3 - <<'E'\ncall('/usr/bin/sfltool','dumpbtm')\nE", True),
            ("ssh dev-laptop 'bash -s' <<'E'\n/usr/bin/sfltool dumpbtm\nE", True),
            ("MAC_PROMPT_OK=1 ssh dev-laptop 'osascript -e beep'", False),
            ("ssh dev-laptop 'ps -axo comm | grep -E \"sfltool|osascript\"'", False),
            ('grep -rn "osascript -e" docs', False),
            ("ssh dev-laptop 'grep -rn \"osascript -e\" ~/Projects'", False),
            ('git commit -m "Guard osascript over ssh and sfltool dumpbtm in scripts"', False),
        ]
        for command, deny in cases:
            with self.subTest(command=command):
                self.assertEqual(guard.mac_prompt(bash(command)), deny)

    def test_hook_protocol(self):
        denied = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(bash('ci-wait.sh 9 &')),
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(denied.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        allowed = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(bash('ci-wait.sh 9')),
                                 capture_output=True, text=True, check=True)
        self.assertEqual(allowed.stdout, '')
        broken = subprocess.run([sys.executable, str(HOOK)], input='not json',
                                capture_output=True, text=True, check=True)
        self.assertEqual(broken.stdout, '')


if __name__ == '__main__':
    unittest.main()
