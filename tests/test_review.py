"""Synthetic MIME comparisons, independent of the backup database."""
from contextlib import redirect_stdout
from email.message import EmailMessage
import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gyb_review


def multipart(files):
    msg = EmailMessage()
    msg.set_content('text')
    for name, payload in files:
        msg.add_attachment(payload, filename=name, maintype='application', subtype='octet-stream')
    msg.set_boundary('fixed')
    return msg.as_bytes()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def file(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return SimpleNamespace(path=path, digest=hashlib.sha256(data).hexdigest(), size=len(data))

    def compare(self, left, right):
        output = io.StringIO()
        with redirect_stdout(output):
            gyb_review.compare_mime(self.file('original', left), self.file('staged', right))
        return output.getvalue()

    def test_other_header_changes_are_named_and_bounded(self):
        for name in ('Reply-To', 'Cc', 'Received'):
            with self.subTest(header=name):
                report = self.compare(f'{name}: a@example.invalid\n\nbody'.encode(),
                                      f'{name}: b@example.invalid\n\nbody'.encode())
                self.assertIn(name, report)
                self.assertIn('changed', report.lower())
        many = b''.join(f'X-Test-{n}: extra\n'.encode() for n in range(80))
        report = self.compare(many + b'\nbody', b'\nbody')
        self.assertIn('X-Test-', report)
        self.assertLessEqual(report.count('X-Test-'), 10)

    def test_epilogue_only_difference_is_explicit(self):
        msg = multipart([('doc', b'payload')])
        report = self.compare(msg + b'old', msg + b'new')
        self.assertIn('files differ outside the compared fields', report.lower())
        self.assertNotIn('old', report)
        self.assertNotIn('outside the compared fields', self.compare(msg, msg))

    def test_attachment_order_is_reported(self):
        files = [('a', b'one'), ('b', b'two')]
        report = self.compare(multipart(files), multipart(reversed(files)))
        self.assertIn('part order changed', report.lower())
        self.assertNotIn('Added Attachment', report)

    def test_duplicate_parts_are_matched_by_occurrence(self):
        files = [('copy', b'first'), ('copy', b'second')]
        report = self.compare(multipart(files), multipart([files[0], ('copy', b'edited')]))
        self.assertEqual(report.count('Changed Attachment'), 1)
        for data in (b'first', b'second', b'edited'):
            self.assertIn(hashlib.sha256(data).hexdigest(), report)
        swapped = self.compare(multipart(files), multipart(reversed(files)))
        self.assertIn('part order changed', swapped.lower())

    def test_mime_metadata_change_without_payload_change(self):
        msg = multipart([('file', b'data')])
        self.assertIn('Changed MIME headers', self.compare(
            msg, msg.replace(b'disposition: attachment', b'disposition: inline')
                    .replace(b'Disposition: attachment', b'Disposition: inline')))

    def test_long_header_shows_first_difference(self):
        common = b'Subject: ' + b'common ' * 200
        report = self.compare(common + b'LEFT\n\nbody', common + b'RIGHT\n\nbody')
        self.assertIn('LEFT', report)
        self.assertIn('RIGHT', report)
        self.assertLess(len(report), 900)
        report = self.compare(common + b'LEFT' + b'x' * 17000 + b'\n\nbody',
                              common + b'RIGHT' + b'x' * 17000 + b'\n\nbody')
        self.assertIn('LEFT', report)
        self.assertIn('RIGHT', report)
        self.assertIn('oversized header', report)

    def test_defects_and_unsupported_content_are_attributed(self):
        good = b'Subject: Good\n\nbody'
        for data, reason in [
                (b'From: broken\n\nbody', 'malformed headers'),
                (b'Content-Type: message/rfc822\n\nSubject: nested\n\nbody', 'nested message'),
                (b'Content-Transfer-Encoding: unknown\n\nabc', 'unknown transfer encoding')]:
            for side in ('original', 'staged'):
                with self.subTest(side=side, reason=reason):
                    report = self.compare(data, good) if side == 'original' else self.compare(good, data)
                    self.assertIn(f'MIME comparison incomplete: {side}', report)
                    self.assertIn(reason, report)
                    self.assertIn('Good', report)

    def test_header_fallback_for_each_limit_and_both_files(self):
        left = b'Subject: Left\nFrom: a@example.invalid\n'
        right = b'Subject: Right\nFrom: b@example.invalid\n\nbody'
        cases = [
            (left + b'\n' + b'x' * 30000, 'size limit'),
            (b'X-Long: ' + b'x' * 17000 + b'\n' + left + b'\nbody', 'oversized header'),
            (left + b'\n' + b'--many\n' * 1500, 'boundaries'),
            (left + b'To: a@test\n' * 1000 + b'\nbody', 'too many headers'),
        ]
        for data, reason in cases:
            with self.subTest(reason=reason), patch.object(gyb_review, 'MAX_BYTES', 25000):
                report = self.compare(data, right)
                for text in ('Left', 'Right', 'a@example.invalid', 'b@example.invalid',
                             'MIME comparison incomplete: original', reason):
                    self.assertIn(text, report)
                self.assertLess(len(report), 1500)

    def test_ordinary_large_message_and_crlf_lines_are_parsed(self):
        self.assertGreaterEqual(gyb_review.MAX_BYTES, 34 * 1024 * 1024)
        body = b'1234567890' * 4 + b'\r\n'
        msg = b'Subject: Ordinary\r\n\r\n' + body * 110000 + b'--text\r\n' * 220
        report = self.compare(msg, b'\nother')
        self.assertIn('Ordinary', report)
        self.assertIn('Plain text differs', report)
        self.assertNotIn('incomplete', report)
        self.assertNotIn('header preview truncated', self.compare(b'\n' + body * 10000, b'\nother'))

    def test_line_limit_counts_crlf_once(self):
        with patch.object(gyb_review, 'MAX_LINES', 10, create=True):
            for newline in (b'\n', b'\r', b'\r\n'):
                with self.subTest(newline=newline):
                    header = b'Subject: Lines' + newline * 2
                    report = self.compare(header + newline * 7, header)
                    self.assertNotIn('incomplete', report)
                    report = self.compare(header + newline * 10, header)
                    self.assertIn('Lines', report)
                    self.assertIn('too many lines', report)

    def test_part_and_depth_limits_keep_headers(self):
        deep = b'\ntext'
        for n in range(22):
            deep = (f'Content-Type: multipart/mixed; boundary=b{n}\n\n--b{n}\n'.encode() +
                    deep + f'\n--b{n}--\n'.encode())
        for data, reason in [(multipart([('file', b'one')] * 101), 'too many MIME parts'),
                             (deep, 'deeply nested')]:
            with self.subTest(reason=reason):
                report = self.compare(b'Subject: Limited\n' + data, b'Subject: Valid\n\ntext')
                self.assertIn(reason, report)
                self.assertIn('Limited', report)
                self.assertIn('Valid', report)
                self.assertIn('MIME comparison incomplete: original', report)

    def test_review_detects_change_after_inspection(self):
        original = self.file('original', b'Subject: Before\n\ntext')
        original.path.write_bytes(b'Subject: Edited\n\ntext')
        staged = self.file('staged', b'Subject: Safe\n\nother')
        output = io.StringIO()
        with redirect_stdout(output):
            gyb_review.compare_mime(original, staged)
        self.assertIn('file changed during review', output.getvalue())
        self.assertIn('Safe', output.getvalue())
        self.assertNotIn('Edited', output.getvalue())
