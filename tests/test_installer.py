"""Offline macOS installer tests. Only synthetic files enter the test home."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

INSTALLER = Path(__file__).resolve().parents[1] / 'install-gyb.sh'
REPO = 'clementx2006/got-your-back'
VERSION = '1.97+cx.1'
ARCHIVE = f'gyb-{VERSION}-macos-aarch64.tar.xz'


def script(path, code):
    path.write_text('#!/bin/sh\nset -eu\n' + code)
    path.chmod(0o755)


def release(version, **flags):
    name = f'gyb-{version}-macos-aarch64.tar.xz'
    url = f'https://github.com/{REPO}/releases/download/v{version}/'
    assets = [{'name': f, 'browser_download_url': (url + f).replace('+', '%2B')}
              for f in (name, name + '.sha256')]
    return dict(tag_name='v' + version, assets=assets, **flags)


@unittest.skipUnless(sys.platform == 'darwin' and os.uname().machine == 'arm64',
                     'Installer targets Apple Silicon')
class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='GYB test ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.parent = self.home / "Mac's tools & utilities"
        self.app = self.parent / 'gyb'
        self.downloads = self.home / 'mock release'
        self.downloads.mkdir()
        self.archive = self.downloads / ARCHIVE
        self.checksum = self.downloads / (ARCHIVE + '.sha256')
        self.metadata = self.downloads / 'release.json'
        self.metadata.write_text(json.dumps(release(VERSION)))
        self.bundle()
        tools = self.home / 'mock commands'
        tools.mkdir()
        (tools / 'python3').symlink_to(sys.executable)
        self.env = dict(HOME=str(self.home), PATH=f'{tools}:/usr/bin:/bin',
                        RELEASE=str(self.downloads), TARGET=str(self.app))
        script(tools / 'curl', r'''
while [ "$1" != -o ]; do shift; done
printf '%s\n' "$3" >> "$HOME/requests"
case "$3" in
  https://api.github.com/repos/clementx2006/got-your-back/releases*) file=release.json ;;
  https://github.com/clementx2006/got-your-back/releases/download/*)
      file=$(basename "$3" | sed 's/%2B/+/g') ;;
  *) exit 91 ;;
esac
cp "$RELEASE/$file" "$2"
''')
        script(tools / 'tar', 'touch "$HOME/extracted"\nexec /usr/bin/tar "$@"\n')
        # Synthetic executables are shell scripts. Exercise the architecture gate separately.
        script(tools / 'lipo', '[ "$1" = -verify_arch ] && [ "$2" = arm64 ] && [ -f "$3" ]\n')
        self.tools = tools

    def bundle(self, version=VERSION, extra=None, executable=True):
        program = f'''#!/bin/sh
[ "$#" = 1 ] && [ "$1" = --short-version ] || exit 9
[ -f "$(dirname "$0")/lib/runtime" ] || exit 10
printf '%s\\n' "$0" >> "$HOME/probes"
if [ "$0" = "$TARGET/gyb" ]; then
    case "$FAIL_INSTALLED" in
        error) exit 17 ;;
        wrong) echo 1.97; exit 0 ;;
        interrupt) kill -TERM "$PPID" ;;
    esac
fi
echo "{version}"
'''
        files = {'gyb/gyb': program, 'gyb/lib/runtime': 'new library', 'gyb/LICENSE': 'new license'}
        files.update(extra or {})
        with tarfile.open(self.archive, 'w:xz') as bundle:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data.encode())
                entry.mode = 0o755 if executable and name == 'gyb/gyb' else 0o644
                bundle.addfile(entry, io.BytesIO(data.encode()))
        self.write_checksum()

    def write_checksum(self):
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.checksum.write_text(f'{digest}  {self.archive.name}\n')

    def existing_install(self):
        (self.app / 'lib').mkdir(parents=True)
        (self.app / 'lib/old').write_text('old library')
        (self.app / 'LICENSE').write_text('old license')
        script(self.app / 'gyb', 'echo 1.97\n')
        for name in ('client_secrets.json', 'oauth2service.json', 'person@example.invalid.cfg',
                     'extra-args.txt', 'nobrowser.txt', 'noupdatecheck.txt', '.custom',
                     'GYB-GMail-Backup-sample/nested/1.eml', 'backup data/msg-db.sqlite'):
            path = self.app / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('synthetic ' + name)
            path.chmod(0o600)

    def snapshot(self, user_only=False):
        return {p.relative_to(self.app): (p.read_bytes(), p.stat().st_mode, p.stat().st_ino)
                for p in self.app.rglob('*') if p.is_file() and
                (not user_only or p.relative_to(self.app).parts[0] not in ('lib', 'gyb', 'LICENSE'))}

    def invoke(self, *args, success=False):
        result = subprocess.run(['/bin/zsh', '-f', str(INSTALLER), '-d', str(self.parent), *args],
                                cwd=self.home, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result)
        self.assertFalse(list(self.parent.glob('.gyb-*')), result)
        return result

    def test_fresh_pinned_install_in_zsh(self):
        self.invoke('-v', 'v' + VERSION, success=True)
        self.assertIn('/releases/tags/v' + VERSION, (self.home / 'requests').read_text())
        probes = (self.home / 'probes').read_text().splitlines()
        self.assertEqual(len(probes), 2)
        self.assertIn('.gyb-install-', probes[0])
        self.assertEqual(probes[1], str(self.app / 'gyb'))
        self.assertFalse((self.home / '.zshrc').exists())

    def test_upgrade_keeps_user_files_in_place(self):
        self.existing_install()
        before = self.snapshot(user_only=True)
        self.invoke('-l', '-p', 'false', '-v', VERSION, success=True)
        self.assertEqual(self.snapshot(user_only=True), before)
        self.assertFalse((self.app / 'lib/old').exists())
        self.assertEqual((self.app / 'lib/runtime').read_text(), 'new library')
        self.assertEqual((self.app / 'LICENSE').read_text(), 'new license')

    def test_latest_stable_fork_revision(self):
        self.metadata.write_text(json.dumps([release('2.0'), release('1.97+cx.2'),
                                             release('1.97+cx.10'), release('3.0+cx.1', draft=True),
                                             release('2.0+cx.1', prerelease=True)]))
        self.archive = self.downloads / ARCHIVE.replace('cx.1', 'cx.10')
        self.checksum = self.downloads / (self.archive.name + '.sha256')
        self.bundle('1.97+cx.10')
        self.invoke(success=True)
        self.assertIn('cx.10-macos', (self.home / 'requests').read_text())

    def test_missing_checksum_asset_or_download(self):
        self.existing_install()
        before = self.snapshot()
        data = release(VERSION)
        data['assets'].pop()
        self.metadata.write_text(json.dumps(data))
        self.invoke()
        self.metadata.write_text(json.dumps(release(VERSION)))
        self.checksum.unlink()
        self.invoke()
        self.assertFalse((self.home / 'extracted').exists())
        self.assertEqual(self.snapshot(), before)

    def test_bad_checksums_never_extract(self):
        valid = self.checksum.read_text()
        for text in ('', '0' * 64 + '  ' + ARCHIVE, 'xyz  ' + ARCHIVE, valid + valid,
                     valid.replace(ARCHIVE, 'other.tar.xz'), valid[:64], valid[1:]):
            with self.subTest(text=text):
                self.checksum.write_text(text)
                self.invoke()
                self.assertFalse((self.home / 'extracted').exists())
                self.assertFalse(self.app.exists())

    def test_reject_unrelated_release_and_asset(self):
        data = release(VERSION)
        data['assets'][1]['browser_download_url'] = 'https://example.invalid/checksum'
        for response in (data, release('1.97'), release('1.98+cx.1'), release(VERSION, draft=True)):
            self.metadata.write_text(json.dumps(response))
            self.invoke('-v', VERSION)
        self.assertFalse((self.home / 'extracted').exists())

    def test_download_and_extraction_errors_keep_old_install(self):
        self.existing_install()
        before = self.snapshot()
        self.archive.unlink()
        self.invoke()
        self.assertFalse((self.home / 'extracted').exists())
        self.archive.write_bytes(b'bad xz')
        self.write_checksum()
        self.invoke()
        self.assertTrue((self.home / 'extracted').exists())
        self.assertEqual(self.snapshot(), before)

    def test_invalid_staged_app_keeps_old_install(self):
        self.existing_install()
        before = self.snapshot()
        for kwargs in (dict(version='1.97'), dict(executable=False),
                       dict(extra={'gyb/client_secrets.json': 'unexpected'})):
            self.bundle(**kwargs)
            self.invoke()
            self.assertEqual(self.snapshot(), before)
        self.bundle()
        script(self.tools / 'lipo', 'exit 1\n')
        self.invoke()
        self.assertEqual(self.snapshot(), before)

    def test_final_probe_failure_rolls_back_all_bundle_entries(self):
        self.existing_install()
        before = self.snapshot()
        for reason in ('wrong', 'error'):
            self.env['FAIL_INSTALLED'] = reason
            self.invoke()
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(subprocess.check_output([self.app / 'gyb']), b'1.97\n')
        self.assertEqual((self.home / 'probes').read_text().count(str(self.app / 'gyb')), 2)

    def test_final_probe_failure_removes_failed_fresh_install(self):
        self.env['FAIL_INSTALLED'] = 'wrong'
        self.invoke()
        self.assertFalse(self.app.exists())

    def test_interrupted_upgrade_restores_old_install_and_cleans_up(self):
        self.existing_install()
        before = self.snapshot()
        self.env['FAIL_INSTALLED'] = 'interrupt'
        result = self.invoke()
        self.assertIn('interrupted', result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_unrelated_directory_and_symlink_are_not_overwritten(self):
        (self.app / 'lib').mkdir(parents=True)
        data = self.app / 'lib' / 'custom'
        data.write_text('keep')
        self.invoke()
        self.assertEqual(data.read_text(), 'keep')
        (self.app / 'gyb').symlink_to(data)
        self.invoke()
        self.assertTrue((self.app / 'gyb').is_symlink())
        self.assertEqual(data.read_text(), 'keep')

    def test_manual_install_checks_version_and_hash_without_download(self):
        self.invoke('--archive', self.archive, '-v', '1.97+cx.2')
        self.invoke('--archive', self.archive, success=True)
        before = self.snapshot()
        self.archive.write_bytes(b'corrupt')
        self.invoke('--archive', self.archive)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.home / 'requests').exists())
