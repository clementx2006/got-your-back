"""Synthetic backup, comparison and offline repair through the CLI."""
import base64
from email.message import EmailMessage
import hashlib
import io
from itertools import count
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import gyb
from tests.test_quota import error, read


def sha(data):
    return hashlib.sha256(data).hexdigest()


class OnlineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.db = sqlite3.connect(self.folder / 'msg-db.sqlite')
        self.addCleanup(self.db.close)
        gyb.initializeDB(self.db, 'test@example.invalid')
        self.mail = {}
        self.reads = []
        self.stderr = io.StringIO()
        for replacement in (
            patch('sys.stderr', self.stderr),
            patch('socket.socket', side_effect=AssertionError),
            patch.object(gyb, 'gmail_limiter', gyb.GmailLimiter()),
            patch.object(gyb.time, 'monotonic', side_effect=count(0, 60)),
            patch.object(gyb.time, 'sleep'),
            patch.object(gyb, 'BATCH_CLIENT_VERIFIED', False),
            patch.object(gyb, 'allLabelIds', {'INBOX': 'INBOX', 'SENT': 'SENT'}),
            patch.object(gyb, 'getValidOauth2TxtCredentials', side_effect=AssertionError),
            patch.object(gyb, 'buildGAPIObject', side_effect=AssertionError),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)

    def message(self, uid, local=b'old', remote=b'new', reference=None, score=0):
        self.mail[uid] = remote
        path = self.folder / (uid + '.eml')
        if local is not None:
            path.write_bytes(local)
        num = self.db.execute('INSERT INTO messages VALUES (NULL, ?, 123)', (path.name,)).lastrowid
        self.db.execute('INSERT INTO uids VALUES (?, ?)', (num, uid))
        self.db.execute("INSERT INTO labels VALUES (?, 'INBOX')", (num,))
        if reference is not None or score:
            digest, size = (sha(reference), len(reference)) if reference else (None, None)
            self.db.execute('INSERT INTO message_integrity VALUES (?, ?, 37, ?, ?, NULL)',
                            (num, digest, size, score))
        self.db.commit()
        return path

    def request(self, **args):
        uid, fmt = args['id'], args['format']
        self.reads.append((uid, fmt))
        request = read(fmt)
        data = self.mail[uid]
        if isinstance(data, Exception):
            request.execute = Mock(side_effect=data)
        else:
            reply = dict(id=uid, sizeEstimate=len(data) + 10, labelIds=['SENT'])
            if fmt == 'raw':
                reply.update(internalDate='1000', raw=base64.urlsafe_b64encode(data).decode())
            request.execute = lambda: {k: reply[k] for k in args['fields'].split(',')}
        return request

    def backup(self, *args):
        self.reads.clear()
        gmail = Mock()
        messages = gmail.users().messages()
        messages.list.return_value = SimpleNamespace(
            methodId='gmail.users.messages.list',
            execute=lambda: {'messages': [{'id': key} for key in self.mail]})
        messages.get.side_effect = self.request
        with patch.object(gyb, 'doGYBCheckForUpdates'), \
                patch.object(gyb, 'buildGAPIServiceObject', return_value=gmail), \
                patch.object(gyb, 'sqlconn', None, create=True), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            try:
                gyb.main(['--service-account', '--email', 'test@example.invalid',
                          '--local-folder', str(self.folder), *args])
            finally:
                if gyb.sqlconn:
                    gyb.sqlconn.close()
            return output.getvalue()

    def offline(self, action, *args):
        with patch.object(gyb, 'doGYBCheckForUpdates', side_effect=AssertionError), \
                patch.object(gyb, 'buildGAPIServiceObject', side_effect=AssertionError), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.output = output
            gyb.main(['--action', action, '--local-folder', str(self.folder), *args])
            return output.getvalue()

    def evidence(self, uid='a'):
        return self.db.execute('SELECT gmail_sha256, original_size, confidence FROM '
                               'message_integrity JOIN uids USING (message_num) WHERE uid=?',
                               (uid,)).fetchone()

    def staged(self, uid='a'):
        name, = self.db.execute('SELECT pending_filename FROM pending_repairs WHERE uid=?',
                                (uid,)).fetchone()
        return self.folder / name

    def stage(self):
        original = self.message('a')
        self.backup('--verify-online')
        return original, self.staged()

    def refuse(self, uid='a'):
        with self.assertRaises(SystemExit) as failure:
            self.offline('repair-local', '--repair-message', uid)
        self.assertEqual(failure.exception.code, 1)
        self.assertTrue(self.db.execute('SELECT 1 FROM pending_repairs').fetchone())

    def test_default_only_refreshes_existing_nonempty_mail(self):
        path = self.message('a', reference=b'new', score=3)
        self.message('legacy')
        self.backup()
        self.assertEqual(self.reads, [('a', 'minimal'), ('legacy', 'minimal')])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 3))
        self.assertEqual(self.evidence('legacy'), (None, None, 0))
        self.assertEqual(path.read_bytes(), b'old')
        self.backup('--fast-incremental')
        self.assertEqual(self.reads, [])

    def test_failure_priority_order_limit_and_raw_label_substitution(self):
        self.message('first', local=b'new')
        self.message('known', score=-1)
        self.message('second')
        self.message('discovered', reference=b'new', score=3)
        self.message('valid', local=b'new', reference=b'new', score=-1)
        self.backup('--verify-online', '--verify-limit', '3', '--stats')
        self.assertEqual(self.reads, [('known', 'raw'), ('discovered', 'raw'), ('first', 'raw'),
                                      ('second', 'minimal'), ('valid', 'minimal')])
        self.assertEqual(self.evidence('first'), (sha(b'new'), 3, 3))
        self.assertEqual(self.evidence('valid'), (sha(b'new'), 3, 3))
        self.assertEqual(self.evidence('second'), (None, None, 0))
        self.assertEqual(self.db.execute('SELECT label FROM labels').fetchall(), [('SENT',)] * 5)
        for key, value in [('Labels refreshed', 5), ('Online comparisons', 3),
                           ('Messages backed up', 0), ('Accounted quota units', 225)]:
            self.assertRegex(self.stderr.getvalue(), rf'{key}:\s+{value}\b')

    def test_saved_chat_labels_do_not_consume_verification_limit(self):
        for uid, label, score in [('a', 'CHAT', 0), ('b', 'CHATS', -1)]:
            self.message(uid, score=score)
            self.db.execute('INSERT INTO labels SELECT message_num, ? FROM uids WHERE uid=?',
                            (label, uid))
        self.message('first', local=b'new')
        self.message('second', local=b'new')
        args = ('--verify-online', '--verify-limit', '1')
        self.backup(*args, '--fast-incremental')
        self.assertEqual(self.reads, [('first', 'raw')])
        self.backup(*args)
        self.assertEqual(self.reads, [('second', 'raw'), ('a', 'minimal'),
                                      ('b', 'minimal'), ('first', 'minimal')])
        for uid in ('first', 'second'):
            self.assertEqual(self.evidence(uid), (sha(b'new'), 3, 3))

    def test_limit_does_not_hide_local_hash_and_exact_size_failures(self):
        self.message('hash', reference=b'new', score=3)
        self.message('size')
        self.db.execute('INSERT INTO message_integrity (message_num, original_size) '
                        "SELECT message_num, 4 FROM uids WHERE uid='size'")
        self.db.commit()
        self.backup('--verify-online', '--verify-limit', '0', '--fast-incremental')
        self.assertEqual(self.reads, [])
        self.assertEqual(self.evidence('hash'), (sha(b'new'), 3, -1))
        self.assertEqual(self.evidence('size'), (None, 4, -1))
        for uid, reason in [('hash', 'SHA-256 mismatch'), ('size', 'exact size mismatch')]:
            self.assertIn(f'Integrity failure for Gmail ID {uid} ({uid}.eml): {reason}',
                          self.stderr.getvalue())

    def test_zero_limit_still_checks_hashes_and_recovers_files(self):
        self.message('legacy')
        self.message('failure', reference=b'new', score=3)
        self.message('ok', local=b'new', reference=b'new')
        self.message('missing', local=None)
        self.message('empty', local=b'')
        self.mail['fresh'] = b'new'
        self.backup('--verify-online', '--verify-limit', '0', '--fast-incremental')
        self.assertEqual(self.reads, [('missing', 'raw'), ('empty', 'raw'), ('fresh', 'raw')])
        self.assertEqual(self.evidence('failure'), (sha(b'new'), 3, -1))
        self.assertIsNone(self.evidence('legacy'))
        for uid in ('ok', 'missing', 'empty', 'fresh'):
            self.assertEqual(self.evidence(uid), (sha(b'new'), 3, 3))

    def test_legacy_migration_fast_incremental_and_memory_limit(self):
        self.db.execute('DROP TABLE message_integrity')
        data = b'\xfb\xff\0\r\n'
        for uid in ('a', 'b'):
            self.message(uid, local=data, remote=data)
        batches = []

        def send(gmail, requests):
            batches.append(list(requests))
            return {key: (req.execute(), None) for key, req in requests.items()}

        with patch.object(gyb, 'BATCH_CLIENT_VERIFIED', True), \
                patch.object(gyb, 'sendGmailBatch', send):
            self.backup('--verify-online', '--memory-limit', '1', '--fast-incremental')
        self.assertEqual(batches, [['a'], ['b']])
        self.assertEqual(self.reads, [('a', 'raw'), ('b', 'raw')])
        self.assertEqual(self.db.execute('SELECT label FROM labels').fetchall(), [('INBOX',)] * 2)
        self.assertEqual(self.evidence(), (sha(data), len(data), 3))
        self.assertEqual(self.db.execute('SELECT gmail_size_estimate FROM message_integrity')
                         .fetchall(), [(len(data) + 10,)] * 2)
        self.backup('--verify-online', '--fast-incremental')
        self.assertEqual(self.reads, [])

    def test_staged_bytes_and_reference_are_distinct_from_local_snapshot(self):
        original, pending = self.stage()
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(pending.parent, self.folder / 'pending-repairs')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.assertEqual(self.db.execute('SELECT local_sha256, gmail_sha256, gmail_size FROM '
                                         'pending_repairs').fetchone(), (sha(b'old'), sha(b'new'), 3))
        self.message('other', local=b'new')
        self.backup('--verify-online', '--verify-limit', '1')
        self.assertEqual(self.reads, [('other', 'raw'), ('a', 'minimal')])
        self.assertEqual(self.staged(), pending)
        pending.write_bytes(b'bad')
        self.backup('--verify-online', '--fast-incremental')
        self.assertEqual(self.reads, [('a', 'raw')])
        self.assertEqual(self.staged().read_bytes(), b'new')
        self.assertEqual(pending.read_bytes(), b'bad')

    def test_any_valid_staged_copy_prevents_repeated_downloads(self):
        original, ordinary = self.stage()
        saved = ordinary.rename(self.folder / 'saved.pending')
        self.mail['a'] = b'alt'
        args = ('--verify-online', '--fast-incremental')
        self.backup(*args)
        self.assertEqual(self.reads, [('a', 'raw')])
        saved.rename(ordinary)
        conflict_name, = self.db.execute('SELECT pending_filename FROM pending_repairs '
                                         'WHERE gmail_sha256=?', (sha(b'alt'),)).fetchone()
        conflict = self.folder / conflict_name
        query = 'SELECT * FROM pending_repairs ORDER BY gmail_sha256'
        history = self.db.execute(query).fetchall()
        self.assertEqual(len(history), 2)

        # Either record can hold the only available copy, regardless of SQLite row order.
        for unavailable in (ordinary, conflict):
            unavailable.rename(saved)
            for _ in range(2):
                self.backup(*args)
                self.assertEqual(self.reads, [])
            saved.rename(unavailable)
        self.refuse()
        self.assertEqual(self.db.execute(query).fetchall(), history)
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(ordinary.read_bytes(), b'new')
        self.assertEqual(conflict.read_bytes(), b'alt')

    def test_prior_reference_conflict_is_retained_and_refused(self):
        path = self.message('a', reference=b'original', score=3)
        self.assertIn('conflict', self.backup('--verify-online'))
        self.assertEqual(self.evidence(), (sha(b'original'), 8, -1))
        report = self.offline('integrity-report')
        for field in ('Conflicts: 1', 'Pending repairs: 0', sha(b'original'), sha(b'new'),
                      sha(b'old'), 'Gmail ID a', self.staged().name, path.name):
            self.assertIn(field, report)
        self.backup('--verify-online', '--fast-incremental')
        self.assertEqual(self.reads, [])
        self.refuse()
        self.assertEqual(path.read_bytes(), b'old')
        self.assertEqual(self.staged().read_bytes(), b'new')

    def test_same_length_gmail_conflict_preserves_historical_evidence(self):
        path = self.message('a', local=b'bad', remote=b'new', reference=b'old', score=3)
        self.backup('--verify-online')
        self.refuse()
        self.assertIn('Unresolved reference conflict', self.stderr.getvalue())
        self.assertEqual(self.evidence(), (sha(b'old'), 3, -1))
        self.assertEqual(self.db.execute('SELECT gmail_size_estimate FROM message_integrity')
                         .fetchone(), (37,))
        self.assertEqual(self.db.execute('SELECT reference_sha256, reference_size, '
                                         'gmail_sha256, gmail_size FROM pending_repairs').fetchone(),
                         (sha(b'old'), 3, sha(b'new'), 3))
        self.assertEqual(path.read_bytes(), b'bad')
        self.assertEqual(self.staged().read_bytes(), b'new')

    def test_changed_automatic_recovery_keeps_historical_reference(self):
        self.message('a', local=b'', reference=b'original', score=3)
        self.backup()
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 3))
        report = self.offline('integrity-report')
        self.assertIn('Conflicts: 1', report)
        self.assertIn(sha(b'original'), report)
        self.refuse()

    def test_missing_original_recovery_retires_matching_repair(self):
        original, pending = self.stage()
        original.unlink()
        self.backup('--verify-online', '--verify-limit', '0')
        self.assertEqual(self.reads, [('a', 'raw')])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 3))
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertIn('Pending repairs: 0', self.offline('integrity-report'))

    def test_unavailable_message_keeps_reference_and_labels(self):
        path = self.message('a', reference=b'new', score=3, remote=error(404))
        with self.assertRaises(SystemExit):
            self.backup('--verify-online')
        self.assertEqual(path.read_bytes(), b'old')
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.assertEqual(self.db.execute('SELECT label FROM labels').fetchall(), [('INBOX',)])
        self.assertFalse((self.folder / 'pending-repairs').exists())

    def test_local_read_error_does_not_authorise_replacement(self):
        path = self.message('a', reference=b'new', score=3)
        with patch.object(gyb, 'file_sha256', side_effect=PermissionError('temporary')):
            self.backup('--verify-online')
        self.assertEqual(self.reads, [('a', 'minimal')])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 0))
        self.assertEqual(path.read_bytes(), b'old')

    def test_failed_comparison_preserves_download_evidence_without_trusting_file(self):
        path = self.message('a')
        with patch.object(gyb, 'file_sha256', side_effect=PermissionError('temporary')):
            self.backup('--verify-online')
        self.assertEqual(self.reads, [('a', 'raw')])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 0))
        self.assertFalse((self.folder / 'pending-repairs').exists())
        self.assertEqual(path.read_bytes(), b'old')

    def test_transient_error_retries_only_the_failed_comparison(self):
        self.message('a')
        self.message('b')
        batches = []

        def send(gmail, requests):
            batches.append(list(requests))
            return {key: (None, error(503)) if key == 'a' and len(batches) == 1
                    else (req.execute(), None) for key, req in requests.items()}

        with patch.object(gyb, 'BATCH_CLIENT_VERIFIED', True), \
                patch.object(gyb, 'sendGmailBatch', send):
            self.backup('--verify-online', '--verify-limit', '2')
        self.assertEqual(batches, [['a', 'b'], ['a']])
        self.assertEqual(self.reads, [('a', 'raw'), ('b', 'raw')])
        self.assertIn('Pending repairs: 2', self.offline('integrity-report'))

    def test_explicit_selection_required(self):
        original, pending = self.stage()
        with self.assertRaises(SystemExit):
            self.offline('repair-local')
        self.refuse('unknown')
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertFalse((self.folder / 'quarantine').exists())
        for args in (['--verify-limit', '1'], ['--verify-online', '--verify-limit', '-1'],
                     ['--repair-message', 'a'], ['--action', 'integrity-report']):
            with self.assertRaises(SystemExit):
                gyb.SetupOptionParser(args)

    def test_missing_truncated_tampered_and_nonregular_pending(self):
        original, pending = self.stage()
        pending.unlink()
        self.refuse()
        pending.write_bytes(b'n')
        self.refuse()
        pending.write_bytes(b'bad')
        self.refuse()
        pending.unlink()
        pending.mkdir()
        self.refuse()
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))

    def test_changed_original_or_evidence_is_refused(self):
        original, pending = self.stage()
        original.write_bytes(b'abc')
        self.refuse()
        self.backup('--verify-online', '--fast-incremental')
        self.assertEqual(self.reads, [])
        self.refuse()
        original.write_bytes(b'old')
        (self.folder / 'other.eml').write_bytes(b'old')
        for query in ("UPDATE message_integrity SET gmail_sha256='different'",
                      "UPDATE message_integrity SET original_size=7",
                      "UPDATE message_integrity SET gmail_size_estimate=42",
                      "UPDATE messages SET message_filename='other.eml'"):
            self.db.execute('UPDATE message_integrity SET gmail_sha256=?, original_size=3, '
                            'gmail_size_estimate=13',
                            (sha(b'new'),))
            self.db.execute(query)
            self.db.commit()
            self.refuse()
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(original.read_bytes(), b'old')

    def test_unsafe_paths_and_symlinks_are_refused(self):
        original, pending = self.stage()
        real = original.rename(self.folder / 'copy.eml')
        original.symlink_to(real)
        self.refuse()
        original.unlink()
        real.rename(original)
        staged_copy = pending.rename(self.folder / 'outside.pending')
        pending.symlink_to(staged_copy)
        self.refuse()
        pending.unlink()
        staged_copy.rename(pending)
        (self.folder / 'quarantine').symlink_to(self.folder, target_is_directory=True)
        self.refuse()
        (self.folder / 'quarantine').unlink()
        for unsafe in ('../a.eml', str(original), 'quarantine/a.eml'):
            self.db.execute('UPDATE messages SET message_filename=?', (unsafe,))
            self.db.execute('UPDATE pending_repairs SET message_filename=?', (unsafe,))
            self.db.commit()
            self.refuse()
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(pending.read_bytes(), b'new')

    def test_explicit_multi_repair_preserves_earlier_quarantine_and_metadata(self):
        paths = [self.message(uid) for uid in ('a', 'b', 'c')]
        self.backup('--verify-online')
        snapshot = {name: self.db.execute(f'SELECT * FROM {name}').fetchall()
                    for name in ('messages', 'uids', 'labels')}
        pending = self.staged()
        quarantine = self.folder / 'quarantine'
        quarantine.mkdir()
        earlier = quarantine / '1-previous'
        earlier.write_bytes(b'earlier')
        self.offline('repair-local', '--repair-message', 'a', '--repair-message', 'c')
        self.assertEqual([path.read_bytes() for path in paths], [b'new', b'old', b'new'])
        self.assertFalse(pending.exists())
        self.assertEqual(self.staged('b').read_bytes(), b'new')
        self.assertEqual(earlier.read_bytes(), b'earlier')
        self.assertCountEqual([path.read_bytes() for path in quarantine.iterdir()],
                              [b'earlier', b'old', b'old'])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 3))
        self.assertEqual(self.evidence('b'), (sha(b'new'), 3, -1))
        self.assertIn('Pending repairs: 1', self.offline('integrity-report'))
        for name, rows in snapshot.items():
            self.assertEqual(self.db.execute(f'SELECT * FROM {name}').fetchall(), rows)

    def test_failed_replace_and_retry_preserve_both_quarantines(self):
        original, pending = self.stage()
        with patch.object(gyb.os, 'replace', side_effect=OSError('disk full')):
            self.refuse()
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertFalse(list(self.folder.glob('.gyb-*')))
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.offline('repair-local', '--repair-message', 'a')
        self.assertEqual([p.read_bytes() for p in (self.folder / 'quarantine').iterdir()],
                         [b'old', b'old'])

    def test_change_during_quarantine_aborts_install(self):
        original, pending = self.stage()

        def edit(directory):
            if directory == self.folder / 'quarantine':
                original.write_bytes(b'edited during repair')

        with patch.object(gyb, 'sync_directory', edit):
            self.refuse()
        self.assertEqual(original.read_bytes(), b'edited during repair')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))

    def test_interruption_after_replace_preserves_quarantine_and_pending(self):
        original, pending = self.stage()
        replace = os.replace

        def interrupt(source, destination):
            replace(source, destination)
            raise KeyboardInterrupt

        with patch.object(gyb.os, 'replace', interrupt), self.assertRaises(KeyboardInterrupt):
            self.offline('repair-local', '--repair-message', 'a')
        self.assertEqual(original.read_bytes(), b'new')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(self.staged(), pending)
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.assertEqual(next((self.folder / 'quarantine').iterdir()).read_bytes(), b'old')
        self.backup('--verify-online', '--fast-incremental')
        self.assertEqual(self.reads, [])
        self.assertEqual(self.evidence(), (sha(b'new'), 3, 3))
        self.assertIn('Pending repairs: 0', self.offline('integrity-report'))
        self.assertEqual(pending.read_bytes(), b'new')

    def test_failed_installed_readback_never_promotes_score(self):
        original, pending = self.stage()
        real_hash = gyb.file_sha256

        def fail_readback(path, size):
            if path == original and original.read_bytes() == b'new':
                return 'bad'
            return real_hash(path, size)

        with patch.object(gyb, 'file_sha256', fail_readback):
            self.refuse()
        self.assertEqual(self.evidence(), (sha(b'new'), 3, -1))
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(next((self.folder / 'quarantine').iterdir()).read_bytes(), b'old')

    def snapshot(self):
        return {p.relative_to(self.folder): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in self.folder.rglob('*')}

    def test_bulk_requires_explicit_exclusive_selection(self):
        for args in [('repair-local', '--repair-a'), ('repair-local', '--dry-run'),
                     ('repair-local', '--repair-message', 'a', '--repair-all'),
                     ('repair-review', '--repair-all'), ('repair-review', '--dry-run'),
                     ('integrity-report', '--repair-all'), ('backup', '--dry-run')]:
            with self.subTest(args=args), self.assertRaises(SystemExit) as failure:
                self.offline(*args)
            self.assertEqual(failure.exception.code, 2)
        with self.assertRaises(SystemExit):
            gyb.SetupOptionParser(['--action', 'repair-review'])

    def test_bulk_preserves_each_original_and_ignores_unstaged_failures(self):
        paths = [self.message(uid, local=uid.encode(), remote=uid.upper().encode())
                 for uid in ('first', 'second', 'third')]
        self.backup('--verify-online')
        unstaged = self.message('unstaged', score=-1)
        pending = [self.staged(uid) for uid in self.mail if uid != 'unstaged']
        report = self.offline('repair-local', '--repair-all')
        self.assertIn('Candidates: 3  Eligible: 3  Completed: 3  Refused or failed: 0', report)
        self.assertEqual([p.read_bytes() for p in paths], [b'FIRST', b'SECOND', b'THIRD'])
        self.assertFalse(any(p.exists() for p in pending))
        directory = self.folder / 'quarantine'
        self.assertIn(str(directory), report)
        self.assertCountEqual([p.read_bytes() for p in directory.iterdir()],
                              [b'first', b'second', b'third'])
        self.assertEqual(unstaged.read_bytes(), b'old')
        self.assertEqual(self.evidence('unstaged')[2], -1)
        self.assertIn('Candidates: 0', self.offline('repair-local', '--repair-all'))

    def test_bulk_conflicts_are_skipped_once_per_id(self):
        original, pending = self.stage()
        pending.unlink()
        self.mail['a'] = b'changed'
        good = self.message('good')
        self.message('conflict', reference=b'prior')
        self.backup('--verify-online')
        pending.write_bytes(b'new')
        history = self.db.execute("SELECT * FROM pending_repairs WHERE uid!='good'").fetchall()
        self.assertEqual(len(history), 3)
        overview = self.offline('repair-review')
        self.assertIn('Pending repairs: 1\nConflicts: 2', overview)
        detail = self.offline('repair-review', '--repair-message', 'a')
        self.assertEqual(detail.count('Refused: Unresolved reference conflict'), 2)
        for args in [('--dry-run',), ()]:
            report = self.offline('repair-local', '--repair-all', *args)
            self.assertIn('Candidates: 3  Eligible: 1', report)
            self.assertIn('Refused or failed: 0  Skipped conflicts: 2', report)
        self.assertEqual(original.read_bytes(), b'old')
        self.assertEqual(good.read_bytes(), b'new')
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual(self.db.execute('SELECT * FROM pending_repairs').fetchall(), history)
        self.assertEqual(self.evidence('conflict')[0], sha(b'prior'))
        with self.assertRaises(SystemExit) as failure:
            self.offline('repair-local', '--dry-run', '--repair-message', 'a')
        self.assertEqual(failure.exception.code, 1)
        self.assertIn('Would refuse a: Unresolved reference conflict', self.stderr.getvalue())

    def test_bulk_dry_run_and_execution_refuse_stale_proposals(self):
        paths = [self.message(uid) for uid in ('tampered', 'missing', 'changed', 'stale', 'ok')]
        self.backup('--verify-online')
        self.staged('tampered').write_bytes(b'bad')
        self.staged('missing').unlink()
        paths[2].write_bytes(b'edit')
        self.db.execute('UPDATE message_integrity SET gmail_size_estimate=1000 WHERE message_num=4')
        self.db.commit()
        snapshot = self.snapshot()
        for args in [('--dry-run',), ()]:
            with self.assertRaises(SystemExit) as failure:
                self.offline('repair-local', '--repair-all', *args)
            self.assertEqual(failure.exception.code, 1)
            report = self.output.getvalue()
            self.assertIn('Candidates: 5  Eligible: 1', report)
            self.assertIn('Refused or failed: 4  Skipped conflicts: 0', report)
            for reason in ('tampered: Pending file differs', 'missing: Pending file unavailable',
                           'changed: Original changed', 'stale: Message or Gmail evidence changed'):
                self.assertIn(reason, self.stderr.getvalue())
            if args:
                self.assertEqual(self.snapshot(), snapshot)
                self.assertIn('Would repair ok', report)
                self.assertIn('Completed: 0', report)
            self.stderr.truncate(0)
            self.stderr.seek(0)
        self.assertIn('Completed: 1', report)
        self.assertEqual([p.read_bytes() for p in paths], [b'old', b'old', b'edit', b'old', b'new'])
        self.assertEqual(self.staged('tampered').read_bytes(), b'bad')
        self.assertEqual(self.db.execute('SELECT count(*) FROM pending_repairs').fetchone(), (4,))

    def test_bulk_failed_replace_does_not_stop_later_repairs(self):
        paths = [self.message(uid, local=uid.encode()) for uid in ('a', 'b', 'c')]
        self.backup('--verify-online')
        replace = os.replace

        def fail_second(source, destination):
            if destination == paths[1]:
                raise OSError('disk full')
            replace(source, destination)

        with patch.object(gyb.os, 'replace', fail_second), self.assertRaises(SystemExit) as failure:
            self.offline('repair-local', '--repair-all')
        self.assertEqual(failure.exception.code, 1)
        self.assertIn('Eligible: 3  Completed: 2  Refused or failed: 1', self.output.getvalue())
        self.assertIn('Cannot repair b: disk full', self.stderr.getvalue())
        self.assertCountEqual([p.read_bytes() for p in (self.folder / 'quarantine').iterdir()],
                              [b'a', b'b', b'c'])
        self.assertEqual([p.read_bytes() for p in paths], [b'new', b'b', b'new'])
        self.assertEqual([self.evidence(uid)[2] for uid in 'abc'], [3, -1, 3])
        self.assertEqual(self.staged('b').read_bytes(), b'new')
        self.assertFalse(list(self.folder.glob('.gyb-*')))

    def test_bulk_rechecks_the_proposal_before_each_install(self):
        first = self.message('a')
        second = self.message('b')
        self.backup('--verify-online')
        # Simulate another proposal replacing the second one after selection.
        original_candidates = gyb.repair_candidates

        def restage(conn):
            batch = original_candidates(conn)
            staged = self.staged('b')
            copy = staged.with_name('2-new.pending')
            copy.write_bytes(staged.read_bytes())
            self.db.execute("UPDATE pending_repairs SET pending_filename=? WHERE uid='b'",
                            (str(copy.relative_to(self.folder)),))
            self.db.commit()
            return batch

        with patch.object(gyb, 'repair_candidates', restage), self.assertRaises(SystemExit):
            self.offline('repair-local', '--repair-all')
        self.assertIn('Pending repair changed during this batch', self.stderr.getvalue())
        self.assertEqual(first.read_bytes(), b'new')
        self.assertEqual(second.read_bytes(), b'old')
        self.assertEqual(self.staged('b').read_bytes(), b'new')

    def test_preview_requires_exact_size_even_with_valid_hash(self):
        self.stage()
        self.db.execute('UPDATE pending_repairs SET gmail_size=4, reference_size=4')
        self.db.execute('UPDATE message_integrity SET original_size=4')
        self.db.commit()
        with self.assertRaises(SystemExit):
            self.offline('repair-local', '--repair-all', '--dry-run')
        self.assertIn('Pending file differs from Gmail evidence', self.stderr.getvalue())
        self.refuse()

    def test_selected_preview_is_read_only_and_cannot_authorize_later_changes(self):
        self.message('a')
        self.message('b')
        self.backup('--verify-online')
        before = self.snapshot()
        report = self.offline('repair-local', '--repair-message', 'a', '--dry-run',
                              '--repair-message', 'a')
        self.assertEqual(report.count('Would repair'), 1)
        self.assertIn('Would repair a', report)
        self.assertIn('Candidates: 1  Eligible: 1  Completed: 0', report)
        self.assertEqual(self.snapshot(), before)
        self.staged().write_bytes(b'bad')
        self.refuse()
        self.assertFalse((self.folder / 'quarantine').exists())

    def test_review_and_preview_refuse_unsafe_quarantine_and_staged_symlink(self):
        original, pending = self.stage()
        (self.folder / 'quarantine').symlink_to(self.folder, target_is_directory=True)
        for reason in ('Unsafe quarantine', 'Unsafe symlink'):
            before = self.snapshot()
            report = self.offline('repair-review', '--repair-message', 'a')
            self.assertIn('Refused:', report)
            self.assertIn(reason, report)
            with self.assertRaises(SystemExit):
                self.offline('repair-local', '--repair-all', '--dry-run')
            self.assertIn(reason, self.stderr.getvalue())
            self.assertEqual(self.snapshot(), before)
            pending.unlink()
            pending.symlink_to(original)

    def test_review_shows_current_files_and_stale_evidence_without_writes(self):
        original, pending = self.stage()
        original.write_bytes(b'edited')
        pending.write_bytes(b'bad')
        self.db.execute('UPDATE message_integrity SET original_size=7')
        self.db.commit()
        before = self.snapshot()
        report = self.offline('repair-review', '--repair-message', 'a')
        for field in ('Gmail ID a', original.name, pending.name, sha(b'edited'), sha(b'bad'),
                      '6 bytes', '3 bytes', 'Recorded Gmail evidence: changed',
                      'Original changed since staging: yes', 'Refused:', 'Pending file differs'):
            self.assertIn(field, report)
        self.assertEqual(self.snapshot(), before)

    def test_offline_review_decodes_headers_body_and_attachments(self):
        def mail(version, other, data):
            msg = EmailMessage()
            msg['Subject'] = 'Café ' + version
            msg['From'] = 'from@example.invalid'
            msg['To'] = 'to@example.invalid'
            msg['Date'] = 'Fri, 1 Jan 2021 12:00:00 +0000'
            msg['Message-ID'] = f'<{version}@example.invalid>'
            msg.set_content('Long ' * 200 + 'café ' + version, cte='base64')
            msg.add_alternative('<html>PRIVATE</html>', subtype='html')
            for name in ['report.bin', other]:
                msg.add_attachment(data, maintype='application', subtype='octet-stream', filename=name)
            return msg.as_bytes()

        local = mail('old', 'gone.bin', b'x' * 1024)
        remote = mail('new', 'added.bin', b'y' * 1024)
        self.message('a', local=local, remote=remote)
        self.backup('--verify-online')
        before = self.snapshot()
        report = self.offline('repair-review', '--repair-message', 'a')
        for field in ('Eligible:', 'Original changed since staging: no', sha(local), sha(remote),
                      'Subject changed: Café old -> Café new', 'From: from@', 'To: to@', 'Date:',
                      'Message-ID changed:', 'Plain text differs', 'café old', 'café new',
                      'Changed Attachment', 'report.bin', '1024 bytes', sha(b'x' * 1024),
                      sha(b'y' * 1024), 'Removed Attachment', 'gone.bin', 'Added Attachment',
                      'added.bin', 'HTML omitted'):
            self.assertIn(field, report)
        self.assertNotIn('PRIVATE', report)
        self.assertNotIn('eHh4eHh4', report)
        self.assertNotIn('incomplete', report)
        self.assertLess(len(report), 4000)
        self.assertEqual(self.snapshot(), before)

    @patch('gyb_review.MAX_BYTES', 4 * 1024 * 1024)  # Keep the oversized fixture small.
    def test_review_incomplete_malformed_large_and_undecodable(self):
        for uid, data in [('broken', b'Content-Type: multipart/mixed; boundary=no\n\n--wrong'),
                          ('bad', b'Content-Transfer-Encoding: base64\n\n?%'),
                          ('encoding', b'Content-Type: text/plain; charset=no-such-codec\n\nabc'),
                          ('header', b'Subject: ' + b'x' * 20000 + b'\n\nbody'),
                          ('large', b'\n' + b'x' * (4 * 1024 * 1024))]:
            self.message(uid, local=data, remote=b'Subject: Safe\n\ntext')
        self.backup('--verify-online')
        for uid in self.mail:
            with self.subTest(uid=uid):
                report = self.offline('repair-review', '--repair-message', uid)
                self.assertIn('MIME comparison incomplete', report)
                self.assertNotIn('identical', report.lower())
                self.assertLess(len(report), 2000)
                self.assertIn('Eligible:', report)

    def test_review_limits_parts_and_sanitizes_mail_text(self):
        msg = EmailMessage()
        msg.set_content('example\x1b[31mred')
        for i in range(25):
            msg.add_attachment(b'item', maintype='application', subtype='octet-stream',
                               filename=f'{i}.bin')
        self.message('a', local=b'Subject: Local\n\nold', remote=msg.as_bytes())
        self.backup('--verify-online')
        report = self.offline('repair-review', '--repair-message', 'a')
        self.assertIn('MIME comparison incomplete', report)
        self.assertIn('parts omitted', report)
        self.assertIn('example', report)
        self.assertNotIn('\x1b', report)
        self.assertLess(report.count('Added Attachment'), 20)

    def test_review_automatic_recovery_conflict_without_staged_file(self):
        self.message('a', local=b'', reference=b'prior')
        self.backup()
        before = self.snapshot()
        report = self.offline('repair-review', '--repair-message', 'a')
        self.assertIn('Unresolved reference conflict', report)
        self.assertIn('No staged file', report)
        self.assertIn('Original changed since staging: unknown', report)
        self.assertIn(sha(b'prior'), report)
        self.assertIn('Skipped conflicts: 1', self.offline('repair-local', '--repair-all'))
        self.assertEqual(self.snapshot(), before)

    def test_read_only_actions_neither_create_wal_files_nor_ignore_uncheckpointed_rows(self):
        self.stage()
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('UPDATE message_integrity SET original_size=7')
        self.db.commit()
        actions = [('repair-review', '--repair-message', 'a'), ('repair-local', '--repair-all', '--dry-run')]
        before = self.snapshot()
        for args in actions:
            with self.assertRaisesRegex(SystemExit, 'nonempty SQLite WAL'):
                self.offline(*args)
        self.assertEqual(self.snapshot(), before)
        self.db.close()
        before = self.snapshot()
        self.assertIn('Refused:', self.offline(*actions[0]))
        with self.assertRaises(SystemExit):
            self.offline(*actions[1])
        self.assertEqual(self.snapshot(), before)

    def test_review_empty_legacy_and_missing_database(self):
        self.db.execute('DROP TABLE message_integrity')
        self.db.commit()
        before = self.snapshot()
        self.assertIn('Pending repairs: 0\nConflicts: 0', self.offline('repair-review'))
        for args in [('--dry-run',), ()]:
            self.assertIn('Candidates: 0', self.offline('repair-local', '--repair-all', *args))
        with self.assertRaises(SystemExit):
            self.offline('repair-review', '--repair-message', 'unknown')
        self.assertEqual(self.snapshot(), before)
        self.folder = self.folder / 'missing'
        for args in [('repair-review',), ('repair-local', '--repair-all', '--dry-run')]:
            with self.assertRaises(SystemExit):
                self.offline(*args)
        self.assertFalse(self.folder.exists())

    def stage_batch(self):
        paths = [self.message(uid, local=uid.encode()) for uid in 'abc']
        self.backup('--verify-online')
        return paths

    def check_unrecorded_replacement(self, paths):
        with self.assertRaises(SystemExit) as failure:
            self.offline('repair-local', '--repair-all')
        self.assertEqual(failure.exception.code, 1)
        self.assertEqual([path.read_bytes() for path in paths], [b'new'] * 3)
        self.assertEqual([self.evidence(uid)[2] for uid in 'abc'], [3, -1, 3])
        self.assertEqual(self.staged('b').read_bytes(), b'new')
        saved, = (self.folder / 'quarantine').glob('2-*')
        self.assertEqual(saved.read_bytes(), b'b')
        self.assertIn('Eligible: 3  Completed: 2  Refused or failed: 1', self.output.getvalue())
        error = self.stderr.getvalue()
        self.assertIn('b: file was replaced but the repair was not recorded', error)
        self.assertIn(str(saved), error)
        self.assertIn('backup --verify-online', error)

    def test_bulk_commit_error_reports_replacement_and_continues(self):
        paths = self.stage_batch()
        conn = sqlite3.connect(self.folder / 'msg-db.sqlite', cached_statements=0)
        commits = count(1)

        def authorize(action, operation, *args):
            if action == sqlite3.SQLITE_TRANSACTION and operation == 'COMMIT' and next(commits) == 2:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        with patch.object(gyb.sqlite3, 'connect', return_value=conn):
            self.check_unrecorded_replacement(paths)
        self.refuse('b')
        self.assertIn('Original changed since staging', self.stderr.getvalue())
        self.assertEqual(self.evidence('b')[2], -1)

    def test_bulk_sync_error_reports_replacement_and_continues(self):
        paths = self.stage_batch()
        sync = gyb.sync_directory
        failed = False

        def fail_after_replace(directory):
            nonlocal failed
            if directory == self.folder and paths[1].read_bytes() == b'new' and not failed:
                failed = True
                raise OSError('directory sync failed')
            sync(directory)

        with patch.object(gyb, 'sync_directory', fail_after_replace):
            self.check_unrecorded_replacement(paths)

    def test_pre_replace_failure_reports_exact_quarantine_path(self):
        original, _ = self.stage()
        with patch.object(gyb.os, 'replace', side_effect=OSError('permission denied')):
            self.refuse()
        saved, = (self.folder / 'quarantine').iterdir()
        self.assertEqual(saved.read_bytes(), original.read_bytes())
        self.assertIn(str(saved), self.stderr.getvalue())
        self.assertNotIn('file was replaced', self.stderr.getvalue())

    def test_real_repairs_lock_before_revalidation(self):
        self.stage_batch()
        conn = sqlite3.connect(self.folder / 'msg-db.sqlite')
        trace = []
        conn.set_trace_callback(trace.append)
        with patch.object(gyb.sqlite3, 'connect', return_value=conn):
            self.offline('repair-local', '--repair-all')
        self.assertEqual(trace.count('BEGIN IMMEDIATE'), 3)
        for i, query in enumerate(trace):
            if 'FROM pending_repairs WHERE uid=' in query:
                self.assertEqual([q for q in trace[:i] if q.startswith(('BEGIN', 'COMMIT'))][-1],
                                 'BEGIN IMMEDIATE')

    def test_failed_staged_cleanup_warns_and_continues(self):
        paths = self.stage_batch()
        pending = self.staged('b')
        unlink = Path.unlink

        def fail_one(path, *args, **kwargs):
            if path == pending:
                raise PermissionError('busy')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', fail_one):
            report = self.offline('repair-local', '--repair-all')
        self.assertIn('Completed: 3', report)
        self.assertIn(f'Could not remove staged copy {pending}', self.stderr.getvalue())
        self.assertEqual(pending.read_bytes(), b'new')
        self.assertEqual([path.read_bytes() for path in paths], [b'new'] * 3)
        self.assertEqual(self.db.execute('SELECT count(*) FROM pending_repairs').fetchone(), (0,))

    def test_both_temporary_copies_are_verified_before_replacement(self):
        original, staged = self.stage()
        copy = gyb.shutil.copyfileobj
        for corrupt in (staged, original):
            def damage(source, target, **kwargs):
                if Path(source.name) == corrupt:
                    target.write(b'bad')  # same length, wrong hash
                else:
                    copy(source, target, **kwargs)

            with self.subTest(source=corrupt), patch.object(gyb.shutil, 'copyfileobj', damage), \
                    patch.object(gyb.os, 'replace') as replace:
                self.refuse()
                replace.assert_not_called()
                self.assertIn('File verification failed', self.stderr.getvalue())
                self.assertFalse(list((self.folder / 'quarantine').iterdir()))
                self.assertFalse(list(self.folder.glob('.gyb-*')))

    def test_download_size_must_match_reference_even_if_file_matches_download(self):
        self.stage()
        self.db.execute('UPDATE pending_repairs SET reference_size=4')
        self.db.execute('UPDATE message_integrity SET original_size=4')
        self.db.commit()
        self.refuse()
        self.assertIn('Gmail size differs from the recorded reference', self.stderr.getvalue())

    def test_edit_during_inspection_refuses_repair(self):
        original, _ = self.stage()
        digest = gyb.file_sha256

        def edit(path, size):
            result = digest(path, size)
            if path == original:
                original.write_bytes(b'changed')
            return result

        with patch.object(gyb, 'file_sha256', edit):
            self.refuse()
        self.assertIn('File changed during inspection', self.stderr.getvalue())
        self.assertFalse((self.folder / 'quarantine').exists())

    def test_database_symlink_refused_by_all_repair_actions(self):
        self.stage()
        db = self.folder / 'msg-db.sqlite'
        self.db.close()
        target = db.rename(self.folder / 'actual.sqlite')
        db.symlink_to(target)
        for args in [('repair-review',), ('repair-local', '--repair-all'),
                     ('repair-local', '--repair-all', '--dry-run')]:
            with self.subTest(args=args), self.assertRaisesRegex(SystemExit, 'unsafe backup database'):
                self.offline(*args)

    def test_read_only_directories_refused_without_writes(self):
        paths = self.stage_batch()
        quarantine = self.folder / 'quarantine'
        for directory in (self.folder, quarantine):
            if directory == quarantine:
                quarantine.mkdir()
            with self.subTest(directory=directory):
                directory.chmod(0o555)
                try:
                    before = self.snapshot()
                    with self.assertRaises(SystemExit) as failure:
                        self.offline('repair-local', '--repair-all', '--dry-run')
                    self.assertEqual(failure.exception.code, 1)
                    self.assertIn('Eligible: 0', self.output.getvalue())
                    self.assertIn('not writable', self.stderr.getvalue())
                    self.assertIn('not writable', self.offline('repair-review', '--repair-message', 'a'))
                    self.assertEqual(self.snapshot(), before)
                finally:
                    directory.chmod(0o755)
        self.assertEqual(paths[0].read_bytes(), b'a')

    def test_read_only_message_directory_with_writable_quarantine(self):
        self.message('a')
        self.backup('--verify-online')
        (self.folder / 'quarantine').mkdir()
        access = os.access
        with patch.object(gyb.os, 'access', side_effect=lambda path, mode:
                          path != self.folder and access(path, mode)):
            self.refuse()
        self.assertIn('Message directory is not writable', self.stderr.getvalue())

    def test_partial_summary_on_bulk_interrupt(self):
        paths = self.stage_batch()
        replace = os.replace

        def stop(source, destination):
            if destination == paths[1]:
                raise KeyboardInterrupt
            replace(source, destination)

        with patch.object(gyb.os, 'replace', stop), self.assertRaises(KeyboardInterrupt):
            self.offline('repair-local', '--repair-all')
        self.assertIn('Interrupted', self.output.getvalue())
        self.assertIn('Completed: 1', self.output.getvalue())
        self.assertIn(str(self.folder / 'quarantine'), self.output.getvalue())
        saved, = (self.folder / 'quarantine').glob('2-*')
        self.assertIn(str(saved), self.stderr.getvalue())

    def test_database_lock_stops_repeated_write_attempts(self):
        self.stage_batch()
        self.db.execute('BEGIN IMMEDIATE')
        conn = sqlite3.connect(self.folder / 'msg-db.sqlite', timeout=0)
        trace = []
        conn.set_trace_callback(trace.append)
        with patch.object(gyb.sqlite3, 'connect', return_value=conn), self.assertRaises(SystemExit):
            self.offline('repair-local', '--repair-all')
        self.assertEqual(trace.count('BEGIN IMMEDIATE'), 1)
        self.assertIn('2 unprocessed', self.output.getvalue())

    def test_journal_recovery_guidance_is_read_only(self):
        self.stage()
        self.db.close()
        # A nonzero journal header triggers SQLite's read-only rollback error.
        journal = self.folder / 'msg-db.sqlite-journal'
        journal.write_bytes(bytes.fromhex('d9d505f920a163d7') + bytes(1024))
        for suffix in ('journal', 'wal'):
            if suffix == 'wal':
                journal.unlink()
                with sqlite3.connect(self.folder / 'msg-db.sqlite') as conn:
                    conn.execute('PRAGMA journal_mode=WAL')
                conn.close()
                (self.folder / 'msg-db.sqlite-wal').write_bytes(b'stale')
            before = self.snapshot()
            for args in [('repair-review',), ('repair-local', '--repair-all', '--dry-run')]:
                with self.subTest(suffix=suffix, args=args), self.assertRaisesRegex(
                        SystemExit, 'Do not delete.*verify-local'):
                    self.offline(*args)
            self.assertEqual(self.snapshot(), before)

    def test_missing_staged_file_still_reviews_original_headers(self):
        self.message('a', local=b'Subject: readable\nFrom: a@example.invalid\n\nbody')
        self.backup('--verify-online')
        self.staged().unlink()
        report = self.offline('repair-review', '--repair-message', 'a')
        self.assertIn('readable', report)
        self.assertIn('a@example.invalid', report)
        self.assertIn('MIME comparison incomplete: staged', report)

    def test_report_reads_only_database_including_unverified_messages(self):
        self.message('missing', local=None)
        for score in (-1, 1, 2, 3):
            self.message(str(score), score=score)
        with patch.object(gyb, 'check_local_message', side_effect=AssertionError), \
                patch.object(gyb, 'backup_file', side_effect=AssertionError), \
                patch.object(gyb, 'file_sha256', side_effect=AssertionError):
            report = self.offline('integrity-report')
        self.assertIn('Last recorded verification', report)
        self.assertIn('Total messages: 5', report)
        for score in range(-1, 4):
            self.assertIn(f'Confidence {score}: 1 (20.00%)', report)
        self.db.execute('DROP TABLE message_integrity')
        self.assertIn('Confidence 0: 5 (100.00%)', self.offline('integrity-report'))
        self.assertFalse(self.db.execute('PRAGMA table_info(message_integrity)').fetchall())

    def test_empty_report_and_missing_database(self):
        self.assertIn('Confidence 0: 0 (0.00%)', self.offline('integrity-report'))
        self.folder = self.folder / 'empty'
        self.folder.mkdir()
        for args in [('integrity-report',), ('repair-local', '--repair-message', 'a')]:
            with self.assertRaises(SystemExit):
                self.offline(*args)
        self.assertFalse((self.folder / 'msg-db.sqlite').exists())
