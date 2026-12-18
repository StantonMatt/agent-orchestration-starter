"""Scan, protection and deletion rules of bin/scratch-tidy, on throwaway trees only."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('scratch_tidy', str(ROOT / 'bin/scratch-tidy'))
spec = importlib.util.spec_from_loader(loader.name, loader)
tidy = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = tidy  # dataclasses look the module up
loader.exec_module(tidy)
UNIT_DIRS = tidy.unit_dirs  # the tests patch it to a throwaway folder

DAY = 86400
LATER = time.time() + 30 * DAY  # a clock 30 days ahead: everything made now is 30 days old


class TidyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / 'home'
        self.root = self.home / '.cache/agent-scratch'
        self.root.mkdir(parents=True)
        self.outside = Path(temp.name).resolve() / 'outside'
        self.outside.mkdir()
        self.units = self.home / '.config/systemd/user'
        self.units.mkdir(parents=True)
        for patch in (mock.patch.object(tidy, 'HOME', self.home),
                      mock.patch.object(tidy, 'LOG_FILE', self.home / '.cache/scratch-tidy/scratch-tidy.log'),
                      mock.patch.object(tidy, 'unit_dirs', return_value=[self.units]),
                      mock.patch.object(tidy, 'live_paths', return_value=set())):
            patch.start()
            self.addCleanup(patch.stop)
        self.lines = []

    def make(self, relative, data=b'x' * 4096):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def run_tidy(self, dry_run=False, now=LATER, days=14):
        with contextlib.redirect_stdout(io.StringIO()):
            return tidy.tidy(self.root, days, dry_run, now=now, out=self.lines.append)

    def test_old_tree_is_deleted_with_loose_files(self):
        self.make('proj/a/b/c.bin')
        self.make('proj/d.log')
        self.make('loose.log')
        self.assertEqual(self.run_tidy(), 0)
        self.assertEqual(list(self.root.iterdir()), [])
        log = tidy.LOG_FILE.read_text()
        self.assertIn(f'deleted {self.root}/proj ', log)
        self.assertRegex(log, r'total 2 entries, [0-9.]+ GB deleted\n$')

    def test_recent_file_keeps_its_folder_while_old_siblings_go(self):
        recent = self.make('active/new.txt')
        os.utime(recent, (LATER, LATER))
        self.make('active/old/blob.bin')
        self.make('stale/blob.bin')
        with mock.patch.object(tidy, 'DESCEND_BYTES', 0):
            self.run_tidy()
        self.assertTrue(recent.exists())
        self.assertFalse((self.root / 'active/old').exists(), 'old child of a large kept folder goes')
        self.assertFalse((self.root / 'stale').exists())

    def test_small_kept_folder_is_not_descended(self):
        recent = self.make('active/new.txt')
        os.utime(recent, (LATER, LATER))
        self.make('active/old/blob.bin')
        self.run_tidy()
        self.assertTrue((self.root / 'active/old/blob.bin').exists())

    def test_old_mtime_but_recent_ctime_is_kept(self):
        path = self.make('extracted/data/file.bin')
        month_ago = time.time() - 30 * DAY
        for item in (path, path.parent, path.parent.parent):
            os.utime(item, (month_ago, month_ago))
        self.run_tidy(now=time.time())  # real clock: ctime is now, so the tree is new
        self.assertTrue(path.exists())
        st = os.lstat(path)
        self.assertEqual(tidy.entry_time(st), st.st_ctime)

    def test_reading_a_file_is_not_use(self):
        tool = self.make('tools/venv/bin/python')
        os.utime(tool, (LATER, LATER - 60 * DAY))  # read "today", written long ago
        self.run_tidy()
        self.assertFalse((self.root / 'tools').exists())

    def test_keep_in_folder_ancestor_and_descendant(self):
        self.make('self/.keep', b'')
        self.make('self/blob.bin')
        self.make('ancestor/.keep', b'')
        self.make('ancestor/child/blob.bin')
        self.make('holder/deep/.keep', b'')
        self.make('holder/other/blob.bin')
        self.make('gone/blob.bin')
        with mock.patch.object(tidy, 'DESCEND_BYTES', 0):
            self.run_tidy()
        self.assertTrue((self.root / 'self/blob.bin').exists())
        self.assertTrue((self.root / 'ancestor/child/blob.bin').exists())
        self.assertTrue((self.root / 'holder/deep/.keep').exists())
        self.assertFalse((self.root / 'holder/other').exists(), 'siblings of a .keep path still go')
        self.assertFalse((self.root / 'gone').exists())

    def test_keep_in_root_keeps_everything(self):
        self.make('.keep', b'')
        self.make('proj/blob.bin')
        self.run_tidy()
        self.assertTrue((self.root / 'proj/blob.bin').exists())

    def test_unit_file_and_plist_references_are_kept(self):
        (self.units / 'svc.service').write_text('[Service]\nExecStart=%h/.cache/agent-scratch/svc/bin/run --flag\n'
                                                "WorkingDirectory='~/.cache/agent-scratch/workdir'\n")
        agents = self.home / 'Library/LaunchAgents'
        agents.mkdir(parents=True)
        (agents / 'x.plist').write_bytes(plistlib.dumps({'ProgramArguments': [f'{self.root}/mac/run.sh']}))
        self.make('svc/bin/run')
        self.make('svc/data/old.bin')
        self.make('workdir/sub/file')
        self.make('mac/run.sh')
        self.make('agent-scratch-other/file')
        self.make('unrelated/file')
        self.run_tidy()
        for kept in ('svc/bin/run', 'svc/data/old.bin', 'workdir/sub/file', 'mac/run.sh'):
            self.assertTrue((self.root / kept).exists(), kept)
        self.assertFalse((self.root / 'unrelated').exists())

    def test_reference_spellings(self):
        root = str(self.root)
        text = ('a ~/.cache/agent-scratch/one; $HOME/.cache/agent-scratch/two) ${HOME}/.cache/agent-scratch/three/x.'
                f' "{root}/four" {root}-other/no ~/.cache/agent-scratch/ ~/.cache/agent-scratch')
        found = tidy.referenced_paths(root, [text])
        self.assertEqual(found, {f'{root}/one', f'{root}/two', f'{root}/three/x', f'{root}/four'})

    def test_paths_in_use_are_kept(self):
        self.make('busy/sub/open.bin')
        self.make('idle/file')
        with mock.patch.object(tidy, 'live_paths', side_effect=lambda root, platform=None: {f'{root}/busy/sub/open.bin'}):
            self.run_tidy()
        self.assertTrue((self.root / 'busy/sub/open.bin').exists())
        self.assertFalse((self.root / 'idle').exists())

    @unittest.skipUnless(sys.platform.startswith('linux'), '/proc')
    def test_linux_live_paths_sees_an_open_file_and_maps(self):
        held = self.make('held/file.bin')
        with open(held, 'rb'):
            self.assertIn(str(held), tidy.linux_live_paths(str(self.root)))
        self.assertNotIn(str(held), tidy.linux_live_paths(str(self.root)))

    def test_parse_lsof_output(self):
        root = str(self.root)
        output = f'p123\nfcwd\nn{root}/proj\nftxt\nn/usr/lib/x\nf4\nn{root}/proj/a b.log\nn{root}-x/y\n'
        self.assertEqual(tidy.parse_lsof(output, root), {f'{root}/proj', f'{root}/proj/a b.log'})

    def test_in_use_check_failure_deletes_nothing(self):
        self.make('proj/file')
        with mock.patch.object(tidy, 'live_paths', side_effect=OSError('no /proc')):
            self.assertEqual(self.run_tidy(), 1)
        self.assertTrue((self.root / 'proj/file').exists())
        self.assertIn('deleting nothing', self.lines[-1])

    def test_symlink_is_removed_without_touching_its_target(self):
        target = self.outside / 'keep-me'
        target.mkdir()
        (target / 'data').write_text('precious')
        self.make('proj/file')
        os.symlink(target, self.root / 'proj/link')
        os.symlink(target, self.root / 'toplink')
        self.run_tidy()
        self.assertFalse(os.path.lexists(self.root / 'proj'))
        self.assertFalse(os.path.lexists(self.root / 'toplink'))
        self.assertEqual((target / 'data').read_text(), 'precious')

    def test_root_is_never_deleted(self):
        self.make('proj/file')
        self.run_tidy()
        self.assertTrue(self.root.is_dir())
        self.assertEqual(tidy.safe_root('/'), 'refusing root /: it holds the home folder')
        self.assertIsNotNone(tidy.safe_root(str(self.home)))
        self.assertIsNotNone(tidy.safe_root(str(self.home.parent)))
        self.assertIsNone(tidy.safe_root(str(self.root)))

    def test_missing_root_is_fine(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tidy.tidy(self.root / 'missing', 14, False, now=LATER, out=self.lines.append), 0)

    def test_dry_run_deletes_nothing(self):
        self.make('proj/file')
        self.make('loose.bin')
        self.assertEqual(self.run_tidy(dry_run=True), 0)
        self.assertTrue((self.root / 'proj/file').exists())
        self.assertTrue((self.root / 'loose.bin').exists())
        self.assertFalse(tidy.LOG_FILE.exists())
        self.assertIn(f'would delete {self.root}/proj ', '\n'.join(self.lines))
        self.assertRegex(self.lines[-1], r'^dry run: 2 entries, [0-9.]+ GB would be deleted')

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_unscannable_subtree_keeps_its_folder(self):
        self.make('proj/locked/secret')
        self.make('proj/fine/file')
        locked = self.root / 'proj/locked'
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        self.run_tidy()
        self.assertTrue((self.root / 'proj/fine/file').exists())
        os.chmod(locked, 0o755)
        self.assertTrue((locked / 'secret').exists())

    def test_vanishing_entry_marks_the_tree_incomplete(self):
        self.make('proj/a/file')
        real = os.scandir

        def flaky(path):
            if str(path).endswith('/proj/a'):
                raise FileNotFoundError(path)
            return real(path)

        with mock.patch.object(tidy.os, 'scandir', side_effect=flaky):
            tree = tidy.scan(str(self.root), os.lstat(self.root).st_dev)
        proj = next(c for c in tree.children if c.path.endswith('/proj'))
        self.assertFalse(proj.complete)
        self.assertEqual(tidy.select(tree, LATER, set()).delete, [])

    def test_entry_changed_after_the_scan_is_kept(self):
        self.make('proj/file')
        tree = tidy.scan(str(self.root), os.lstat(self.root).st_dev)
        (node,) = tidy.select(tree, LATER - 14 * DAY, set()).delete
        late = self.make('proj/late')
        os.utime(late, (LATER, LATER))
        self.assertEqual(tidy.remove(node, str(self.root), os.lstat(self.root).st_dev, LATER - 14 * DAY),
                         'changed since the scan; kept')
        self.assertTrue(late.exists())

    def test_symlinked_ancestor_is_never_followed(self):  # S1
        target = self.outside / 'target'
        target.write_bytes(b'x')
        (self.root / 'proj').mkdir()
        node = tidy.Node(str(self.root / 'proj/sub/target'), False, 0)
        os.symlink(self.outside, self.root / 'proj/sub')  # swapped in after the scan
        dev = os.lstat(self.root).st_dev
        with mock.patch.object(tidy.os, 'unlink') as unlink:
            self.assertEqual(tidy.remove(node, str(self.root), dev, LATER), 'no longer inside the scratch root; kept')
        unlink.assert_not_called()
        self.assertTrue(target.exists())

    def test_symlink_swapped_in_after_the_last_check_is_not_followed(self):  # S1, round 2
        victim = self.outside / 'target'
        (victim / 'deep').mkdir(parents=True)
        (victim / 'deep/file').write_bytes(b'x')
        (self.root / 'proj').mkdir()
        os.symlink(self.outside, self.root / 'proj/sub')
        node = tidy.Node(str(self.root / 'proj/sub/target'), True, 0)
        fresh = mock.Mock(complete=True, keep_inside=False, foreign_inside=False, newest=0, is_dir=True)
        dev = os.lstat(self.root).st_dev
        with mock.patch.object(tidy, 'anchored', return_value=True), mock.patch.object(tidy, 'scan', return_value=fresh):
            result = tidy.remove(node, str(self.root), dev, LATER)
        self.assertTrue(result.startswith('no longer inside the scratch root'))
        self.assertTrue((victim / 'deep/file').exists())

    def test_root_swapped_for_a_symlink_is_not_followed(self):  # S1, round 3
        (self.outside / 'proj/old').mkdir(parents=True)
        (self.outside / 'proj/old/file').write_bytes(b'x')
        root = str(self.root)
        st = os.lstat(root)
        os.rename(root, root + '.moved')
        os.symlink(self.outside, root)  # the root itself replaced after the scan
        node = tidy.Node(os.path.join(root, 'proj/old'), True, 0)
        fresh = mock.Mock(complete=True, keep_inside=False, foreign_inside=False, newest=0, is_dir=True)
        with mock.patch.object(tidy, 'anchored', return_value=True), mock.patch.object(tidy, 'scan', return_value=fresh):
            result = tidy.remove(node, root, st.st_dev, LATER, (), st.st_ino)
        os.unlink(root)
        os.rename(root + '.moved', root)
        self.assertTrue(result.startswith('no longer inside the scratch root'))
        self.assertTrue((self.outside / 'proj/old/file').exists())

    def test_read_only_folders_are_made_writable_and_removed(self):
        self.make('proj/cache/mod/file')
        for folder in ('proj/cache/mod', 'proj/cache'):
            os.chmod(self.root / folder, 0o555)  # like Go's module cache
        self.addCleanup(lambda: [os.chmod(p, 0o755) for p in (self.root / 'proj/cache', self.root / 'proj/cache/mod')
                                 if p.exists()])
        tree = tidy.scan(str(self.root), os.lstat(self.root).st_dev)
        (node,) = tidy.select(tree, LATER, set()).delete
        self.assertIsNone(tidy.remove(node, str(self.root), os.lstat(self.root).st_dev, LATER))
        self.assertFalse((self.root / 'proj').exists())

    def test_files_owned_by_another_user_keep_their_folder(self):
        self.make('proj/mine/file')
        self.make('proj/theirs/file')
        self.make('proj/mixed/mine')
        self.make('proj/mixed/theirs-file')
        real = os.lstat

        def owned(path, *args, **kwargs):
            st = real(path, *args, **kwargs)
            if '/theirs' in str(path):
                fields = {name: getattr(st, name) for name in dir(st) if name.startswith('st_')}
                return types.SimpleNamespace(**dict(fields, st_uid=os.getuid() + 1))
            return st

        with mock.patch.object(tidy.os, 'lstat', side_effect=owned), \
                mock.patch.object(os.DirEntry, 'stat', lambda e, follow_symlinks=True: owned(e.path)):
            tree = tidy.scan(str(self.root), os.lstat(self.root).st_dev)
        plan = tidy.select(tree, LATER, set(), descend_bytes=0)
        self.assertEqual(sorted(n.path for n in plan.delete),
                         [str(self.root / 'proj/mine'), str(self.root / 'proj/mixed/mine')])

    def test_tree_is_removed_through_descriptors(self):
        tree = self.root / 'proj/old'
        (tree / 'a/b').mkdir(parents=True)
        (tree / 'a/b/file').write_bytes(b'x')
        os.symlink(self.outside, tree / 'link')
        (self.outside / 'kept').write_bytes(b'x')
        node = tidy.Node(str(tree), True, 0)
        fresh = mock.Mock(complete=True, keep_inside=False, foreign_inside=False, newest=0, is_dir=True)
        with mock.patch.object(tidy, 'scan', return_value=fresh):
            self.assertIsNone(tidy.remove(node, str(self.root), os.lstat(self.root).st_dev, LATER))
        self.assertFalse(tree.exists())
        self.assertTrue((self.outside / 'kept').exists())

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_linux_live_paths_fails_closed_on_own_processes_only(self):  # S2
        proc = self.outside / 'proc'
        held = self.make('held/file.bin')
        uid, gid = os.getuid(), os.getgid()

        def status(caps='0000000000000000', g=gid):
            return f'Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{g}\t{g}\t{g}\t{g}\nCapPrm:\t{caps}\n'

        (proc / 'self').mkdir(parents=True)
        (proc / 'self/status').write_text(status())
        for pid in ('1', '2', '3', '4'):
            (proc / pid / 'fd').mkdir(parents=True)
            os.symlink(self.outside, proc / pid / 'cwd')
            os.symlink('/usr/bin/true', proc / pid / 'exe')
            (proc / pid / 'maps').write_text('')
            (proc / pid / 'status').write_text(status())
        os.symlink(held, proc / '1/fd/3')
        (proc / '3/status').write_text(status(caps='0000000800000000'))  # ours but more privileged
        (proc / '4/status').write_text(status(g=gid + 1))  # ours but another group (a container)
        for pid in ('3', '4'):
            os.chmod(proc / pid / 'fd', 0)
            self.addCleanup(os.chmod, proc / pid / 'fd', 0o755)
        self.assertEqual(tidy.linux_live_paths(str(self.root), str(proc)), {str(held)})
        os.chmod(proc / '2/fd', 0)
        self.addCleanup(os.chmod, proc / '2/fd', 0o755)
        with self.assertRaises(PermissionError):
            tidy.linux_live_paths(str(self.root), str(proc))
        with mock.patch.object(tidy.os, 'getuid', return_value=os.getuid() + 1):
            self.assertEqual(tidy.linux_live_paths(str(self.root), str(proc)), set(), "other users' are skipped")

    def test_protections_are_refreshed_before_deleting(self):  # S3
        recent = self.make('active/new.txt')
        os.utime(recent, (LATER, LATER))
        self.make('active/old/blob.bin')
        self.make('busy/file')
        self.make('idle/file')
        calls = []

        def live(root, platform=None):
            calls.append(root)
            if len(calls) == 1:
                return set()
            (self.root / 'active/.keep').write_bytes(b'')  # pinned and opened while the tree was scanned
            return {f'{root}/busy/file'}

        with mock.patch.object(tidy, 'DESCEND_BYTES', 0), mock.patch.object(tidy, 'live_paths', side_effect=live):
            self.run_tidy()
        self.assertEqual(len(calls), 2)
        self.assertTrue((self.root / 'active/old/blob.bin').exists())
        self.assertTrue((self.root / 'busy/file').exists())
        self.assertFalse((self.root / 'idle').exists())

    def test_incomplete_folder_is_not_descended(self):  # S4
        self.make('proj/a/file')
        self.make('proj/old/file')
        real = os.scandir

        def flaky(path):
            if str(path).endswith('/proj/a'):
                raise PermissionError(path)
            return real(path)

        with mock.patch.object(tidy.os, 'scandir', side_effect=flaky):
            tree = tidy.scan(str(self.root), os.lstat(self.root).st_dev)
        self.assertEqual(tidy.select(tree, LATER, set(), descend_bytes=0).delete, [])

    def test_service_dirs_include_system_wide_locations(self):  # S7
        self.assertEqual(UNIT_DIRS(), [self.home / '.config/systemd/user', Path('/etc/systemd/user'),
                                       Path('/etc/systemd/system')])
        self.assertEqual(tidy.plist_dirs(), [self.home / 'Library/LaunchAgents', Path('/Library/LaunchAgents')])

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_unreadable_service_config_deletes_nothing(self):  # S8
        self.make('proj/file')
        unit = self.units / 'svc.service'
        unit.write_text('[Service]\n')
        os.chmod(unit, 0)
        self.addCleanup(os.chmod, unit, 0o644)
        self.assertEqual(self.run_tidy(), 1)
        self.assertIn('deleting nothing', self.lines[-1])
        os.chmod(unit, 0o644)
        sub = self.units / 'default.target.wants'
        sub.mkdir()
        os.chmod(sub, 0)
        self.addCleanup(os.chmod, sub, 0o755)
        self.assertEqual(self.run_tidy(), 1)
        self.assertTrue((self.root / 'proj/file').exists())
        self.assertIn('deleting nothing', tidy.LOG_FILE.read_text())

    def test_days_must_be_finite_and_positive(self):  # S9
        self.make('proj/file')
        for days in ('nan', 'inf', '0', '-1'):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                tidy.main(['--dry-run', '--days', days, '--root', str(self.root)])
        self.assertTrue((self.root / 'proj/file').exists())

    def test_log_rotates_past_its_limit(self):
        tidy.LOG_FILE.parent.mkdir(parents=True)
        tidy.LOG_FILE.write_text('x' * (tidy.LOG_MAX_BYTES + 1))
        tidy.rotate_log()
        self.assertFalse(tidy.LOG_FILE.exists())
        self.assertTrue(tidy.LOG_FILE.with_name('scratch-tidy.log.1').exists())


class InstallTest(unittest.TestCase):
    def test_install_writes_units_idempotently_without_touching_a_fake_homes_manager(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.object(tidy, 'HOME', Path(home)), \
                mock.patch.object(tidy, 'STATE_DIR', Path(home) / '.cache/scratch-tidy'), \
                mock.patch.object(tidy.subprocess, 'run', side_effect=AssertionError('no service manager')), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tidy.install('linux'), 0)
            units = Path(home) / '.config/systemd/user'
            timer = (units / 'scratch-tidy.timer').read_text()
            service = (units / 'scratch-tidy.service').read_text()
            self.assertIn('OnCalendar=*-*-* 05:30:00', timer)
            self.assertIn('Persistent=true', timer)
            for line in ('ExecStart=%h/.local/bin/scratch-tidy', 'Nice=19', 'IOSchedulingClass=idle', 'Type=oneshot'):
                self.assertIn(line, service)
            before = (units / 'scratch-tidy.timer').stat().st_mtime_ns
            self.assertEqual(tidy.install('linux'), 0)
            self.assertEqual((units / 'scratch-tidy.timer').stat().st_mtime_ns, before)
            self.assertEqual(tidy.install('darwin'), 0)
            plist = plistlib.loads((Path(home) / f'Library/LaunchAgents/{tidy.MAC_LABEL}.plist').read_bytes())
            self.assertEqual(plist['ProgramArguments'], [f'{home}/.local/bin/scratch-tidy'])
            self.assertEqual(plist['StartCalendarInterval'], {'Hour': 5, 'Minute': 30})
            self.assertEqual((plist['LowPriorityIO'], plist['Nice']), (True, 19))


if __name__ == '__main__':
    unittest.main()
