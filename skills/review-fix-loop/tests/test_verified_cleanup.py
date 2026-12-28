"""Reporting snapshots retain unknown names and tolerate collected cgroups."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).absolute().parents[1] / 'scripts/run_worker.py'  # not resolve(): delegate-work links here
if not SCRIPT.exists():
    SCRIPT = SCRIPT.with_name('run_review_pass.py')
spec = importlib.util.spec_from_file_location('verified_launcher', SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class SnapshotVerificationTest(unittest.TestCase):
    def snapshots(self):
        return (launcher.scope_processes,)

    def test_unreadable_comm_keeps_pid_and_marks_snapshot_incomplete(self):
        for snapshot in self.snapshots():
            with self.subTest(snapshot=snapshot), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'cgroup.procs').write_text('101 102\n')
                original = Path.read_text

                def read(path, *args, **kwargs):
                    if str(path) == '/proc/101/comm':
                        raise PermissionError('denied')
                    if str(path) == '/proc/102/comm':
                        return 'server\n'
                    return original(path, *args, **kwargs)
                errors = []
                with patch.object(Path, 'read_text', read):
                    members = snapshot(str(root), errors=errors)
                self.assertEqual(members, [{'pid': 101, 'command': '<unknown>'},
                                           {'pid': 102, 'command': 'server'}])
                self.assertTrue(errors)

    def test_unreadable_membership_and_traversal_mark_snapshot_incomplete(self):
        for snapshot in self.snapshots():
            for failure in ('membership', 'traversal'):
                with self.subTest(snapshot=snapshot, failure=failure), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / 'cgroup.procs').write_text('')
                    nested = root / 'nested'
                    nested.mkdir()
                    (nested / 'cgroup.procs').write_text('')
                    original_read, original_scan = Path.read_text, os.scandir

                    def read(path, *args, **kwargs):
                        if failure == 'membership' and path == nested / 'cgroup.procs':
                            raise PermissionError('membership denied')
                        return original_read(path, *args, **kwargs)

                    def scan(path):
                        if failure == 'traversal' and Path(path) == nested:
                            raise PermissionError('traversal denied')
                        return original_scan(path)
                    errors = []
                    with patch.object(Path, 'read_text', read), patch.object(os, 'scandir', scan):
                        self.assertEqual(snapshot(str(root), errors=errors), [])
                    self.assertTrue(errors)


    def test_collected_cgroup_is_empty_only_when_previously_started(self):
        for snapshot in self.snapshots():
            for started in (False, True):
                with self.subTest(snapshot=snapshot, started=started), \
                        tempfile.TemporaryDirectory() as directory:
                    errors = []
                    self.assertEqual(snapshot(str(Path(directory) / 'collected'), errors=errors,
                                              missing_is_empty=started), [])
                    self.assertEqual(bool(errors), not started)

    def test_collection_during_membership_read_is_empty(self):
        for snapshot in self.snapshots():
            with self.subTest(snapshot=snapshot), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'scope'
                root.mkdir()
                members = root / 'cgroup.procs'
                members.write_text('')
                original = Path.read_text

                def read(path, *args, **kwargs):
                    if path == members:
                        members.unlink()
                        root.rmdir()
                    return original(path, *args, **kwargs)

                errors = []
                with patch.object(Path, 'read_text', read):
                    self.assertEqual(snapshot(str(root), errors=errors, missing_is_empty=True), [])
                self.assertEqual(errors, [])



