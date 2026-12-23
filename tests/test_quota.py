import base64
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError
from httplib2 import Response

import gyb


def error(status, reason='unknown'):
    body = {'error': {'errors': [{'reason': reason}]}}
    return HttpError(Response({'status': str(status)}), json.dumps(body).encode())


def read(fmt='raw'):
    return SimpleNamespace(resumable=None, methodId='gmail.users.messages.get',
                           uri='https://example.invalid/?fields=id&format=' + fmt)


def multipart(*parts):
    body = ''
    for key, status, payload in parts:
        body += (f'--fake\r\nContent-Type: application/http\r\n'
                 f'Content-ID: <response-test + {key}>\r\n\r\n'
                 f'HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\n\r\n'
                 f'{json.dumps(payload)}\r\n')
    return (Response({'status': '200', 'content-type': 'multipart/mixed; boundary=fake'}),
            (body + '--fake--\r\n').encode())

def offline_gmail(*responses):
    from googleapiclient.discovery import build
    http = SimpleNamespace(request=Mock(spec=[], side_effect=responses))
    gmail = build('gmail', 'v1', http=http, static_discovery=True, cache_discovery=False)
    return gmail, http


requires_multipart = unittest.skipUnless(gyb.BATCH_CLIENT_VERIFIED, 'Client uses individual requests')


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.limiter = gyb.GmailLimiter()
        for replacement in (
            patch.object(gyb, 'gmail_limiter', self.limiter),
            patch.object(gyb, 'BATCH_CLIENT_VERIFIED', True),
            patch.object(gyb.time, 'monotonic', lambda: self.now),
            patch.object(gyb.time, 'sleep', self.sleep),
            patch.object(gyb.random, 'randint', return_value=500),
            patch('sys.stderr', new_callable=io.StringIO),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.sent = []
        self.gmail = Mock()
        self.gmail.new_batch_http_request.side_effect = self.batch

    def sleep(self, seconds):
        self.now += seconds

    def batch(self):
        callbacks = {}
        parts = {}
        batch = SimpleNamespace(_responses={})

        def add(request, request_id, callback):
            callbacks[request_id] = callback
            parts[request_id] = request

        def execute():
            batch._execute(None, list(parts), parts)

        def dispatch(http, order, requests):
            self.sent.append(list(order))
            result = self.results.pop(0)
            if isinstance(result, Exception):
                raise result
            if callable(result):
                result = result(order)
            for key, value in result.items():
                if isinstance(value, Exception):
                    callbacks[key](key, None, value)
                else:
                    callbacks[key](key, value, None)

        batch.add = add
        batch._execute = dispatch
        batch.execute = execute
        return batch

    def test_formats(self):
        for fmt in ('raw', 'full', 'html', '', 'unknown'):
            self.assertEqual(gyb.gmailCost(read(fmt)), 60)
        for fmt in ('metadata', 'minimal'):
            self.assertEqual(gyb.gmailCost(read(fmt)), 20)
        self.assertEqual(gyb.gmailCost(read('%6dinimal')), 20)

    def test_rolling_limit(self):
        events = []
        for units in [60, 600, 20, 5, 1250, 600] * 20:
            self.limiter.acquire(units)
            events.append((self.now, units))
            self.assertLessEqual(sum(c for t, c in events if t > self.now - 60), 2400)
        with self.assertRaises(ValueError):
            self.limiter.acquire(2500)

    def test_configurable_quota(self):
        self.assertEqual(gyb.GmailLimiter().budget, 2400)
        for budget in (60, 1200, 2400, 3600, 6000):
            self.assertEqual(gyb.GmailLimiter(budget).budget, budget)
        for budget in (0, -1, 59, 6001):
            with self.assertRaises(ValueError):
                gyb.GmailLimiter(budget)

    def test_quota_cli(self):
        self.assertEqual(
            gyb.SetupOptionParser([]).quota_per_minute, 2400)
        for budget in (60, 1200, 3600, 6000):
            options = gyb.SetupOptionParser(
                ['--quota-per-minute', str(budget)])
            self.assertEqual(options.quota_per_minute, budget)
        for budget in ('0', '-1', '59', '6001', 'abc', '1.5'):
            with self.assertRaises(SystemExit):
                gyb.SetupOptionParser(
                    ['--quota-per-minute', budget])

    def test_quota_batch_splitting(self):
        requests = {
            'a': read(),
            'b': read('minimal'),
            'c': read('metadata'),
            'd': read(),
        }
        batches = list(gyb.quotaBatches(requests, 10, 100))
        self.assertEqual(
            [list(batch) for batch in batches],
            [['a', 'b', 'c'], ['d']])
        for batch in batches:
            self.assertLessEqual(
                sum(gyb.gmailCost(r) for r in batch.values()), 100)

    def test_low_quota_dispatch(self):
        self.limiter.budget = 60
        self.results = [
            {'a': {'id': 'a'}},
            {'b': {'id': 'b'}},
            {'c': {'id': 'c'}},
        ]
        callback = Mock()
        count = gyb.executeReadBatch(
            self.gmail,
            {'a': read(), 'b': read(), 'c': read()},
            callback)
        self.assertEqual(count, 3)
        self.assertEqual(self.sent, [['a'], ['b'], ['c']])
        self.assertEqual(self.now, 120)
        self.assertEqual(callback.call_count, 3)

    def test_cli_applies_quota_budget(self):
        self.messages('a', 'b')
        self.results = [
            {'a': {'id': 'a', 'raw': 'YQ==',
                   'internalDate': '1000'}},
            {'b': {'id': 'b', 'raw': 'Yg==',
                   'internalDate': '1000'}},
        ]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup',
                     '--quota-per-minute', '60')
            self.assertEqual(
                len(list(Path(folder).rglob('*.eml'))), 2)

        self.assertIs(gyb.gmail_limiter, self.limiter)
        self.assertEqual(self.limiter.budget, 60)
        self.assertEqual(self.sent, [['a'], ['b']])
        self.assertEqual(self.now, 120)

    def test_configurable_backup_batch_size(self):
        ids = [str(i) for i in range(51)]

        cases = [
            ((), [10, 10, 10, 10, 10, 1]),
            (('--batch-size', '50'), [40, 10, 1]),
            (('--batch-size', '50',
              '--quota-per-minute', '6000'), [50, 1]),
            (('--batch-size', '100',
              '--quota-per-minute', '6000'), [50, 1]),
        ]

        for args, expected in cases:
            with self.subTest(args=args):
                self.sent.clear()
                self.messages(*ids)

                def respond(keys):
                    return {
                        key: {
                            'id': key,
                            'raw': 'YQ==',
                            'internalDate': '1000',
                        }
                        for key in keys
                    }

                self.results = [respond for _ in expected]

                with tempfile.TemporaryDirectory() as folder:
                    self.cli(folder, 'backup', *args)
                    self.assertEqual(
                        len(list(Path(folder).rglob('*.eml'))),
                        51)

                self.assertEqual(
                    [len(batch) for batch in self.sent],
                    expected)
                self.assertEqual(
                    [key for batch in self.sent for key in batch],
                    ids)
                self.assertEqual(self.results, [])

    def parse_stats(self, output):
        return dict(
            (key.strip(), value.strip())
            for key, value in (
                line.split(':', 1)
                for line in output.splitlines()
                if ':' in line))

    def test_stats_backup_with_retry(self):
        self.messages('a', 'b')
        self.results = [
            {'a': {'id': 'a', 'raw': 'YQ==',
                   'internalDate': '1000'},
             'b': error(429)},
            {'b': {'id': 'b', 'raw': 'Yg==',
                   'internalDate': '1000'}},
        ]
        with tempfile.TemporaryDirectory() as folder, \
                patch('sys.stderr', new_callable=io.StringIO) as output:
            self.cli(folder, 'backup', '--stats')

        stats = self.parse_stats(output.getvalue())
        self.assertEqual(stats['Status'], 'completed')
        self.assertEqual(stats['Quota budget/min'], '2400')
        self.assertEqual(stats['Accounted quota units'], '185')
        self.assertEqual(stats['Quota reservations'], '3')
        self.assertEqual(stats['Messages backed up'], '2')
        self.assertEqual(stats['GYB retry rounds'], '1')
        self.assertEqual(stats['Rate-limit results'], '1')
        self.assertIsNone(gyb.run_stats.get())

    def test_stats_survive_quota_history_expiry(self):
        self.messages('a', 'b')
        self.results = [
            {'a': {'id': 'a', 'raw': 'YQ==',
                   'internalDate': '1000'}},
            {'b': {'id': 'b', 'raw': 'Yg==',
                   'internalDate': '1000'}},
        ]
        with tempfile.TemporaryDirectory() as folder, \
                patch('sys.stderr', new_callable=io.StringIO) as output:
            self.cli(folder, 'backup', '--stats',
                     '--quota-per-minute', '60')

        stats = self.parse_stats(output.getvalue())
        self.assertEqual(stats['Accounted quota units'], '125')
        self.assertEqual(stats['Quota reservations'], '3')
        self.assertEqual(stats['Limiter wait'], '120.0s')
        self.assertEqual(stats['Messages backed up'], '2')
        self.assertEqual(
            sum(cost for _, cost in self.limiter.history), 60)

    def test_stats_disabled_by_default(self):
        self.messages()
        with tempfile.TemporaryDirectory() as folder, \
                patch('sys.stderr', new_callable=io.StringIO) as output:
            self.cli(folder, 'backup')

        self.assertNotIn('GYB Performance Summary',
                         output.getvalue())
        self.assertIsNone(gyb.run_stats.get())

    def test_stats_failed_backup(self):
        self.messages('a', 'b')
        self.results = [
            {'a': {'id': 'a', 'raw': 'YQ==',
                   'internalDate': '1000'},
             'b': error(400)},
        ]
        with tempfile.TemporaryDirectory() as folder, \
                patch('sys.stderr', new_callable=io.StringIO) as output:
            with self.assertRaises(SystemExit):
                self.cli(folder, 'backup', '--stats')
            self.assertEqual(
                len(list(Path(folder).rglob('*.eml'))), 1)

        stats = self.parse_stats(output.getvalue())
        self.assertEqual(stats['Status'], 'failed')
        self.assertEqual(stats['Messages backed up'], '1')
        self.assertEqual(stats['Accounted quota units'], '125')
        self.assertIsNone(gyb.run_stats.get())

    def test_partial_retry(self):
        self.results = [{'a': {'id': 'a'}, 'b': error(403, 'rateLimitExceeded')},
                        {'b': error(429)}, {'b': {'id': 'b'}}]
        callback = Mock()
        count = gyb.executeReadBatch(self.gmail, {'a': read(), 'b': read('minimal')}, callback)
        self.assertEqual(count, 2)
        self.assertEqual(self.sent, [['a', 'b'], ['b'], ['b']])
        self.assertEqual([c for _, c in self.limiter.history], [80, 20, 20])
        self.assertEqual(self.now, 7)
        self.assertEqual(callback.call_count, 2)

    def test_outer_errors(self):
        self.results = [TimeoutError(), error(503), {'a': {'id': 'a'}}]
        self.assertEqual(gyb.executeReadBatch(self.gmail, {'a': read()}, Mock()), 1)
        self.assertEqual(len(self.sent), 3)

    def test_terminal_failure_keeps_success(self):
        self.results = [{'a': error(403, 'forbidden'), 'b': error(500)},
                        {'b': {'id': 'b', 'raw': base64.urlsafe_b64encode(b'test'),
                               'internalDate': '1000'}}]
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        gyb.initializeDB(db, 'test@example.invalid')
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
                gyb, create=True, options=SimpleNamespace(local_folder=folder),
                sqlcur=db.cursor()):
            with self.assertRaises(SystemExit) as failure:
                gyb.executeReadBatch(self.gmail, {'a': read(), 'b': read()}, gyb.backup_message, db)
            self.assertNotEqual(failure.exception.code, 0)
            db.rollback()
            self.assertEqual(db.execute('SELECT uid FROM uids').fetchall(), [('b',)])
            self.assertEqual((Path(folder) / '1970/1/1/b.eml').read_bytes(), b'test')
        self.assertEqual(self.sent, [['a', 'b'], ['b']])

    def test_exhaustion(self):
        self.results = [error(403, 'userRateLimitExceeded')] * 10
        with self.assertRaises(SystemExit):
            gyb.executeReadBatch(self.gmail, {'a': read()}, Mock())
        self.assertEqual(len(self.sent), 10)
        self.assertEqual(self.now, 62 + 4 * 60 + 4.5)

    def test_missing_or_wrong_response(self):
        for response in ({}, {'a': {'id': 'b'}}):
            self.results = [response]
            with self.assertRaises(SystemExit):
                gyb.executeReadBatch(self.gmail, {'a': read()}, Mock())

    def test_disk_error_not_retried(self):
        self.results = [{'a': {'id': 'a'}}]
        with self.assertRaises(OSError):
            gyb.executeReadBatch(self.gmail, {'a': read()}, Mock(side_effect=OSError()))
        self.assertEqual(len(self.sent), 1)

    def test_single_request(self):
        request = read()
        request.execute = Mock(side_effect=[error(429), {'id': 'a'}])
        self.assertEqual(gyb.callGAPI(request, None), {'id': 'a'})
        self.assertEqual(len(self.limiter.history), 2)
        request.execute = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            gyb.callGAPI(request, None)
        self.assertEqual(request.execute.call_count, 10)

    def test_large_estimate_batch(self):
        ids = [str(i) for i in range(100)]
        self.results = [{key: {'id': key, 'sizeEstimate': 3} for key in ids[i:i+50]}
                        for i in range(0, 100, 50)]
        self.gmail.users().messages().get.side_effect = lambda **kw: read(kw['format'])
        with patch.object(gyb, 'options', SimpleNamespace(batch_size=100, debug=False), create=True), \
                patch('sys.stdout', new_callable=io.StringIO):
            sizes = gyb.getSizeOfMessages(ids, self.gmail)
        self.assertEqual(sizes, dict.fromkeys(ids, 3))
        self.assertEqual([len(batch) for batch in self.sent], [50, 50])
        self.assertEqual(self.now, 25)

    @requires_multipart
    def test_google_client_multipart(self):
        from googleapiclient.discovery import build

        http = SimpleNamespace(request=Mock(spec=[]))
        http.request.side_effect = [
            multipart(('a', 200, {'id': 'a'}),
                      ('b', 403, {'error': {'errors': [{'reason': 'rateLimitExceeded'}]}})),
            multipart(('b', 200, {'id': 'b'}))]
        gmail = build('gmail', 'v1', http=http, static_discovery=True, cache_discovery=False)
        requests = {key: gmail.users().messages().get(userId='me', id=key, format='raw')
                    for key in ('a', 'b')}
        callback = Mock()
        self.assertEqual(gyb.executeReadBatch(gmail, requests, callback), 2)
        self.assertEqual([c for _, c in self.limiter.history], [120, 60])
        self.assertNotIn('/messages/a?', http.request.call_args.kwargs['body'])
        self.assertIn('/messages/b?', http.request.call_args.kwargs['body'])

    def test_omitted_format_and_method_costs(self):
        from googleapiclient.discovery import build
        gmail = build('gmail', 'v1', http=SimpleNamespace(request=Mock(spec=[])),
                      static_discovery=True, cache_discovery=False)
        messages = gmail.users().messages()
        labels = gmail.users().labels()
        default = messages.get(userId='me', id='a')
        self.assertNotIn('format=', default.uri)
        for request, cost in [
                (default, 60), (messages.list(userId='me'), 5),
                (messages.batchDelete(userId='me', body={'ids': ['a']}), 50),
                (messages.import_(userId='me', body={}), 25),
                (messages.insert(userId='me', body={}), 25),
                (labels.list(userId='me'), 1),
                (labels.create(userId='me', body={}), 5),
                (labels.delete(userId='me', id='x'), 5)]:
            self.assertEqual(gyb.gmailCost(request), cost)

    def test_retry_after(self):
        from email.utils import formatdate
        first, second = error(429), error(403, 'rateLimitExceeded')
        first.resp['retry-after'] = '11'
        second.resp['retry-after'] = formatdate(1090, usegmt=True)
        self.results = [{'a': first, 'b': second}, {'a': {'id': 'a'}, 'b': {'id': 'b'}}]
        with patch.object(gyb.time, 'time', return_value=1000):
            gyb.executeReadBatch(self.gmail, {'a': read(), 'b': read()}, Mock())
        self.assertEqual(self.now, 90)
        req = read()
        req.execute = Mock(side_effect=[first, {'id': 'a'}])
        gyb.callGAPI(req, None)
        self.assertEqual(self.now, 104)
        first.resp['retry-after'] = 'invalid'
        self.assertEqual(gyb.retryAfter(first), 0)

    def test_capacity_wait(self):
        self.limiter.acquire(2100)
        self.limiter.acquire(600)
        self.assertEqual(self.now, 60)
        self.limiter.acquire(2400)
        self.assertEqual(self.now, 120)

    def test_permanent_error(self):
        req = read()
        req.execute = Mock(side_effect=error(403, 'forbidden'))
        with self.assertRaises(SystemExit) as failure:
            gyb.callGAPI(req, None)
        self.assertNotEqual(failure.exception.code, 0)
        req.execute.assert_called_once()

    @requires_multipart
    def test_auth_replay_subset(self):
        gmail, _ = offline_gmail(
            multipart(('a', 200, {'id': 'a'}), ('b', 401, {})),
            multipart(('b', 200, {'id': 'b'})))
        service = gmail.users().messages()
        requests = {'a': service.get(userId='me', id='a'),
                    'b': service.get(userId='me', id='b', format='minimal')}
        gyb.executeReadBatch(gmail, requests, Mock())
        self.assertEqual([c for _, c in self.limiter.history], [80, 20])
        self.assertEqual(gyb.active_gmail_cost.get(), 0)

    def test_auth_replay_single(self):
        # A synthetic transport and mock token provider exercise the real
        # AuthorizedHttp re-entry path without reading local credentials.
        provider = Mock()
        http = Mock()
        http.request.side_effect = [(Response({'status': '401'}), b''),
                                    (Response({'status': '200'}), b'{}')]
        authorized = gyb.google_auth_httplib2.AuthorizedHttp(provider, http=http)
        req = read()
        req.execute = lambda: authorized.request('https://example.invalid')
        gyb.executeWithQuota(req)
        self.assertEqual(http.request.call_count, 2)
        self.assertEqual([c for _, c in self.limiter.history], [60, 60])

    def test_partial_import(self):
        req = SimpleNamespace(methodId='gmail.users.messages.import', resumable=None)
        self.results = [{'1': {'id': 'new'}, '2': error(429)}, {'2': {'id': 'other'}}]
        with patch.object(gyb, 'restored_message') as callback:
            gyb.executeImportBatch(self.gmail, {'1': req, '2': req})
        self.assertEqual(self.sent, [['1', '2'], ['2']])
        self.assertEqual([c for _, c in self.limiter.history], [50, 25])
        self.assertEqual(callback.call_count, 2)

    def cli(self, folder, action, *args):
        with patch.object(gyb, 'doGYBCheckForUpdates'), \
                patch.object(gyb, 'buildGAPIServiceObject', return_value=self.gmail), \
                patch.object(gyb, 'sqlconn', None, create=True), \
                patch.object(gyb, 'allLabels', {'INBOX': 'INBOX'}), \
                patch('sys.stdout', new_callable=io.StringIO):
            try:
                gyb.main(['--service-account', '--email', 'test@example.invalid',
                          '--local-folder', folder, '--action', action, *args])
            finally:
                if gyb.sqlconn is not None:
                    gyb.sqlconn.close()

    def messages(self, *ids):
        service = self.gmail.users().messages()
        service.list.return_value = SimpleNamespace(
            methodId='gmail.users.messages.list',
            execute=lambda: {'messages': [{'id': key} for key in ids]})
        service.get.side_effect = lambda **kw: read(kw['format'])
        service.import_.return_value = SimpleNamespace(
            methodId='gmail.users.messages.import', resumable=None,
            execute=lambda: {'id': 'created'})
        return service

    def test_interrupted_backup_resume_and_restore(self):
        messages = self.messages('a', 'b')
        a = {'id': 'a', 'internalDate': '1000', 'raw': 'YQ=='}
        b = dict(a, id='b', raw='Yg==')
        self.results = [{'a': a, 'b': b}, {'b': b}, {'a': {'id': 'a', 'labelIds': []}}]
        original = gyb.backup_message

        def interrupt(key, response, exception):
            original(key, response, exception)
            if key == 'b':
                raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as folder:
            with patch.object(gyb, 'backup_message', interrupt), self.assertRaises(KeyboardInterrupt):
                self.cli(folder, 'backup')
            self.cli(folder, 'backup')
            self.assertEqual(self.sent, [['a', 'b'], ['b'], ['a']])
            db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
            try:
                self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone(), (2,))
                self.assertEqual(db.execute('SELECT uid FROM uids ORDER BY uid').fetchall(),
                                 [('a',), ('b',)])
            finally:
                db.close()
            self.assertEqual(len(list(Path(folder).rglob('*.eml'))), 2)
            self.cli(folder, 'restore')
            self.cli(folder, 'restore')
            self.assertEqual(messages.import_.call_count, 2)

    def test_purge_estimate_and_chat(self):
        messages = self.messages('a')
        messages.batchDelete.return_value = SimpleNamespace(
            methodId='gmail.users.messages.batchDelete', execute=lambda: {})
        self.results = [{'a': {'id': 'a', 'sizeEstimate': 12}},
                        {'a': {'id': 'a', 'internalDate': '1000', 'threadId': 't',
                               'payload': {'body': {'data': 'SGk='}}}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'purge')
            self.cli(folder, 'estimate')
            self.cli(folder, 'backup-chat')
            self.assertEqual(len(list(Path(folder).rglob('*.eml'))), 1)
        self.assertEqual([c for _, c in self.limiter.history], [5, 50, 5, 20, 5, 60])

    def test_two_mboxes(self):
        self.messages()
        with tempfile.TemporaryDirectory() as folder:
            self.results = []
            for name in ['a.mbox', 'b.mbox']:
                path = Path(folder) / name
                path.write_bytes(b'From x Sat Jan  1 00:00:00 2000\nSubject: test\n\nbody\n')
                import hashlib
                key = hashlib.md5(f'{path}-1'.encode()).hexdigest()[:25]
                self.results.append({key: {'id': 'created'}})
            results = {k: v for part in self.results for k, v in part.items()}
            self.results = [lambda keys: {k: results[k] for k in keys}] * 2
            self.cli(folder, 'restore-mbox', '--batch-size', '10', '--strip-labels')
            self.assertEqual([len(keys) for keys in self.sent], [1, 1])
            self.assertEqual({keys[0] for keys in self.sent}, set(results))

    def test_repeated_ids_across_pages(self):
        messages = self.messages()
        messages.list.return_value.execute = Mock(side_effect=[
            {'messages': [{'id': 'a'}], 'nextPageToken': 'next'},
            {'messages': [{'id': 'a'}, {'id': 'b'}]}])
        self.results = [{key: {'id': key, 'internalDate': '1000', 'raw': 'YQ=='}}
                        for key in ['a', 'b']]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup', '--batch-size', '1')
        self.assertEqual(self.sent, [['a'], ['b']])
        self.assertEqual([c for _, c in self.limiter.history], [5, 5, 60, 60])

    def test_ambiguous_import(self):
        service = self.messages()
        req = service.import_.return_value
        req.execute = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            gyb.callGAPI(service, 'import_')
        req.execute.assert_called_once()
        self.results = [TimeoutError()]
        with self.assertRaises(SystemExit):
            gyb.executeImportBatch(self.gmail, {'1': req})
        self.assertEqual(self.sent, [['1']])

    def test_oversized_import(self):
        req = self.messages().import_.return_value
        requests = {str(i): req for i in range(100)}
        self.results = [lambda keys: {k: {'id': 'new' + k} for k in keys}] * 2
        with patch.object(gyb, 'restored_message') as saved:
            gyb.executeImportBatch(self.gmail, requests)
        self.assertEqual(saved.call_count, 100)
        self.assertEqual([len(keys) for keys in self.sent], [50, 50])
        self.assertEqual(self.now, 60)

    def test_bad_payload_preserves_prior_commit(self):
        self.messages('a', 'b')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ=='},
                         'b': {'id': 'b', 'internalDate': '1000', 'raw': ''}}]
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.cli(folder, 'backup')
            db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
            try:
                self.assertEqual(db.execute('SELECT uid FROM uids').fetchall(), [('a',)])
            finally:
                db.close()

    def test_single_import_reuses_session(self):
        service = self.messages()
        req = service.import_.return_value
        req.execute = Mock(side_effect=[error(429), {'id': 'new'}])
        self.assertEqual(gyb.callGAPI(service, 'import_'), {'id': 'new'})
        service.import_.assert_called_once()
        self.assertEqual([c for _, c in self.limiter.history], [25, 25])

    def test_download_integrity(self):
        service = self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==',
                               'sizeEstimate': 99}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            self.assertEqual(service.get.call_count, 1)
            self.assertIn('sizeEstimate', service.get.call_args.kwargs['fields'].split(','))
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT message_num, gmail_sha256, gmail_size_estimate, '
                                            'original_size, confidence FROM message_integrity').fetchall(),
                                 [(1, hashlib.sha256(b'a').hexdigest(), 99, 1, 3)])

    def test_bad_optional_estimate_does_not_prevent_verified_download(self):
        self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==', 'sizeEstimate': {}}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT gmail_size_estimate, original_size, confidence '
                                            'FROM message_integrity').fetchall(), [(None, 1, 3)])

    def test_backup_migrates_legacy_database_without_trusting_existing_bytes(self):
        service = self.messages('old', 'new')
        self.results = [{'new': {'id': 'new', 'internalDate': '1000', 'raw': 'Yg=='}}]
        with tempfile.TemporaryDirectory() as folder, closing(
                sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
            gyb.initializeDB(db, 'test@example.invalid')
            db.execute('DROP TABLE message_integrity')
            db.execute("INSERT INTO messages VALUES (17, 'old.eml', 123)")
            db.execute("INSERT INTO uids VALUES (17, 'old')")
            db.execute("INSERT INTO labels VALUES (17, 'INBOX')")
            db.commit()
            (Path(folder) / 'old.eml').write_bytes(b'a')
            self.cli(folder, 'backup', '--fast-incremental')
            self.assertEqual(service.get.call_count, 1)
            self.assertEqual(service.get.call_args.kwargs['id'], 'new')
            self.assertEqual(db.execute('SELECT message_num, confidence FROM message_integrity')
                             .fetchall(), [(18, 3)])
            self.cli(folder, 'verify-local')
            self.assertEqual(db.execute('SELECT message_num, confidence, gmail_sha256 FROM '
                                        'message_integrity ORDER BY message_num').fetchall(),
                             [(17, 1, None), (18, 3, hashlib.sha256(b'b').hexdigest())])
            self.assertEqual(db.execute('SELECT * FROM messages WHERE message_num=17').fetchone(),
                             (17, 'old.eml', 123))
            self.assertEqual(db.execute('SELECT * FROM labels').fetchall(), [(17, 'INBOX')])

    def test_label_refresh_enables_offline_size_verification(self):
        service = self.messages('legacy', 'checked')
        self.results = [{'legacy': {'id': 'legacy', 'sizeEstimate': 100, 'labelIds': ['INBOX']},
                         'checked': {'id': 'checked', 'sizeEstimate': 100}}]
        with tempfile.TemporaryDirectory() as folder, closing(
                sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db, \
                patch.object(gyb, 'allLabelIds', {'INBOX': 'INBOX'}):
            gyb.initializeDB(db, 'test@example.invalid')
            for num, uid in [(17, 'legacy'), (42, 'checked')]:
                db.execute('INSERT INTO messages VALUES (?, ?, 123)', (num, uid + '.eml'))
                db.execute('INSERT INTO uids VALUES (?, ?)', (num, uid))
                (Path(folder) / (uid + '.eml')).write_bytes(b'a' * 101)
            db.execute("INSERT INTO message_integrity VALUES (42, NULL, 88, 101, 1, '2000-01-01')")
            db.commit()
            self.cli(folder, 'backup')
            self.assertEqual(self.sent, [['legacy', 'checked']])
            self.assertEqual(service.get.call_count, 2)
            for call in service.get.call_args_list:
                self.assertEqual(call.kwargs['format'], 'minimal')
                self.assertEqual(set(call.kwargs['fields'].split(',')), {'id', 'labelIds', 'sizeEstimate'})
            self.assertEqual(db.execute('SELECT * FROM labels').fetchall(), [(17, 'INBOX')])
            self.assertEqual(db.execute('SELECT * FROM message_integrity ORDER BY message_num').fetchall(),
                             [(17, None, 100, None, 0, None), (42, None, 100, 101, 1, '2000-01-01')])
            self.cli(folder, 'verify-local')
            self.assertEqual(db.execute('SELECT confidence, gmail_sha256 FROM message_integrity').fetchall(),
                             [(2, None), (2, None)])

    def test_unusable_refresh_estimates_preserve_evidence_and_refresh_labels(self):
        self.messages('a')
        responses = [{}] + [{'sizeEstimate': value} for value in (None, 0, -1, True, 1.5, '5', {}, 2**31)]
        self.results = [{'a': dict(response, id='a')} for response in responses]
        with tempfile.TemporaryDirectory() as folder, closing(
                sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
            gyb.initializeDB(db, 'test@example.invalid')
            db.execute("INSERT INTO messages VALUES (17, 'a.eml', 123)")
            db.execute("INSERT INTO uids VALUES (17, 'a')")
            db.execute('INSERT INTO message_integrity (message_num, gmail_size_estimate) VALUES (17, 3)')
            (Path(folder) / 'a.eml').write_bytes(b'abc')
            for response in responses:
                with self.subTest(response=response):
                    db.execute("INSERT INTO labels VALUES (17, 'INBOX')")
                    db.commit()
                    self.cli(folder, 'backup')
                    self.assertFalse(db.execute('SELECT * FROM labels').fetchall())
                    self.assertEqual(db.execute('SELECT gmail_size_estimate FROM message_integrity')
                                     .fetchall(), [(3,)])

    def test_refresh_does_not_repair_or_promote_modified_file(self):
        service = self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==', 'sizeEstimate': 9}},
                        {'a': {'id': 'a', 'labelIds': [], 'sizeEstimate': 1}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            path = next(Path(folder).rglob('*.eml'))
            path.write_bytes(b'b')
            with self.assertRaises(SystemExit) as result:
                self.cli(folder, 'verify-local')
            self.assertEqual(result.exception.code, 1)
            self.cli(folder, 'backup')
            self.assertEqual(service.get.call_args.kwargs['format'], 'minimal')
            self.assertEqual(path.read_bytes(), b'b')
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT confidence, gmail_sha256, original_size, '
                                            'gmail_size_estimate FROM message_integrity').fetchall(),
                                 [(-1, hashlib.sha256(b'a').hexdigest(), 1, 9)])

    def test_failed_download_readback(self):
        self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ=='}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(gyb, 'file_sha256', return_value='bad'):
            with self.assertRaisesRegex(OSError, 'verification failed'):
                self.cli(folder, 'backup')
            self.assertFalse(list(Path(folder).rglob('*.eml')))
            db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
            try:
                self.assertFalse(db.execute('SELECT * FROM message_integrity').fetchall())
                self.assertFalse(db.execute('SELECT * FROM messages').fetchall())
            finally:
                db.close()

    def test_repair_missing_file_preserves_restore_identity(self):
        for action in ('backup', 'backup-chat'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as folder:
                messages = self.messages('a')
                a = {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==',
                     'threadId': 't', 'payload': {'body': {'data': 'SGk='}}}
                self.results = [{'a': a}, {'a': a}]
                self.cli(folder, action)
                path = next(Path(folder).rglob('*.eml'))
                path.unlink()
                self.cli(folder, action)
                db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
                try:
                    self.assertEqual(db.execute('SELECT message_num FROM messages').fetchall(), [(1,)])
                    if action == 'backup-chat':
                        self.assertFalse(db.execute('SELECT * FROM message_integrity').fetchall())
                        self.cli(folder, 'verify-local')
                        self.assertEqual(db.execute('SELECT gmail_sha256, gmail_size_estimate, original_size, '
                                                    'confidence FROM message_integrity').fetchall(),
                                         [(None, None, None, 1)])
                    self.assertEqual(db.execute('SELECT * FROM uids').fetchall(), [(1, 'a')])
                finally:
                    db.close()
                self.cli(folder, 'restore')
                self.assertEqual(messages.import_.call_count, 1)
                messages.import_.reset_mock()

    def test_failed_repair_is_not_mistaken_for_success(self):
        self.messages('a')
        a = {'id': 'a', 'internalDate': '1000', 'raw': 'YQ=='}
        self.results = [{'a': a}, {'a': dict(a, raw='YmI=', sizeEstimate=2)}, {'a': a}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            path = next(Path(folder).rglob('*.eml'))
            path.unlink()
            with patch.object(gyb.os, 'replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    self.cli(folder, 'backup')
            self.assertFalse(path.exists())
            self.assertFalse(list(path.parent.iterdir()))
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT gmail_sha256, original_size, gmail_size_estimate '
                                            'FROM message_integrity').fetchall(),
                                 [(hashlib.sha256(b'a').hexdigest(), 1, None)])
            self.cli(folder, 'backup')
            self.assertEqual(path.read_bytes(), b'a')

    def test_empty_file_recovery_records_changed_download(self):
        self.messages('a')
        a = {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==', 'sizeEstimate': 1}
        self.results = [{'a': a}, {'a': dict(a, raw='YmI=', sizeEstimate=2)}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            path = next(Path(folder).rglob('*.eml'))
            path.write_bytes(b'')
            self.cli(folder, 'backup')
            self.assertEqual(path.read_bytes(), b'bb')
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT message_num, gmail_sha256, gmail_size_estimate, '
                                            'original_size, confidence FROM message_integrity').fetchall(),
                                 [(1, hashlib.sha256(b'bb').hexdigest(), 2, 2, 3)])
            self.cli(folder, 'verify-local')

    def test_synthetic_chat_replacement_clears_previous_download_evidence(self):
        self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': 'YQ==', 'sizeEstimate': 1}},
                        {'a': {'id': 'a', 'internalDate': '1000', 'threadId': 't',
                               'payload': {'body': {'data': 'SGk='}}}},
                        {'a': {'id': 'a', 'labelIds': ['CHAT'], 'sizeEstimate': 99}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(gyb, 'allLabelIds', {'CHAT': 'CHAT'}):
            self.cli(folder, 'backup')
            with closing(sqlite3.connect(Path(folder) / 'msg-db.sqlite')) as db:
                self.assertEqual(db.execute('SELECT confidence FROM message_integrity').fetchall(), [(3,)])
                next(Path(folder).rglob('*.eml')).unlink()
                self.cli(folder, 'backup-chat')
                self.assertFalse(db.execute('SELECT * FROM message_integrity').fetchall())
                self.cli(folder, 'backup', '--search', 'is:chat')
                self.cli(folder, 'verify-local')
                self.assertEqual(db.execute('SELECT * FROM labels').fetchall(), [(1, 'CHAT')])
                self.assertEqual(db.execute('SELECT message_num, gmail_sha256, gmail_size_estimate, '
                                            'original_size, confidence FROM message_integrity').fetchall(),
                                 [(1, None, None, None, 1)])

    @requires_multipart
    def test_incomplete_multipart_keeps_import_success(self):
        gmail, http = offline_gmail(multipart(('a', 200, {'id': 'imported'})))
        requests = {k: gmail.users().messages().import_(userId='me', body={}) for k in 'ab'}
        with patch.object(gyb, 'restored_message') as saved, self.assertRaises(SystemExit) as failure:
            gyb.executeImportBatch(gmail, requests)
        self.assertNotEqual(failure.exception.code, 0)
        saved.assert_called_once_with('a', {'id': 'imported'}, None)
        http.request.assert_called_once()

    @requires_multipart
    def test_real_auth_replay_failure_does_not_resend_success(self):
        gmail, http = offline_gmail(
            multipart(('a', 200, {'id': 'a'}), ('b', 401, {})),
            (Response({'status': '503'}), b'{}'),
            multipart(('b', 200, {'id': 'b'})))
        requests = {k: gmail.users().messages().get(userId='me', id=k) for k in 'ab'}
        saved = Mock()
        self.assertEqual(gyb.executeReadBatch(gmail, requests, saved), 2)
        self.assertEqual([c.args[0] for c in saved.call_args_list], ['a', 'b'])
        self.assertEqual([c for _, c in self.limiter.history], [120, 60, 60])
        for call in http.request.call_args_list[1:]:
            self.assertNotIn('/messages/a?', call.kwargs['body'])

    @requires_multipart
    def test_outer_gateway_failure_does_not_replay_imports(self):
        gmail, http = offline_gmail((Response({'status': '504'}), b'{}'))
        req = gmail.users().messages().import_(userId='me', body={})
        with self.assertRaises(SystemExit):
            gyb.executeImportBatch(gmail, {'a': req})
        http.request.assert_called_once()

    @requires_multipart
    def test_batch_releases_response_buffers(self):
        import gc
        import weakref
        gmail, _ = offline_gmail(multipart(('a', 200, {'id': 'a'})))
        factory = gmail.new_batch_http_request
        refs = []

        def tracked():
            batch = factory()
            refs.append(weakref.ref(batch))
            return batch

        gmail.new_batch_http_request = tracked
        requests = {'a': gmail.users().messages().get(userId='me', id='a')}
        enabled = gc.isenabled()
        gc.disable()
        try:
            gyb.executeReadBatch(gmail, requests, Mock())
            self.assertIsNone(refs[0]())
        finally:
            if enabled:
                gc.enable()

    def test_import_resumes_correct_byte_range(self):
        gmail, http = offline_gmail(
            (Response({'status': '200', 'location': 'https://example.invalid/session'}), b''),
            (Response({'status': '308', 'range': 'bytes=0-2'}), b''),
            (Response({'status': '200'}), b'{"id":"new"}'))
        self.messages('a')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000',
                               'raw': base64.urlsafe_b64encode(b'0123456789')}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            self.gmail = gmail
            self.cli(folder, 'restore')
        last = http.request.call_args.kwargs
        self.assertEqual(last['headers']['Content-Range'], 'bytes 3-9/10')
        self.assertEqual(last['headers']['Content-Length'], '7')
        self.assertEqual([c for _, c in self.limiter.history], [5, 60, 25, 25, 25])

    def test_resumable_import_checks_after_lost_ack(self):
        gmail, http = offline_gmail(
            (Response({'status': '200', 'location': 'https://example.invalid/session'}), b''),
            TimeoutError(),
            (Response({'status': '200'}), b'{"id":"already-saved"}'))
        media = gyb.MediaIoBaseUpload(io.BytesIO(b'abc'), mimetype='message/rfc822',
                                      resumable=True)
        result = gyb.callGAPI(gmail.users().messages(), 'import_', userId='me',
                              body={}, media_body=media)
        self.assertEqual(result, {'id': 'already-saved'})
        self.assertEqual(http.request.call_args.kwargs['headers']['Content-Range'], 'bytes */3')
        self.assertEqual([c for _, c in self.limiter.history], [25, 25, 25])

    def test_stalled_resumable_upload_is_bounded(self):
        gmail, http = offline_gmail(
            (Response({'status': '200', 'location': 'https://example.invalid/session'}), b''),
            *[(Response({'status': '308'}), b'')] * (gyb.MAX_ATTEMPTS + 1))
        media = gyb.MediaIoBaseUpload(io.BytesIO(b'abc'), mimetype='message/rfc822',
                                      resumable=True)
        with self.assertRaises(OSError):
            gyb.callGAPI(gmail.users().messages(), 'import_', userId='me',
                         body={}, media_body=media)
        self.assertEqual(http.request.call_count, gyb.MAX_ATTEMPTS + 1)

    def test_invalid_first_message_keeps_later_success(self):
        self.messages('a', 'b')
        self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'raw': '!!!!'},
                         'b': {'id': 'b', 'internalDate': '1000', 'raw': 'Yg=='}}]
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.cli(folder, 'backup')
            db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
            try:
                self.assertEqual(db.execute('SELECT uid FROM uids').fetchall(), [('b',)])
            finally:
                db.close()
            self.assertEqual(next(Path(folder).rglob('*.eml')).read_bytes(), b'b')

    def test_corrupt_chat_cannot_be_checkpointed(self):
        self.messages('a')
        for data in ('!!!!', ''):
            with self.subTest(data=data), tempfile.TemporaryDirectory() as folder:
                self.results = [{'a': {'id': 'a', 'internalDate': '1000', 'threadId': 't',
                                       'payload': {'body': {'data': data}}}}]
                with self.assertRaises(ValueError):
                    self.cli(folder, 'backup-chat')
                self.assertFalse(list(Path(folder).rglob('*.eml')))

    def test_error_logging_omits_request_uri(self):
        gmail, _ = offline_gmail((Response({'status': '403'}),
                                  b'{"error":{"message":"Denied","errors":[{"reason":"forbidden"}]}}'))
        with patch('sys.stderr', new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
            gyb.callGAPI(gmail.users().messages(), 'list', userId='me', q='private-search')
        self.assertIn('forbidden', output.getvalue())
        self.assertNotIn('private-search', output.getvalue())

    def test_structured_rate_limits(self):
        for detail in [
                {'details': [{'@type': 'type.googleapis.com/google.rpc.ErrorInfo',
                              'reason': 'RATE_LIMIT_EXCEEDED'}]},
                {'errors': [{'reason': 'forbidden'}, {'reason': 'userRateLimitExceeded'}]}]:
            with self.subTest(detail=detail):
                response = HttpError(Response({'status': '403'}), json.dumps({'error': detail}).encode())
                self.assertTrue(gyb.transient(response))
        self.assertFalse(gyb.transient(error(403, 'dailyLimitExceeded')))

    def test_quota_cooldown_before_nested_label_lookup(self):
        failure = error(429)
        failure.resp['retry-after'] = '90'
        self.results = [{'a': {'id': 'a'}, 'b': failure}, {'b': {'id': 'b'}}]
        dispatched = []

        def save(key, response, exception):
            if key == 'a':
                labels = SimpleNamespace(methodId='gmail.users.labels.list',
                                         execute=lambda: dispatched.append(self.now))
                gyb.callGAPI(labels, None)

        gyb.executeReadBatch(self.gmail, {'a': read(), 'b': read()}, save)
        self.assertEqual(dispatched, [90])
        self.assertLess(self.now, 100)

    def test_truncated_read_retries_only_the_read(self):
        self.results = [gyb.IncompleteRead(b'partial'), {'a': {'id': 'a'}}]
        self.assertEqual(gyb.executeReadBatch(self.gmail, {'a': read()}, Mock()), 1)
        self.assertEqual([c for _, c in self.limiter.history], [60, 60])

    @requires_multipart
    def test_malformed_multipart_retains_confirmed_import(self):
        headers, body = multipart(('a', 200, {'id': 'new'}), ('b', 200, {'id': 'other'}))
        for replacement in (b'Content-ID: invalid', b'X-Missing: true'):
            with self.subTest(header=replacement):
                bad = body.replace(b'Content-ID: <response-test + b>', replacement)
                gmail, http = offline_gmail((headers, bad))
                requests = {k: gmail.users().messages().import_(userId='me', body={})
                            for k in 'ab'}
                with patch.object(gyb, 'restored_message') as saved, self.assertRaises(SystemExit) as failure:
                    gyb.executeImportBatch(gmail, requests)
                self.assertNotEqual(failure.exception.code, 0)
                saved.assert_called_once_with('a', {'id': 'new'}, None)
                http.request.assert_called_once()

    def test_conflicted_label_creation_is_verified_before_import(self):
        for exists in (True, False):
            with self.subTest(exists=exists):
                labels = [{'name': 'Required', 'id': 'Label_123', 'type': 'user'}] if exists else []
                gmail, http = offline_gmail(
                    (Response({'status': '409'}), b'{"error":{"errors":[{"reason":"aborted"}]}}'),
                    (Response({'status': '200'}), json.dumps({'labels': labels}).encode()))
                with patch.multiple(gyb, create=True, gmail=gmail, allLabels={'INBOX': 'INBOX'},
                                    options=SimpleNamespace(debug=False)), \
                        patch('sys.stdout', new_callable=io.StringIO):
                    if exists:
                        self.assertEqual(gyb.labelsToLabelIds(['Required']), ['Label_123'])
                    else:
                        with self.assertRaises(SystemExit) as failure:
                            gyb.labelsToLabelIds(['Required'])
                        self.assertNotEqual(failure.exception.code, 0)
                self.assertEqual(http.request.call_count, 2)
        self.assertEqual([cost for _, cost in self.limiter.history], [5, 1, 5, 1])

    def test_ambiguous_item_is_never_replayed(self):
        for status in (408, 500, 502, 503, 504):
            with self.subTest(status=status):
                req = self.messages().import_.return_value
                self.results = [{'1': error(status), '2': {'id': 'saved'}},
                                {'1': {'id': 'duplicate'}}]
                self.sent.clear()
                with patch.object(gyb, 'restored_message') as saved, self.assertRaises(SystemExit) as failure:
                    gyb.executeImportBatch(self.gmail, {'1': req, '2': req})
                self.assertNotEqual(failure.exception.code, 0)
                self.assertEqual(self.sent, [['1', '2']])
                saved.assert_called_once_with('2', {'id': 'saved'}, None)

    def test_non_resumable_ambiguous_write_is_never_replayed(self):
        for method in ('import', 'insert'):
            for status in (408, 500, 503, 504):
                with self.subTest(method=method, status=status):
                    req = SimpleNamespace(methodId='gmail.users.messages.' + method, resumable=None,
                                          execute=Mock(side_effect=[error(status), {'id': 'duplicate'}]))
                    with self.assertRaises(SystemExit) as failure:
                        gyb.callGAPI(req, None, retry_reasons=[status])
                    self.assertNotEqual(failure.exception.code, 0)
                    req.execute.assert_called_once()

    def test_refresh_omitted_labels_clears_only_that_message(self):
        self.messages('a', 'b')
        initial = {'raw': 'YQ==', 'internalDate': '1000', 'labelIds': ['INBOX']}
        self.results = [{'a': dict(initial, id='a'), 'b': dict(initial, id='b')},
                        {'a': {'id': 'a'}, 'b': error(429)},
                        {'b': {'id': 'b', 'labelIds': ['INBOX']}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(gyb, 'allLabelIds', {'INBOX': 'INBOX'}):
            self.cli(folder, 'backup')
            self.cli(folder, 'backup')
            db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
            try:
                self.assertEqual(db.execute('SELECT uid, label FROM uids JOIN labels USING (message_num)').fetchall(),
                                 [('b', 'INBOX')])
            finally:
                db.close()
        self.assertEqual(self.sent, [['a', 'b'], ['a', 'b'], ['b']])

    def test_read_retry_policy_refuses_writes(self):
        request = self.messages().import_.return_value
        with self.assertRaises(ValueError):
            gyb.executeReadBatch(self.gmail, {'a': request}, Mock())
        self.gmail.new_batch_http_request.assert_not_called()

    @patch.object(gyb, 'BATCH_CLIENT_VERIFIED', False)
    def test_public_client_fallback_saves_each_read_before_next_dispatch(self):
        gmail, http = offline_gmail(
            (Response({'status': '200'}), b'{"id": "a"}'),
            (Response({'status': '429', 'retry-after': '12'}), b'{}'),
            (Response({'status': '200'}), b'{"id": "b"}'))
        gmail.new_batch_http_request = Mock(side_effect=AssertionError('unexpected batch'))
        requests = {k: gmail.users().messages().get(userId='me', id=k, format=fmt)
                    for k, fmt in [('a', 'raw'), ('b', 'minimal')]}
        saved = []

        def save(key, response, exception):
            saved.append((key, http.request.call_count, self.now))

        self.assertEqual(gyb.executeReadBatch(gmail, requests, save), 2)
        self.assertEqual(saved, [('a', 1, 0), ('b', 3, 13.5)])
        self.assertEqual([c for _, c in self.limiter.history], [60, 20, 20])

    @patch.object(gyb, 'BATCH_CLIENT_VERIFIED', False)
    def test_public_client_fallback_import_does_not_replay(self):
        gmail, http = offline_gmail(
            (Response({'status': '200'}), b'{"id": "confirmed"}'),
            (Response({'status': '503'}), b'{}'))
        requests = {k: gmail.users().messages().import_(userId='me', body={}) for k in 'ab'}
        with patch.object(gyb, 'restored_message') as saved, self.assertRaises(SystemExit):
            gyb.executeImportBatch(gmail, requests)
        saved.assert_called_once_with('a', {'id': 'confirmed'}, None)
        self.assertEqual(http.request.call_count, 2)
        self.assertEqual([cost for _, cost in self.limiter.history], [25, 25])

    def test_failed_refresh_preserves_previous_labels(self):
        for failure in (error(403, 'forbidden'), {'id': 'other'}, {'id': 'a', 'labelIds': None}):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder, \
                    patch.object(gyb, 'allLabelIds', {'INBOX': 'INBOX'}):
                self.messages('a')
                self.results = [{'a': {'id': 'a', 'raw': 'YQ==', 'internalDate': '1000',
                                       'labelIds': ['INBOX']}}, {'a': failure}]
                self.cli(folder, 'backup')
                with self.assertRaises((SystemExit, ValueError)):
                    self.cli(folder, 'backup')
                db = sqlite3.connect(Path(folder) / 'msg-db.sqlite')
                try:
                    self.assertEqual(db.execute('SELECT label FROM labels').fetchall(), [('INBOX',)])
                finally:
                    db.close()

    def test_backup_progress_counts_saved_messages(self):
        self.messages('a', 'b', 'c')
        self.results = [{'a': {'id': 'a', 'raw': 'YQ==', 'internalDate': '1000'},
                         'b': {'id': 'b', 'labelIds': ['CHAT']}, 'c': error(503)},
                        {'c': {'id': 'c', 'raw': 'Yw==', 'internalDate': '1000'}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(gyb, 'rewrite_line') as report:
            self.cli(folder, 'backup')
            self.assertEqual(len(list(Path(folder).rglob('*.eml'))), 2)
        progress = [call.args[0] for call in report.call_args_list if call.args[0].startswith('backed up')]
        self.assertEqual(progress, ['backed up 2 of 3 messages'])

    def test_estimate_counts_unique_successful_reads(self):
        self.messages('a', 'a', 'b')
        self.results = [{'a': {'id': 'a', 'sizeEstimate': 10}, 'b': error(429)},
                        {'b': {'id': 'b', 'sizeEstimate': 20}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(gyb, 'rewrite_line') as report:
            self.cli(folder, 'estimate')
        report.assert_called_with('Estimated size 30.00b 2/2 messages')
        self.assertEqual(self.sent, [['a', 'b'], ['b']])

    def test_restore_checkpoints_only_confirmed_sibling_after_503(self):
        self.messages('a', 'b')
        self.results = [{'a': {'id': 'a', 'raw': 'YQ==', 'internalDate': '2000'},
                         'b': {'id': 'b', 'raw': 'Yg==', 'internalDate': '1000'}},
                        {'1': error(503), '2': {'id': 'confirmed'}}]
        with tempfile.TemporaryDirectory() as folder:
            self.cli(folder, 'backup')
            with self.assertRaises(SystemExit) as failure:
                self.cli(folder, 'restore', '--batch-size', '2')
            self.assertIn('before resuming', str(failure.exception))
            db = sqlite3.connect(Path(folder) / 'test@example.invalid-restored.sqlite')
            try:
                self.assertEqual(db.execute('SELECT message_num FROM restored_messages').fetchall(),
                                 [(2,)])
            finally:
                db.close()
        self.assertEqual(self.sent, [['a', 'b'], ['1', '2']])
        self.assertEqual([cost for _, cost in self.limiter.history], [5, 120, 50])
