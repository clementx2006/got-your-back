#!/bin/sh
# Standalone installer. No GYB imports, account setup or shell profile edits.
exec python3 -I - "$@" <<'PY'
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

REPO = 'clementx2006/got-your-back'
VERSION = r'([0-9]+)\.([0-9]+)(?:\.([0-9]+))?\+cx\.([1-9][0-9]*)'
SUFFIX = '-macos-aarch64.tar.xz'
# Everything else beside the executable belongs to the user.
BUNDLE = ('lib', 'LICENSE', 'README.md', 'CHANGELOG.md', 'requirements.txt',
          'requirements-macos-arm64.txt', 'gyb')


def download(url, output):
    subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--proto-redir',
                    '=https', '-o', str(output), url], check=True)


def fetch_release(work, requested):
    api = f'https://api.github.com/repos/{REPO}/releases'
    url = api + ('?per_page=100' if requested == 'latest' else '/tags/v' + requested)
    download(url, work / 'release.json')
    data = json.loads((work / 'release.json').read_bytes())
    candidates = {}
    for release in data if isinstance(data, list) else [data]:
        if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
            continue
        tag = release.get('tag_name')
        match = re.fullmatch('v' + VERSION, tag) if isinstance(tag, str) else None
        if match and requested in ('latest', tag[1:]):
            # Numeric X.Y[.Z]+cx.N tags sort in PEP 440 order without third-party packages.
            candidates[tuple(map(int, match.groups('0')))] = release
    if not candidates:
        raise ValueError('No matching stable GYB fork release')
    release = candidates[max(candidates)]
    tag = release['tag_name']
    name = 'gyb-' + tag[1:] + SUFFIX
    assets = release.get('assets')
    if not isinstance(assets, list):
        raise ValueError('Missing release assets')
    for filename in (name + '.sha256', name):
        expected = f'https://github.com/{REPO}/releases/download/{tag}/{filename}'
        urls = [asset.get('browser_download_url') for asset in assets
                if isinstance(asset, dict) and asset.get('name') == filename]
        if len(urls) != 1 or not isinstance(urls[0], str) or urls[0].replace('%2B', '+') != expected:
            raise ValueError('Missing or invalid fork asset ' + filename)
        download(urls[0], work / filename)
    return work / name, tag[1:]


def verify_archive(archive):
    # Accept one shasum record naming exactly this archive, never a list of paths.
    checksum = archive.with_name(archive.name + '.sha256').read_text(encoding='ascii')
    match = re.fullmatch(r'([0-9a-fA-F]{64}) [ *]' + re.escape(archive.name) + r'\n?', checksum)
    if not match:
        raise ValueError('Malformed SHA-256 checksum for ' + archive.name)
    digest = hashlib.sha256()
    with archive.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != match[1].lower():
        raise ValueError('SHA-256 mismatch for ' + archive.name)


def check_version(app, version):
    exe = app / 'gyb'
    if not exe.is_file() or exe.is_symlink() or not os.access(exe, os.X_OK):
        raise ValueError(f'Missing or invalid executable at {exe}')
    result = subprocess.run([str(exe), '--short-version'], check=True, timeout=30,
                            stdout=subprocess.PIPE, text=True)
    if result.stdout.rstrip('\n') != version:
        raise ValueError(f'Expected {version} from {exe}, got {result.stdout!r}')


def stage(work, archive, version):
    verify_archive(archive)
    unpack = work / 'unpack'
    unpack.mkdir()
    subprocess.run(['tar', '-xJf', str(archive), '-C', str(unpack)], check=True)
    app = unpack / 'gyb'
    if app.is_symlink() or not app.is_dir() or not (app / 'lib').is_dir():
        raise ValueError('Expected a gyb/ application with a bundled lib/ directory')
    for item in app.iterdir():
        if item.name not in BUNDLE or item.is_symlink() or (item.name != 'lib' and not item.is_file()):
            raise ValueError('Unexpected application entry ' + item.name)
    # PyInstaller uses relative symlinks within its bundled Python framework.
    lib = app / 'lib'
    for item in lib.rglob('*'):
        if item.is_symlink() and (item.readlink().is_absolute() or
                                  not item.resolve(strict=True).is_relative_to(lib)):
            raise ValueError('Invalid library symlink ' + str(item))
    subprocess.run(['lipo', '-verify_arch', 'arm64', str(app / 'gyb')], check=True)
    check_version(app, version)
    return app


