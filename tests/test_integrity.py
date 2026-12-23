import hashlib
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import gyb


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = sqlite3.connect(self.folder / 'msg-db.sqlite')
        self.addCleanup(self.db.close)
        gyb.initializeDB(self.db, 'test@example.invalid')
        self.db.execute("INSERT INTO messages VALUES (42, 'test.eml', 123)")
        self.db.commit()
        self.path = self.folder / 'test.eml'
        self.path.write_bytes(b'abc')
        self.digest = hashlib.sha256(b'abc').hexdigest()

    def verify(self, score):
        args = ['--action', 'verify-local', '--local-folder', str(self.folder)]
        with patch('sys.stdout', new_callable=io.StringIO) as output, \
                patch.object(gyb, 'doGYBCheckForUpdates', side_effect=AssertionError), \
                patch.object(gyb, 'getValidOauth2TxtCredentials', side_effect=AssertionError), \
                patch('socket.socket', side_effect=AssertionError):
            if score <= 0:
                with self.assertRaises(SystemExit) as result:
                    gyb.main(args)
                self.assertEqual(result.exception.code, 1)
            else:
                gyb.main(args)
        self.assertIn(f'Confidence {score}: 1', output.getvalue())
        row = self.db.execute('SELECT confidence, verified_at FROM message_integrity '
                              'WHERE message_num=42').fetchone()
        self.assertEqual(row[0], score)
        self.assertTrue(row[1])
        return output.getvalue()

    def reference(self):
        self.db.execute('INSERT INTO message_integrity VALUES (42, ?, 999, 3, 3, ?)',
                        (self.digest, '2000-01-01 00:00:00'))
        self.db.commit()

    def test_creation_rolls_back_on_incompatible_table(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE message_integrity (message_num INTEGER PRIMARY KEY, note TEXT)')
        db.execute("INSERT INTO message_integrity VALUES (42, 'keep')")
        db.commit()
        with self.assertRaisesRegex(sqlite3.DatabaseError, 'Incompatible'):
            gyb.initializeDB(db, 'test@example.invalid')
        self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                         [('message_integrity',)])
        self.assertEqual(db.execute('SELECT * FROM message_integrity').fetchall(), [(42, 'keep')])

    def test_legacy_migration(self):
        self.db.execute('DROP TABLE message_integrity')
        self.db.execute("INSERT INTO uids VALUES (42, 'abc')")
        self.db.execute("INSERT INTO labels VALUES (42, 'INBOX')")
        self.db.commit()
        metadata = {table: self.db.execute(f'SELECT * FROM {table}').fetchall()
                    for table in ('settings', 'messages', 'uids', 'labels')}
        self.verify(1)
        self.verify(1)
        for table, rows in metadata.items():
            self.assertEqual(self.db.execute(f'SELECT * FROM {table}').fetchall(), rows)
        self.assertEqual(self.db.execute('SELECT gmail_sha256, original_size FROM '
                                         'message_integrity').fetchone(), (None, None))

    def test_interrupted_legacy_scan_rolls_back_migration(self):
        self.db.execute('DROP TABLE message_integrity')
        self.db.execute("INSERT INTO messages VALUES (73, 'other.eml', 456)")
        self.db.commit()
        with patch.object(gyb, 'check_local_message', side_effect=[(1, None), KeyboardInterrupt]), \
                self.assertRaises(KeyboardInterrupt):
            gyb.verify_local(self.folder)
        self.assertFalse(self.db.execute('PRAGMA table_info(message_integrity)').fetchall())

    def test_reject_unsupported_or_incomplete_backup_before_migration(self):
        self.db.execute('DROP TABLE message_integrity')
        self.db.execute("UPDATE settings SET value='7' WHERE name='db_version'")
        self.db.commit()
        args = ['--action', 'verify-local', '--local-folder', str(self.folder)]
        with self.assertRaisesRegex(SystemExit, 'Unsupported'):
            gyb.main(args)
        self.assertFalse(self.db.execute('PRAGMA table_info(message_integrity)').fetchall())
        self.db.execute("UPDATE settings SET value='6' WHERE name='db_version'")
        self.db.execute('DROP TABLE messages')
        self.db.commit()
        with self.assertRaisesRegex(SystemExit, 'Cannot verify'):
            gyb.main(args)
        self.assertFalse(self.db.execute('PRAGMA table_info(message_integrity)').fetchall())

    def test_mixed_scan_reports_every_message(self):
        self.reference()
        self.db.executemany('INSERT INTO messages VALUES (?, ?, 123)',
                            [(1, 'missing.eml'), (3, None), (6, 'estimate.eml'), (9, 'legacy.eml')])
        self.db.execute('INSERT INTO message_integrity (message_num, gmail_size_estimate) '
                        'VALUES (6, 3)')
        self.db.commit()
        for filename in ('estimate.eml', 'legacy.eml'):
            (self.folder / filename).write_bytes(b'abc')
        with patch('sys.stdout', new_callable=io.StringIO) as output, self.assertRaises(SystemExit) as result:
            gyb.main(['--action', 'verify-local', '--local-folder', str(self.folder)])
        self.assertEqual(result.exception.code, 1)
        for score in range(-1, 4):
            self.assertIn(f'Confidence {score}: 1', output.getvalue())
        self.assertEqual(self.db.execute('SELECT message_num, confidence FROM message_integrity '
                                         'ORDER BY message_num').fetchall(),
                         [(1, -1), (3, 0), (6, 2), (9, 1), (42, 3)])

    def test_invalid_references_do_not_prove_file_damage(self):
        self.db.execute("INSERT INTO message_integrity (message_num, gmail_sha256) VALUES (42, 'bad')")
        self.db.commit()
        self.assertIn('SHA-256', self.verify(0))
        self.db.execute("UPDATE message_integrity SET gmail_sha256=NULL, original_size='bad'")
        self.db.commit()
        self.assertIn('size', self.verify(0))
        self.db.execute("UPDATE message_integrity SET original_size=NULL, gmail_size_estimate='bad'")
        self.db.commit()
        self.verify(1)

    def test_exact_size_failure_without_hash(self):
        self.db.execute('INSERT INTO message_integrity (message_num, original_size, gmail_size_estimate) '
                        'VALUES (42, 4, 3)')
        self.db.commit()
        self.assertIn('exact size mismatch', self.verify(-1))

    def test_estimate_tolerance(self):
        self.db.execute('INSERT INTO message_integrity (message_num, gmail_size_estimate) '
                        'VALUES (42, 100)')
        self.db.commit()
        for size, score in [(99, 2), (101, 2), (102, 1)]:
            self.path.write_bytes(b'a' * size)
            self.verify(score)

    def test_failure_reasons_and_reference_preservation(self):
        self.reference()
        self.verify(3)
        for data, reason in [(b'xyz', 'SHA-256 mismatch'), (b'ab', 'exact size mismatch'),
                             (b'', 'empty file'), (None, 'missing file')]:
            if data is None:
                self.path.unlink()
            else:
                self.path.write_bytes(data)
            self.assertIn(reason, self.verify(-1))
            self.assertEqual(self.path.read_bytes() if self.path.exists() else None, data)
            self.assertEqual(self.db.execute('SELECT gmail_sha256, original_size FROM '
                                             'message_integrity').fetchone(), (self.digest, 3))

    def test_read_errors(self):
        self.reference()
        for error in (PermissionError('denied'), OSError('temporary')):
            with patch.object(gyb, 'open', side_effect=error, create=True):
                self.assertIn(str(error), self.verify(0))
            self.verify(3)

    def test_stat_errors_leave_message_unverified(self):
        self.reference()
        real_stat = gyb.os.stat
        for error in (PermissionError('denied'), OSError('temporary')):
            def failing_stat(path, *args, **kwargs):
                if path == self.path:
                    raise error
                return real_stat(path, *args, **kwargs)

            with patch.object(gyb.os, 'stat', side_effect=failing_stat):
                self.assertIn(str(error), self.verify(0))
            self.verify(3)

    def test_incomplete_read_is_not_a_confirmed_hash_mismatch(self):
        self.reference()
        with patch.object(gyb, 'open', return_value=io.BytesIO(b'ab'), create=True):
            self.verify(0)
        self.verify(3)

    def test_streams_large_files(self):
        content = b'a' * (2 * 1024 * 1024 + 1)
        self.path.write_bytes(content)
        self.db.execute('INSERT INTO message_integrity (message_num, gmail_sha256) VALUES (42, ?)',
                        (hashlib.sha256(content).hexdigest(),))
        self.db.commit()
        source = io.BytesIO(content)
        with patch.object(source, 'read', wraps=source.read) as read, \
                patch.object(gyb, 'open', return_value=source, create=True):
            self.verify(3)
        self.assertGreater(read.call_count, 2)
        self.assertTrue(all(0 < call.args[0] <= 1024 * 1024 for call in read.call_args_list))

    def test_missing_database_is_not_created(self):
        (self.folder / 'empty').mkdir()
        with self.assertRaises(SystemExit):
            gyb.main(['--action', 'verify-local', '--local-folder', str(self.folder / 'empty')])
        self.assertFalse((self.folder / 'empty' / 'msg-db.sqlite').exists())
