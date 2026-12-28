"""Synthetic local backups. No credentials or live Gmail requests."""

from contextlib import closing, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

import gyb
import gyb_health


class LocalBackup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='GYB #? ')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / 'backup'
        self.folder.mkdir()
        self.path = self.folder / 'msg-db.sqlite'
        self.snapshots = self.folder / 'db-snapshots'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        gyb.initializeDB(self.db, 'test@example.invalid')

    def message(self, name='2026/1/1/a.eml', data=b'mail', score=None):
        with self.db:
            num = self.db.execute('INSERT INTO messages(message_filename) VALUES (?)', (name,)).lastrowid
            if score is not None:
                self.db.execute('INSERT INTO message_integrity VALUES (?, ?, 10, 4, ?, ?)',
                                (num, 'a' * 64, score, '2000-01-01 00:00:00'))
        if data is not None:
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return path

    def invoke(self, action='health-report', *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), \
                patch.object(gyb, 'doGYBCheckForUpdates', side_effect=AssertionError), \
                patch.object(gyb, 'getValidOauth2TxtCredentials', side_effect=AssertionError), \
                patch.object(gyb, 'buildGAPIObject', side_effect=AssertionError), \
                patch.object(gyb, 'file_sha256', side_effect=AssertionError), \
                patch('socket.socket', side_effect=AssertionError):
            try:
                gyb.main(['--action', action, '--local-folder', str(self.folder), *args])
            except SystemExit as exc:
                code = exc.code
                if isinstance(code, str):
                    print(code)
                    code = 1
            else:
                code = 0
        self.assertEqual(code, status, output.getvalue())
        return output.getvalue()

    def contents(self):
        return {p.relative_to(self.folder): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.folder.rglob('*') if p.is_file()}

    def snapshot(self, *args, status=0):
        return self.invoke('snapshot-db', *args, status=status)


