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

    def test_legacy_migration(self):
        self.db.execute('DROP TABLE message_integrity')
        self.verify(1)
        self.verify(1)
        self.assertEqual(self.db.execute('SELECT * FROM messages').fetchall(),
                         [(42, 'test.eml', 123)])
        self.assertEqual(self.db.execute('SELECT gmail_sha256, original_size FROM '
                                         'message_integrity').fetchone(), (None, None))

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

    def test_missing_database_is_not_created(self):
        (self.folder / 'empty').mkdir()
        with self.assertRaises(SystemExit):
            gyb.main(['--action', 'verify-local', '--local-folder', str(self.folder / 'empty')])
        self.assertFalse((self.folder / 'empty' / 'msg-db.sqlite').exists())
