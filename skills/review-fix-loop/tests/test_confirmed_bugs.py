"""Regression coverage for snapshot, cleanup, retry-home, and Git boundaries."""
import ast
import contextlib
import ctypes
import importlib.util
import io
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py'
spec = importlib.util.spec_from_file_location('bug_helper', SCRIPT)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class ProcessSnapshotBugsTest(unittest.TestCase):
    def test_each_pid_failure_preserves_later_pids_in_launcher_and_supervisor(self):
        for snapshot in (h.scope_processes,):
            for failure in (FileNotFoundError('exited'), PermissionError('denied')):
                with self.subTest(snapshot=snapshot, failure=type(failure).__name__), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / 'cgroup.procs').write_text('101 102 103 malformed 105\n')
                    (root / 'nested').mkdir()
                    (root / 'nested' / 'cgroup.procs').write_text('104\n')
                    read_text = Path.read_text
                    def read(path, *args, **kwargs):
                        if str(path) == '/proc/102/comm':
                            raise failure
                        if str(path).startswith('/proc/'):
                            return 'server\n'
                        return read_text(path, *args, **kwargs)
                    with patch.object(Path, 'read_text', read):
                        result = snapshot(str(root), (101,))
                    self.assertEqual(result, [{'pid': 102, 'command': '<unknown>'},
                                              {'pid': 103, 'command': 'server'},
                                              {'pid': 105, 'command': 'server'},
                                              {'pid': 104, 'command': 'server'}])



class RetryHomeBugsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / 'source'
        self.home.mkdir()
        self.outputs = self.base / 'outputs'
        self.outputs.mkdir()
        self.enterContext(patch.dict(os.environ, {'CODEX_HOME': str(self.home)}))
        (self.home / 'auth.json').write_text('credentials')

    def test_partial_home_is_removed_for_required_copy_and_rules_failures(self):
        for name, failure in (('auth.json', OSError('partial credentials')),
                              ('config.toml', PermissionError('copy failed')),
                              ('AGENTS.override.md', OSError('copy failed')),
                              ('rules', OSError('rules failed')),
                              ('config.toml', KeyboardInterrupt())):
            with self.subTest(name=name, failure=type(failure).__name__):
                failing = self.home / name
                if name == 'rules':
                    failing.mkdir(exist_ok=True)
                elif name != 'auth.json':
                    failing.write_text('required')
                copy2, copytree = h.shutil.copy2, h.shutil.copytree
                def copy(source, destination, *args, **kwargs):
                    if source == failing:
                        Path(destination).write_text('partial')
                        raise failure
                    return copy2(source, destination, *args, **kwargs)
                def tree(source, destination, *args, **kwargs):
                    if source == failing:
                        Path(destination).mkdir()
                        raise failure
                    return copytree(source, destination, *args, **kwargs)
                iterdir = Path.iterdir
                def children(path):
                    if path == self.home:
                        return iter([self.home / 'auth.json', failing])
                    return iterdir(path)
                with patch.object(Path, 'iterdir', children), \
                        patch.object(h.shutil, 'copy2', side_effect=copy), \
                        patch.object(h.shutil, 'copytree', side_effect=tree):
                    with self.assertRaises(type(failure)):
                        h.copy_codex_home_for_retry(self.outputs)
                self.assertEqual(list(self.outputs.iterdir()), [])
                self.assertEqual((self.home / 'auth.json').read_text(), 'credentials')

    def test_partial_home_is_removed_when_source_stat_or_iteration_fails(self):
        for operation in ('stat', 'iterdir'):
            with self.subTest(operation=operation):
                original = getattr(Path, operation)
                def fail(path, *args, **kwargs):
                    if path == self.home:
                        raise PermissionError('source unavailable')
                    return original(path, *args, **kwargs)
                with patch.object(Path, operation, fail):
                    with self.assertRaises(PermissionError):
                        h.copy_codex_home_for_retry(self.outputs)
                self.assertEqual(list(self.outputs.iterdir()), [])

    def test_readonly_rules_cleanup_removes_credentials_first_on_failure_and_success(self):
        rules = self.home / 'rules'
        rules.mkdir()
        (rules / 'policy').write_text('rule')
        rules.chmod(0o555)
        failing = self.home / 'AGENTS.md'
        failing.write_text('instructions')
        original_copy = h.shutil.copy2
        original_rmtree = h.shutil.rmtree
        original_iterdir = Path.iterdir
        observed = []

        def children(path):
            if path == self.home:
                return iter([self.home / 'auth.json', rules, failing])
            return original_iterdir(path)

        def copy(source, destination, *args, **kwargs):
            if source == failing:
                raise PermissionError('required copy denied')
            return original_copy(source, destination, *args, **kwargs)

        def remove(path, *args, **kwargs):
            self.assertFalse((Path(path) / 'auth.json').exists())
            observed.append(Path(path))
            return original_rmtree(path, *args, **kwargs)

        try:
            with patch.object(Path, 'iterdir', children), \
                    patch.object(h.shutil, 'copy2', side_effect=copy), \
                    patch.object(h.shutil, 'rmtree', side_effect=remove):
                with self.assertRaises(PermissionError):
                    h.copy_codex_home_for_retry(self.outputs)
            self.assertEqual(list(self.outputs.iterdir()), [])
            self.assertEqual(len(observed), 1)
            # Normal cleanup must use the same writable-directory handler.
            target = h.copy_codex_home_for_retry(self.outputs)
            self.assertEqual((target / 'rules').stat().st_mode & 0o777, 0o555)
            with patch.object(h.shutil, 'rmtree', side_effect=remove):
                h.remove_temp_codex_home(target, False)
            self.assertFalse(target.exists())
        finally:
            rules.chmod(0o755)

    def test_cleanup_attempts_each_credential_even_when_one_removal_fails(self):
        for persist in (False, True):
            with self.subTest(persist=persist):
                target = self.outputs / 'target'
                target.mkdir()
                for name in ('auth.json', 'config.toml', 'requirements.toml'):
                    (target / name).write_text('credential')
                original = Path.unlink

                def unlink(path, *args, **kwargs):
                    if path == target / 'auth.json':
                        raise PermissionError('credentials locked')
                    return original(path, *args, **kwargs)

                with patch.object(Path, 'unlink', unlink), \
                        patch.object(h.shutil, 'rmtree', side_effect=PermissionError('tree locked')):
                    with self.assertRaisesRegex(RuntimeError, 'credentials remain.*auth.json'):
                        h.remove_temp_codex_home(target, persist)
                self.assertTrue((target / 'auth.json').exists())
                self.assertFalse((target / 'config.toml').exists())
                self.assertFalse((target / 'requirements.toml').exists())
                h.remove_temp_codex_home(target, False)

    def test_cleanup_reports_credential_verification_errors_instead_of_missing(self):
        target = self.outputs / 'target'
        target.mkdir()
        original = Path.lstat

        def inaccessible(path, *args, **kwargs):
            if path == target / 'auth.json':
                raise PermissionError('cannot verify auth.json')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'lstat', inaccessible):
            with self.assertRaisesRegex(RuntimeError, r'auth.json \(unverified\)'):
                h.remove_temp_codex_home(target, True)
        h.remove_temp_codex_home(target, False)

    def test_global_instruction_files_preserve_codex_precedence(self):
        for files in ({'AGENTS.md': 'default'}, {'AGENTS.override.md': 'override'},
                      {'AGENTS.md': 'default', 'AGENTS.override.md': 'override'},
                      {'AGENTS.md': 'default', 'AGENTS.override.md': ''}):
            with self.subTest(files=files):
                for name in ('AGENTS.md', 'AGENTS.override.md'):
                    (self.home / name).unlink(missing_ok=True)
                for name, content in files.items():
                    (self.home / name).write_text(content)
                target = h.copy_codex_home_for_retry(self.outputs)
                for name in ('AGENTS.md', 'AGENTS.override.md'):
                    self.assertEqual((target / name).exists(), name in files)
                    if name in files:
                        self.assertEqual((target / name).read_text(), files[name])
                h.remove_temp_codex_home(target, False)


class NestedRepositoryBugsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.repo = self.base / 'outer'
        self.initialize(self.repo)

    def git(self, repo, *args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True,
                              capture_output=True, text=True).stdout

    def initialize(self, repo):
        repo.mkdir(parents=True)
        self.git(repo, 'init', '-q')
        self.git(repo, 'config', 'user.name', 'Fixture')
        self.git(repo, 'config', 'user.email', 'fixture@example.invalid')
        (repo / 'tracked').write_text('base\n')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-qm', 'fixture')

    def test_fingerprint_ignores_abbreviated_hash_length(self):
        (self.repo / 'tracked').write_text('staged\n')
        self.git(self.repo, 'add', 'tracked')
        (self.repo / 'tracked').write_text('unstaged\n')
        fingerprints = set()
        for length in ('7', '8', '40'):
            self.git(self.repo, 'config', 'core.abbrev', length)
            fingerprints.add(h.worktree_fingerprint(self.repo))
        self.assertEqual(len(fingerprints), 1)

    def module(self):
        source = self.base / 'source'
        self.initialize(source)
        self.git(self.repo, '-c', 'protocol.file.allow=always', 'submodule', 'add',
                 '-q', str(source), 'module with spaces')
        self.git(self.repo, 'commit', '-qm', 'module fixture')
        return self.repo / 'module with spaces'

    def assert_inputs_covered(self, nested):
        before = h.worktree_fingerprint(self.repo)
        self.assertEqual(before, h.worktree_fingerprint(self.repo))
        (nested / 'tracked').write_text('dirty one\n')
        first = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(before, first)
        (nested / 'tracked').write_text('dirty two\n')
        second = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(first, second)
        self.git(nested, 'add', 'tracked')
        staged = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(second, staged)
        (nested / 'new-file').write_text('one\n')
        untracked = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(staged, untracked)
        (nested / 'new-file').write_text('two\n')
        before_commit = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(untracked, before_commit)
        self.git(nested, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '-qm', 'nested fixture')
        committed = h.worktree_fingerprint(self.repo)
        self.assertNotEqual(before_commit, committed)

    def test_submodule_dirty_content_staging_untracked_and_head_are_covered(self):
        self.assert_inputs_covered(self.module())

    def test_submodule_ignore_all_still_fingerprints_its_worktree(self):
        module = self.module()
        self.git(self.repo, 'config', 'submodule.module with spaces.ignore', 'all')
        self.assert_inputs_covered(module)
        self.assertEqual(self.git(self.repo, 'diff'), '')

    def test_untracked_nested_repo_tracks_dirty_content_staging_untracked_and_head(self):
        nested = self.repo / 'nested'
        self.initialize(nested)
        self.assert_inputs_covered(nested)

    def test_recursive_nested_boundaries_are_covered(self):
        module = self.module()
        nested = module / 'nested'
        self.initialize(nested)
        self.assert_inputs_covered(nested)

    def test_nested_repo_head_changes_with_identical_worktree_and_diff(self):
        nested = self.repo / 'nested'
        self.initialize(nested)
        before = h.worktree_fingerprint(self.repo)
        self.git(nested, 'commit', '--allow-empty', '-qm', 'empty fixture')
        self.assertNotEqual(before, h.worktree_fingerprint(self.repo))

    def test_untracked_linked_worktree_with_gitfile_is_covered(self):
        source = self.base / 'source'
        self.initialize(source)
        nested = self.repo / 'linked'
        self.git(source, 'worktree', 'add', '-q', str(nested))
        self.assertTrue((nested / '.git').is_file())
        self.assert_inputs_covered(nested)

    def test_recursive_submodules_are_covered(self):
        module = self.module()
        source = self.base / 'inner-source'
        self.initialize(source)
        self.git(module, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q',
                 str(source), 'inner')
        self.git(module, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '-qm', 'nested module fixture')
        self.assert_inputs_covered(module / 'inner')

    def test_unborn_nested_repo_tracks_its_untracked_files(self):
        nested = self.repo / 'nested'
        nested.mkdir()
        self.git(nested, 'init', '-q')
        (nested / 'untracked').write_text('one\n')
        before = h.worktree_fingerprint(self.repo)
        (nested / 'untracked').write_text('two\n')
        self.assertNotEqual(before, h.worktree_fingerprint(self.repo))

    def test_inaccessible_initialized_ignore_all_submodule_invalidates_fingerprint(self):
        module = self.module()
        self.git(self.repo, 'config', 'submodule.module with spaces.ignore', 'all')
        original = Path.stat

        def inaccessible(path, *args, **kwargs):
            if path == module / '.git':
                raise PermissionError('submodule metadata unreadable')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'stat', inaccessible):
            with self.assertRaises(PermissionError):
                h.worktree_fingerprint(self.repo)

    def test_untracked_regular_file_uses_verified_lstat_mode(self):
        path = self.repo / 'untracked'
        path.write_text('one')
        # Python 3.14 is_file() hides stat PermissionError as False. A successful
        # lstat already supplies the mode; never silently omit readable bytes.
        with patch.object(Path, 'is_file', return_value=False):
            before = h.worktree_fingerprint(self.repo)
            path.write_text('two')
            self.assertNotEqual(before, h.worktree_fingerprint(self.repo))

    def test_git_untracked_traversal_warning_invalidates_top_and_nested_snapshots(self):
        nested = self.module()
        original = h.subprocess.run
        for warning_repo in (self.repo, nested):
            with self.subTest(repo=warning_repo):
                def warn(command, *args, **kwargs):
                    completed = original(command, *args, **kwargs)
                    if command[1:3] == ['ls-files', '--others'] and kwargs.get('cwd') == warning_repo:
                        self.assertEqual(completed.returncode, 0)
                        completed.stderr = b"warning: could not open directory 'hidden/': Permission denied"
                    return completed
                with patch.object(h.subprocess, 'run', side_effect=warn):
                    with self.assertRaisesRegex(RuntimeError, 'Permission denied'):
                        h.worktree_fingerprint(self.repo)

    def test_other_git_fingerprint_commands_reject_successful_warnings(self):
        original_run, original_popen = h.subprocess.run, h.subprocess.Popen
        for command_kind in ('root', 'head', 'stage', 'diff'):
            with self.subTest(command=command_kind):
                def warn(command, *args, **kwargs):
                    completed = original_run(command, *args, **kwargs)
                    selected = ((command_kind == 'root' and command[1:] == ['rev-parse', '--show-toplevel'])
                                or (command_kind == 'head' and command[1:3] == ['rev-parse', '--verify'])
                                or (command_kind == 'stage' and command[1:3] == ['ls-files', '--stage']))
                    if selected:
                        warning = 'warning: input unreadable'
                        completed.stderr = warning if kwargs.get('text') else warning.encode()
                    return completed

                def popen(command, *args, **kwargs):
                    if command_kind == 'diff' and command[1] == 'diff':
                        kwargs['stderr'].write(b'warning: input unreadable')
                    return original_popen(command, *args, **kwargs)

                with patch.object(h.subprocess, 'run', side_effect=warn), \
                        patch.object(h.subprocess, 'Popen', side_effect=popen):
                    with self.assertRaises((RuntimeError, ValueError)):
                        h.worktree_fingerprint(self.repo)

    def test_uninitialized_submodule_still_has_a_stable_fingerprint(self):
        self.module()
        self.git(self.repo, 'submodule', 'deinit', '-f', '--all')
        self.assertEqual(h.worktree_fingerprint(self.repo), h.worktree_fingerprint(self.repo))

    def test_indexed_submodule_replaced_by_file_or_symlink_is_parent_change(self):
        module = self.module()
        before = h.worktree_fingerprint(self.repo)
        shutil.rmtree(module)
        for kind in ('file', 'symlink'):
            with self.subTest(kind=kind):
                if kind == 'file':
                    module.write_text('one')
                else:
                    # A link to a repository must not become a nested boundary.
                    module.symlink_to(self.base / 'source', target_is_directory=True)
                first = h.worktree_fingerprint(self.repo)
                self.assertNotEqual(before, first)
                self.assertEqual(first, h.worktree_fingerprint(self.repo))
                if kind == 'file':
                    module.write_text('two')
                else:
                    module.unlink()
                    module.symlink_to('different target')
                self.assertNotEqual(first, h.worktree_fingerprint(self.repo))
                module.unlink()


if __name__ == '__main__':
    unittest.main()