def install(app, target, version):
    if target.is_symlink():
        raise ValueError(f'Refusing to replace a symlink at {target}')
    if not target.exists():
        app.rename(target)
        try:
            check_version(target, version)
        except BaseException:
            target.rename(app)
            raise
        return

    # Rename only known bundle entries on the same volume. Never copy the user's
    # configuration, credentials or mailbox tree into a temporary directory.
    names = [name for name in BUNDLE if (app / name).exists()]
    if not target.is_dir():
        raise ValueError(f'Expected an installation directory at {target}')
    if not (target / 'gyb').is_file() and any((target / name).exists() for name in names):
        raise ValueError(f'Refusing to overwrite an unrelated installation at {target}')
    for name in names:
        live = target / name
        expected_type = live.is_dir() if name == 'lib' else live.is_file()
        if live.is_symlink() or (live.exists() and not expected_type):
            raise ValueError(f'Unexpected installation entry at {live}')
    previous = target.parent / '.gyb-previous'
    # Keep rollback files outside automatic cleanup in case recovery itself fails.
    previous.mkdir(mode=0o700)
    try:
        for name in names:
            live = target / name
            if live.exists():
                live.rename(previous / name)
            (app / name).rename(live)
        check_version(target, version)
    except BaseException:
        for name in reversed(names):
            if not (app / name).exists():
                (target / name).rename(app / name)
            if (previous / name).exists():
                (previous / name).rename(target / name)
        previous.rmdir()
        raise
    shutil.rmtree(previous)


def main():
    parser = argparse.ArgumentParser(prog='install-gyb.sh', description='Install GYB for Apple Silicon')
    parser.add_argument('-d', type=Path, default=Path.home() / 'bin', help='parent of gyb/ (default ~/bin)')
    parser.add_argument('-v', default='latest', help='stable fork version, e.g. 1.97+cx.2 (default latest)')
    parser.add_argument('-l', action='store_true', help='upgrade without setup (all installs skip setup)')
    parser.add_argument('-p', choices=['false'], help=argparse.SUPPRESS)
    parser.add_argument('--archive', type=Path, help='local archive with adjacent .sha256 file')
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        parser.error('Python 3.9 or newer is required')
    if sys.platform != 'darwin' or os.uname().machine != 'arm64':
        parser.error('This release requires native macOS on Apple Silicon')
    requested = args.v.removeprefix('v')
    if args.v != 'latest' and not re.fullmatch(VERSION, requested):
        parser.error('Expected latest or a fork version such as 1.97+cx.2')

    parent = args.d.expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / 'gyb'
    with tempfile.TemporaryDirectory(prefix='.gyb-install-', dir=parent) as tmp:
        work = Path(tmp)
        if args.archive:
            name = args.archive.name
            version = name.removeprefix('gyb-').removesuffix(SUFFIX)
            if (not re.fullmatch(VERSION, version) or name != 'gyb-' + version + SUFFIX
                    or requested not in ('latest', version)):
                parser.error('Archive name does not match the requested macOS fork version')
            # Verify and extract the same private copy, even if the original changes.
            archive = work / name
            shutil.copyfile(args.archive, archive)
            shutil.copyfile(str(args.archive) + '.sha256', str(archive) + '.sha256')
        else:
            archive, version = fetch_release(work, requested)
        app = stage(work, archive, version)
        install(app, target, version)
    print(f'Installed GYB {version} at {target / "gyb"}')


def interrupted(signum, frame):
    raise KeyboardInterrupt


signal.signal(signal.SIGHUP, interrupted)
signal.signal(signal.SIGTERM, interrupted)
try:
    main()
except KeyboardInterrupt:
    sys.exit('Installation interrupted')
except (OSError, ValueError, subprocess.SubprocessError) as error:
    sys.exit(f'Installation failed: {error}')
PY
