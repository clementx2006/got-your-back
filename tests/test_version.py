import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from packaging.version import Version

import gyb
from gyb_version import parse_fork_version, windows_version


class VersionTests(unittest.TestCase):
    def test_application_and_tag(self):
        self.assertEqual(gyb.__version__, '1.97+cx.3')
        for prefix in ('', 'v', 'V'):
            self.assertEqual(parse_fork_version(prefix + gyb.__version__), Version('1.97+cx.3'))
        self.assertIn('Got Your Back 1.97+cx.3', gyb.getGYBVersion())

    def test_reject_other_channels_and_invalid_tags(self):
        for tag in (None, 123, '', 'v', '1.97', 'v2.00', 'v1.97+other.5', 'v1.97+cx',
                    'v1.97+cx.0', '1.97+cx.1.dev', 'v1.97+cx.x', 'v1.97+cx.1junk'):
            with self.subTest(tag=tag):
                self.assertIsNone(parse_fork_version(tag))

    def test_pep440_order(self):
        versions = [Version('1.97'), parse_fork_version('1.97+cx.1'),
                    parse_fork_version('v1.97+cx.2'), parse_fork_version('v1.97+cx.10'),
                    parse_fork_version('1.97.1+cx.1'), parse_fork_version('1.98+cx.1'),
                    parse_fork_version('1.100+cx.1')]
        for before, after in zip(versions, versions[1:]):
            self.assertLess(before, after)

    def test_windows_version(self):
        self.assertEqual(windows_version(gyb.__version__), (1, 97, 0, 3))
        self.assertEqual(windows_version('1.97.3+cx.10'), (1, 97, 3, 10))
        for invalid in ('1.97+cx.bad', '1.97+cx.65536', '1.65536+cx.1'):
            with self.assertRaises(ValueError):
                windows_version(invalid)

    def test_short_version_is_offline(self):
        with patch.object(gyb, 'doGYBCheckForUpdates') as check, \
                patch('sys.stdout', new_callable=io.StringIO) as output, \
                self.assertRaises(SystemExit) as exit_status:
            gyb.main(['--short-version'])
        self.assertEqual(exit_status.exception.code, 0)
        self.assertEqual(output.getvalue(), gyb.__version__)
        check.assert_not_called()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name)
        self.cache = self.config / 'lastcheck.txt'
        self.start_patch(patch.object(gyb, 'options', SimpleNamespace(config_folder=tmp.name),
                                      create=True))
        self.request = self.start_patch(patch.object(gyb, '_createHttpObj')).return_value.request
        self.sleep = self.start_patch(patch.object(gyb.time, 'sleep'))
        self.browser = self.start_patch(patch.object(gyb.webbrowser, 'open'))
        self.stdout = self.start_patch(patch('sys.stdout', new_callable=io.StringIO))
        self.stderr = self.start_patch(patch('sys.stderr', new_callable=io.StringIO))

    def start_patch(self, replacement):
        self.addCleanup(replacement.stop)
        return replacement.start()

    def respond(self, data, status=200):
        self.request.return_value = (SimpleNamespace(status=status), json.dumps(data).encode())

    def test_highest_stable_fork_release_and_weekly_cache(self):
        self.respond([{'tag_name': 'v2.0'}, {'tag_name': 'v2.1+cx.1', 'draft': True},
                      {'tag_name': 'v2.0+cx.1', 'prerelease': True},
                      {'tag_name': 'v1.97+cx.2'},
                      {'tag_name': 'v1.97+cx.10', 'body_text': 'Fork notes'},
                      {'tag_name': 'v1.97+cx.3'}])
        with patch.object(gyb, '__version__', '1.97+cx.2'):
            gyb.doGYBCheckForUpdates()
            gyb.doGYBCheckForUpdates()
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args[0][:2], (
            'https://api.github.com/repos/clementx2006/got-your-back/releases?per_page=100', 'GET'))
        self.assertIn('Latest: 1.97+cx.10', self.stdout.getvalue())
        self.assertIn('Fork notes', self.stderr.getvalue())
        self.sleep.assert_called_once_with(15)

    def test_no_downgrade_or_cross_channel_update(self):
        self.respond([None, {}, {'tag_name': 'v1.97+cx.2'}, {'tag_name': 'v1.97+cx.10'},
                      {'tag_name': 'v1.98'}, {'tag_name': 'v1.99+other.1'},
                      {'tag_name': 'v2.00+cx.1',
                       'html_url': 'https://github.com/GAM-team/got-your-back/releases/tag/v2.00+cx.1'}])
        with patch.object(gyb, '__version__', '1.97+cx.10'):
            gyb.doGYBCheckForUpdates()
        self.assertTrue(self.cache.is_file())
        self.assertEqual(self.stdout.getvalue(), '')
        self.sleep.assert_not_called()

    def test_new_base_resets_revision_and_opens_fork(self):
        url = 'https://github.com/clementx2006/got-your-back/releases/tag/v1.98+cx.1'
        self.respond([{'tag_name': 'v1.98+cx.1', 'html_url': url.replace('+', '%2B'),
                       'body_text': None}])
        self.sleep.side_effect = KeyboardInterrupt
        with patch.object(gyb, '__version__', '1.97+cx.10'), self.assertRaises(SystemExit):
            gyb.doGYBCheckForUpdates()
        self.browser.assert_called_once_with(url)

    def test_opt_out_and_forced_prerelease(self):
        (self.config / 'noupdatecheck.txt').touch()
        self.respond([{'tag_name': 'v1.98+cx.1', 'prerelease': True}])
        gyb.doGYBCheckForUpdates()
        self.request.assert_not_called()
        gyb.doGYBCheckForUpdates(forceCheck=True)
        self.assertIn('Latest: 1.98+cx.1', self.stdout.getvalue())

    def test_no_published_fork_releases(self):
        self.respond([])
        gyb.doGYBCheckForUpdates()
        self.sleep.assert_not_called()
        with self.assertRaises(SystemExit) as error:
            gyb.doGYBCheckForUpdates(forceCheck=True)
        self.assertEqual(error.exception.code, 4)

    def test_bad_response_or_network_error_does_not_block_startup(self):
        self.respond({'message': 'rate limited'}, 403)
        gyb.doGYBCheckForUpdates()
        self.request.return_value = (SimpleNamespace(status=200), b'not json')
        gyb.doGYBCheckForUpdates()
        self.request.side_effect = TimeoutError
        gyb.doGYBCheckForUpdates()
        self.assertFalse(self.cache.exists())
        self.sleep.assert_not_called()