class BackupTests(LocalBackup):
    def test_require_folder_and_restrict_keep_to_positive_snapshot_count(self):
        for args in (['--action', 'health-report'], ['--action', 'snapshot-db'],
                     ['--action', 'health-report', '--local-folder', '', '--email', 'a@b.test'],
                     ['--snapshot-keep', '14']):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as exc:
                gyb.main(args)
            self.assertEqual(exc.exception.code, 2)
        for value in ('0', '-1', '1.5'):
            self.snapshot('--snapshot-keep', value, status=2)
        self.invoke('health-report', '--snapshot-keep', '1', status=2)
        self.assertFalse(self.snapshots.exists())

    def test_missing_database_and_folder_never_created(self):
        self.db.close()
        self.path.unlink()
        for exists in (True, False):
            if not exists:
                self.folder.rmdir()
            self.invoke(status=2)
            self.snapshot(status=1)
            self.assertEqual(self.folder.exists(), exists)
            self.assertFalse(self.path.exists())
            self.assertFalse(self.snapshots.exists())

    def test_wrong_schema_is_incomplete_not_corruption(self):
        for sql in ("UPDATE settings SET value='7' WHERE name='db_version'",
                    "DROP TABLE settings"):
            with self.db:
                self.db.execute(sql)
            report = self.invoke(status=2)
            self.assertNotIn('corrupt', report)
            self.assertIn('INCOMPLETE', report)
            self.snapshot(status=1)
            self.assertFalse(self.snapshots.exists())

    def test_corruption_and_empty_database_preserve_snapshots(self):
        self.snapshot()
        self.db.close()
        for data in (b'not a database', b''):
            self.path.write_bytes(data)
            before = self.contents()
            self.assertIn('SQLite database: corrupt', self.invoke(status=1))
            self.snapshot('--snapshot-keep', '1', status=1)
            self.assertEqual(self.contents(), before)

    def test_integrity_check_detects_damaged_index(self):
        with self.db:
            self.db.execute("INSERT INTO labels VALUES (7, 'INBOX')")
            root, = self.db.execute("SELECT rootpage FROM sqlite_master WHERE name='labelidx'").fetchone()
            page_size, = self.db.execute('PRAGMA page_size').fetchone()
        self.db.close()
        # Clear the index leaf's cell count, leaving table rows readable.
        with self.path.open('r+b') as db:
            db.seek((root - 1) * page_size + 3)
            db.write(b'\0\0')
        self.assertIn('SQLite database: corrupt', self.invoke(status=1))
        self.snapshot(status=1)
        self.assertFalse(list(self.snapshots.glob('*')))

    def test_legacy_database_remains_unmigrated(self):
        self.message()
        self.db.execute('DROP TABLE message_integrity')
        before = self.contents()
        self.assertIn('Confidence 0: 1 (100.00%)', self.invoke())
        self.assertEqual(self.contents(), before)
        self.snapshot()
        for path in (self.path, *self.snapshots.iterdir()):
            with closing(sqlite3.connect(path)) as db:
                self.assertFalse(gyb.has_table(db, 'message_integrity'))
                self.assertFalse(gyb.has_table(db, 'pending_repairs'))

    def test_symlink_database_sidecar_and_backup_folder_refused(self):
        self.db.close()
        target = self.path.rename(self.root / 'outside')
        self.path.symlink_to(target)
        self.invoke(status=2)
        self.snapshot(status=1)
        self.path.unlink()
        target.rename(self.path)
        sidecar = self.folder / 'msg-db.sqlite-wal'
        sidecar.symlink_to(self.root / 'absent')
        self.invoke(status=2)
        self.snapshot(status=1)
        sidecar.unlink()
        original = self.folder.rename(self.root / 'original')
        self.folder.symlink_to(original, target_is_directory=True)
        self.invoke(status=2)
        self.snapshot(status=1)
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_wal_snapshot_includes_committed_rows_only_and_health_is_read_only(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        self.message(score=3)
        self.db.execute("INSERT INTO messages(message_filename) VALUES ('unfinished.eml')")
        before = self.contents()
        self.assertIn('WAL', self.invoke(status=2))
        self.assertEqual(self.contents(), before)
        self.snapshot()
        copy, = self.snapshots.iterdir()
        with closing(sqlite3.connect(copy.as_uri() + '?immutable=1', uri=True)) as db:
            self.assertEqual(db.execute('SELECT message_filename FROM messages').fetchall(),
                             [('2026/1/1/a.eml',)])
            self.assertEqual(db.execute('SELECT confidence FROM message_integrity').fetchall(), [(3,)])
        self.db.close()
        before = self.contents()
        self.invoke()
        self.snapshot()
        self.assertFalse(Path(str(self.path) + '-wal').exists())
        self.assertFalse(Path(str(self.path) + '-shm').exists())
        self.assertEqual(before[Path(self.path.name)], self.contents()[Path(self.path.name)])

    def test_hot_journal_never_recovered_by_health_check(self):
        self.db.close()
        journal = self.folder / 'msg-db.sqlite-journal'
        journal.write_bytes(bytes.fromhex('d9d505f920a163d7') + bytes(1024))
        before = self.contents()
        self.invoke(status=2)
        self.snapshot(status=1)
        self.assertEqual(self.contents(), before)


class HealthTests(LocalBackup):
    def test_recorded_distribution_is_historical_and_never_recomputed(self):
        for i, score in enumerate((-1, None, 1, 2, 3)):
            self.message(f'{i}.eml', score=score)
        before = self.contents()
        report = self.invoke(status=1)
        self.assertEqual(before, self.contents())
        for field in ('SQLite database: OK', 'Total messages: 5', 'Last recorded confidence',
                      'Messages that failed their last recorded verification: 1', 'verify-local',
                      'Current files', 'Overall backup health: PROBLEMS'):
            self.assertIn(field, report)
        for score in range(-1, 4):
            self.assertIn(f'Confidence {score}: 1 (20.00%)', report)

    def test_unverified_and_lower_positive_scores_are_healthy(self):
        for i, score in enumerate((None, 0, 1, 2)):
            self.message(f'{i}.eml', score=score)
        report = self.invoke()
        self.assertIn('Messages that failed their last recorded verification: 0', report)
        self.assertIn('Overall backup health: HEALTHY', report)

    def test_incomplete_takes_priority_over_historical_failures(self):
        self.message('first.eml', score=-1)
        self.message('second.eml', score=-1)
        before = self.contents()
        with patch('os.scandir', side_effect=PermissionError):
            report = self.invoke(status=2)
        self.assertIn('Messages that failed their last recorded verification: 2', report)
        self.assertIn('Overall backup health: INCOMPLETE', report)
        self.assertEqual(before, self.contents())

    def save_during_scan(self):
        # A second connection must be able to commit immediately in rollback mode.
        self.db.execute('PRAGMA busy_timeout=0')
        with patch.dict(sqlite3.adapters), patch.object(gyb, 'sqlcur', self.db.cursor(), create=True), self.db:
            sqlite3.register_adapter(gyb.datetime.datetime, gyb.adapt_datetime_epoch)
            gyb.save_message({'id': 'new', 'internalDate': '1000'}, ['INBOX'], b'new mail')

    def test_backup_can_commit_during_directory_scan(self):
        self.message('first.eml')
        scan = os.scandir
        saved = False

        def overlapping_scan(fd):
            nonlocal saved
            if not saved:
                self.save_during_scan()
                saved = True
            return scan(fd)

        with patch('os.scandir', side_effect=overlapping_scan):
            report = self.invoke()
        self.assertTrue(saved)
        self.assertIn('Total messages: 2', report)
        self.assertIn('Untracked message files: 0', report)

    def test_backup_can_commit_during_recorded_file_checks(self):
        self.message('first.eml')
        size = gyb_health.message_size

        def overlapping_check(fd, name):
            self.save_during_scan()
            return size(fd, name)

        with patch.object(gyb_health, 'message_size', side_effect=overlapping_check):
            report = self.invoke()
        self.assertIn('Total messages: 1', report)
        self.assertIn('Total messages: 2', self.invoke())

    def test_empty_backup_and_storage_exclusions(self):
        for name in ('pending-repairs', 'quarantine', 'db-snapshots'):
            directory = self.folder / name / 'subdir'
            directory.mkdir(parents=True)
            (directory / 'old.eml').touch()
        (self.folder / 'other.txt').touch()
        report = self.invoke()
        self.assertIn('Total messages: 0', report)
        self.assertIn('Confidence 0: 0 (0.00%)', report)
        self.assertIn('Untracked message files: 0', report)

    def test_missing_empty_and_untracked(self):
        self.message('missing/folder/a.eml', None, 3)
        self.message('missing.eml', None, 3)
        self.message('empty.eml', b'', 3)
        kept = self.message(score=3)
        kept.with_name('orphan.EML').touch()
        (self.folder / 'orphan.eml').touch()
        before = self.contents()
        report = self.invoke(status=1)
        self.assertEqual(before, self.contents())
        for field in ('Missing message files: 2', 'Empty message files: 1',
                      'Untracked message files: 2', 'Confidence 3: 4 (100.00%)',
                      'missing/folder/a.eml', 'missing.eml', 'empty.eml',
                      '2026/1/1/orphan.EML', 'orphan.eml',
                      'Overall backup health: PROBLEMS'):
            self.assertIn(field, report)

    def test_path_samples_are_bounded_per_category_with_full_totals(self):
        for i in range(25):
            self.message(f'absent/{i}.eml', None)
            self.message(f'empty/{i}.eml', b'')
            (self.folder / f'orphan-{i}.eml').touch()
        report = self.invoke(status=1)
        for kind in ('Missing', 'Empty', 'Untracked'):
            self.assertIn(f'{kind} message files: 25', report)
        for prefix in ('absent/', 'empty/', 'orphan-'):
            self.assertEqual(report.count(prefix), 5)
        self.assertEqual(report.count('20 more'), 3)

    def test_paths_cannot_inject_log_lines_or_unbounded_text(self):
        self.message('missing/\n\x1b[31m' + 'x' * 10000 + '.eml', None)
        report = self.invoke(status=1)
        self.assertIn('missing/', report)
        self.assertNotIn('\x1b', report)
        self.assertNotIn('missing/\n', report)
        self.assertLess(len(report), 1000)

    def test_untracked_alone_is_a_problem(self):
        (self.folder / 'extra.eml').touch()
        self.assertIn('Untracked message files: 1', self.invoke(status=1))

    def test_pending_repairs_and_multiple_versions_grouped_like_review(self):
        with patch.object(gyb, 'sqlcur', self.db.cursor(), create=True), \
                redirect_stdout(io.StringIO()), self.db:
            for uid, reference, digest in [('a', '1', '1'), ('b', '2', '3'),
                                           ('c', '3', '3'), ('c', '3', '4')]:
                gyb.record_pending(ord(uid), uid, uid + '.eml', None, None, digest, 1, reference, 1)
        before = self.contents()
        self.assertIn('Pending repairs: 1\nConflicts: 2', self.invoke(status=1))
        self.assertEqual(before, self.contents())

    def test_unreadable_file_is_incomplete_even_with_other_damage(self):
        self.message('unreadable.eml', b'')
        real_open = os.open

        def denied(name, *args, **kwargs):
            if name == 'unreadable.eml':
                raise PermissionError
            return real_open(name, *args, **kwargs)

        with patch('os.open', side_effect=denied):
            for missing in (0, 1):
                report = self.invoke(status=2)
                self.assertIn('Inaccessible or unsafe message files: 1', report)
                self.assertIn('unreadable.eml', report)
                self.assertIn('Empty message files: 0', report)
                self.assertIn(f'Missing message files: {missing}', report)
                self.assertIn('INCOMPLETE', report)
                self.message('absent.eml', None)

    def test_directory_scan_errors_are_incomplete(self):
        self.message()
        with patch('os.scandir', side_effect=PermissionError):
            self.assertIn('Directory scan errors: 1', self.invoke(status=2))

    def test_directory_errors_and_inaccessible_paths_have_separate_limits(self):
        for i in range(12):
            self.message(f'blocked-{i}/mail.eml')
        open_directory = gyb_health.open_directory

        def denied(folder, relative):
            if relative.name.startswith('blocked-'):
                raise PermissionError
            return open_directory(folder, relative)

        with patch.object(gyb_health, 'open_directory', side_effect=denied):
            report = self.invoke(status=2)
        self.assertIn('Directory scan errors: 12', report)
        self.assertIn('Inaccessible or unsafe message files: 12', report)
        self.assertIn('Missing message files: 0', report)
        self.assertEqual(report.count('blocked-'), 10)
        self.assertEqual(report.count('/mail.eml'), 5)
        self.assertEqual(report.count('7 more'), 2)

    def test_unsafe_recorded_paths_and_links_never_followed(self):
        outside = self.root / 'outside.eml'
        outside.touch()
        (self.folder / 'link.eml').symlink_to(outside)
        (self.folder / 'link').symlink_to(self.root, target_is_directory=True)
        names = ('link.eml', 'link/outside.eml', '../outside.eml', str(outside), None,
                 'db-snapshots/b.eml', 'quarantine/b.eml', 'pending-repairs/b.eml')
        for name in names:
            self.message(name, None)
        report = self.invoke(status=2)
        self.assertIn(f'Inaccessible or unsafe message files: {len(names)}', report)
        for field in ('Empty', 'Missing', 'Untracked'):
            self.assertIn(f'{field} message files: 0', report)

    def test_interruption_and_io_errors_are_incomplete(self):
        before = self.contents()
        for exc in (KeyboardInterrupt, sqlite3.OperationalError('disk I/O error')):
            with patch.object(gyb_health, 'check_database', side_effect=exc):
                self.assertIn('INCOMPLETE', self.invoke(status=2))
        self.assertEqual(before, self.contents())


class SnapshotTests(LocalBackup):
    def test_private_validated_copy_preserves_historical_evidence(self):
        self.message(score=3)
        with self.db:
            self.db.execute("INSERT INTO uids VALUES (1, 'a')")
            self.db.execute("INSERT INTO labels VALUES (1, 'Important')")
        before = self.path.read_bytes()
        report = self.snapshot()
        self.assertEqual(self.path.read_bytes(), before)
        copy, = self.snapshots.iterdir()
        self.assertIn(str(copy), report)
        self.assertIn('kept 1, pruned 0 (limit 14)', report)
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.snapshots.stat().st_mode), 0o700)
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(list(db.iterdump()), list(self.db.iterdump()))

    def test_default_and_explicit_retention_use_timestamp(self):
        self.snapshot()
        first, = self.snapshots.iterdir()
        for _ in range(13):
            self.snapshot()
        self.assertEqual(len(list(self.snapshots.iterdir())), 14)
        os.utime(first, (2100000000, 2100000000))
        self.assertIn('kept 14, pruned 1', self.snapshot())
        self.assertFalse(first.exists())
        newest = max(self.snapshots.iterdir())
        self.assertIn('kept 2, pruned 13', self.snapshot('--snapshot-keep', '2'))
        self.assertTrue(newest.exists())
        self.assertEqual(len(list(self.snapshots.iterdir())), 2)

    def test_retention_ignores_unrelated_files_links_and_invalid_dates(self):
        self.snapshot()
        original, = self.snapshots.iterdir()
        for name in ('history.sqlite', 'gyb-20200101.sqlite', '.gyb-old.tmp',
                     'gyb-20000231T010203.123456Z-abcdef1234567890.sqlite'):
            other = self.snapshots / name
            other.write_bytes(original.read_bytes())
            other.chmod(0o600)
        unrelated = self.snapshots / gyb_health.snapshot_name()
        unrelated.write_bytes(b'notes')
        unrelated.chmod(0o600)
        link = self.snapshots / gyb_health.snapshot_name()
        link.symlink_to(self.path)
        hardlink = self.snapshots / gyb_health.snapshot_name()
        os.link(self.path, hardlink)
        subdir = self.snapshots / gyb_health.snapshot_name()
        subdir.mkdir()
        (subdir / 'data').touch()
        before = self.contents()
        del before[original.relative_to(self.folder)]
        self.assertIn('kept 1, pruned 1', self.snapshot('--snapshot-keep', '1'))
        self.assertFalse(original.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(hardlink.samefile(self.path))
        after = self.contents()
        self.assertEqual({name: after[name] for name in before}, before)

    def test_symlink_or_shared_writable_snapshot_directory_refused(self):
        outside = self.root / 'outside'
        outside.mkdir()
        self.snapshots.symlink_to(outside, target_is_directory=True)
        self.snapshot(status=1)
        self.assertEqual(list(outside.iterdir()), [])
        self.snapshots.unlink()
        self.snapshots.mkdir()
        self.snapshots.chmod(0o777)
        self.snapshot(status=1)
        self.assertEqual(list(self.snapshots.iterdir()), [])

    def test_collisions_never_replace_previous_copy_or_follow_link(self):
        self.snapshot()
        first, = self.snapshots.iterdir()
        saved = first.read_bytes()
        self.message()
        link = self.snapshots / gyb_health.snapshot_name()
        link.symlink_to(self.root / 'missing')
        next_name = gyb_health.snapshot_name()
        with patch.object(gyb_health, 'snapshot_name', side_effect=[first.name, link.name, next_name]):
            self.snapshot()
        self.assertTrue(link.is_symlink())
        self.assertFalse(link.exists())
        self.assertEqual(first.read_bytes(), saved)
        self.assertNotEqual((self.snapshots / next_name).read_bytes(), saved)
        with patch.object(gyb_health, 'snapshot_name', return_value=first.name):
            self.snapshot('--snapshot-keep', '1', status=1)
        self.assertEqual(first.read_bytes(), saved)
        self.assertEqual(len(list(self.snapshots.iterdir())), 3)

    def test_clock_rollback_keeps_newly_validated_copy(self):
        self.snapshot()
        older = 'gyb-20000101T010203.123456Z-abcdef1234567890.sqlite'
        with patch.object(gyb_health, 'snapshot_name', return_value=older):
            self.snapshot('--snapshot-keep', '1')
        self.assertEqual(list(self.snapshots.iterdir()), [self.snapshots / older])

    def test_validation_failure_cleans_temp_and_never_prunes(self):
        self.snapshot()
        self.snapshot()
        before = self.contents()

        def reject(conn, version):
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(len(list(self.snapshots.glob('*.sqlite'))), 2)
            self.assertEqual(len(list(self.snapshots.glob('*.tmp'))), 1)
            raise gyb_health.CorruptDatabase('bad copy')

        with patch.object(gyb_health, 'check_database', side_effect=reject):
            self.assertIn('bad copy', self.snapshot('--snapshot-keep', '1', status=1))
        self.assertEqual(self.contents(), before)

    def test_failed_write_sync_or_publication_preserves_previous_copies(self):
        self.snapshot()
        self.snapshot()
        before = self.contents()
        for target in ('gyb_health.write_snapshot', 'os.fsync', 'os.link'):
            with self.subTest(target=target), patch(target, side_effect=OSError('disk full')):
                self.assertIn('disk full', self.snapshot('--snapshot-keep', '1', status=1))
            self.assertEqual(self.contents(), before)

    def test_interruption_cleans_temp_without_pruning(self):
        self.snapshot()
        before = self.contents()
        for target in ('gyb_health.write_snapshot', 'gyb_health.check_database', 'os.link'):
            with self.subTest(target=target), patch(target, side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                self.snapshot('--snapshot-keep', '1')
            self.assertEqual(self.contents(), before)

    def test_directory_sync_failure_skips_retention(self):
        self.snapshot()
        first, = self.snapshots.iterdir()
        with patch('os.fsync', side_effect=[None, OSError('directory sync failed')]):
            report = self.snapshot('--snapshot-keep', '1', status=1)
        self.assertIn('Database snapshot:', report)
        self.assertIn('directory sync failed', report)
        self.assertTrue(first.exists())
        self.assertEqual(len(list(self.snapshots.iterdir())), 2)

    def test_pruning_failure_reports_new_location_and_returns_failure(self):
        self.snapshot()
        first, = self.snapshots.iterdir()
        unlink = os.unlink

        def denied(name, **kwargs):
            if name == first.name:
                raise PermissionError('cannot remove old copy')
            unlink(name, **kwargs)

        with patch('os.unlink', side_effect=denied):
            report = self.snapshot('--snapshot-keep', '1', status=1)
        self.assertIn('cannot remove old copy', report)
        new, = set(self.snapshots.iterdir()) - {first}
        self.assertIn(str(new), report)
        self.assertTrue(first.is_file())

    def test_overlapping_snapshot_job_cannot_prune(self):
        import fcntl

        self.snapshot()
        before = self.contents()
        with gyb_health.open_directory(self.folder, Path('db-snapshots')) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.snapshot('--snapshot-keep', '1', status=1)
        self.assertEqual(self.contents(), before)

    def test_swapped_temp_neither_published_nor_deleted(self):
        self.snapshot()
        first, = self.snapshots.iterdir()
        other = self.root / 'unrelated'
        other.write_bytes(b'other')

        def swap(source, path, version):
            path.unlink()
            path.symlink_to(other)

        with patch.object(gyb_health, 'write_snapshot', side_effect=swap):
            self.snapshot('--snapshot-keep', '1', status=1)
        self.assertEqual(list(self.snapshots.glob('*.sqlite')), [first])
        swapped, = self.snapshots.glob('*.tmp')
        self.assertTrue(swapped.is_symlink())
        self.assertEqual(other.read_bytes(), b'other')

    def test_missing_publication_stops_retention(self):
        self.snapshot()
        before = self.contents()
        with patch('os.link', return_value=None):
            self.snapshot('--snapshot-keep', '1', status=1)
        self.assertEqual(self.contents(), before)

    def test_retention_rechecks_identity_before_removing(self):
        self.snapshot()
        previous, = self.snapshots.iterdir()
        real_stat = os.stat
        replacement = self.root / 'unrelated'
        replacement.write_bytes(b'other')
        seen = False

        def swap(name, *args, **kwargs):
            nonlocal seen
            if name == previous.name:
                if seen:
                    replacement.replace(previous)
                seen = True
            return real_stat(name, *args, **kwargs)

        with patch('os.stat', side_effect=swap):
            self.assertIn('Retention incomplete', self.snapshot('--snapshot-keep', '1', status=1))
        self.assertEqual(previous.read_bytes(), b'other')
