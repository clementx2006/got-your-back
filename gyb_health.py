"""Offline inspection and snapshots of a local GYB backup."""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat


SNAPSHOTS = 'db-snapshots'
SNAPSHOT_NAME = re.compile(r'gyb-([0-9]{8}T[0-9]{6}\.[0-9]{6}Z)-[0-9a-f]{16}\.sqlite')
TIMESTAMP = '%Y%m%dT%H%M%S.%fZ'


class CorruptDatabase(ValueError):
    pass


def check_database(conn, version):
    result = conn.execute('PRAGMA integrity_check').fetchone()
    if result is None:
        raise OSError('No SQLite integrity check result')
    if result != ('ok',):
        raise CorruptDatabase(result[0])
    check_schema(conn, version)


def check_schema(conn, version):
    if conn.execute("SELECT value FROM settings WHERE name='db_version'").fetchone() != (version,):
        raise ValueError('Unsupported backup database version')
    conn.execute('SELECT message_num, message_filename FROM messages LIMIT 0')


def backup_path(folder):
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise ValueError('Unsafe backup folder')
    db = folder / 'msg-db.sqlite'
    if not stat.S_ISREG(db.lstat().st_mode):
        raise ValueError('Unsafe backup database path')
    return db


@contextmanager
def backup_connection(folder, *, snapshot=False):
    """Never create a source database or silently discard committed WAL pages."""
    db = backup_path(folder)
    sidecars = {}
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            info = db.with_name(db.name + suffix).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Unsafe SQLite sidecar {suffix}')
        sidecars[suffix] = info.st_size

    with db.open('rb') as source:
        header = source.read(20)
    if not header:
        raise CorruptDatabase('Empty backup database')
    uri = db.as_uri() + '?mode=ro'
    # Even a read-only SQLite connection can create WAL sidecars. Health
    # checks require an idle WAL database. The backup API can read a live WAL.
    if sidecars.get('-wal'):
        if not snapshot:
            raise OSError('Nonempty SQLite WAL. Stop other jobs and retry. Preserve all SQLite files.')
    elif header[18:20] == b'\x02\x02':
        if sidecars.get('-journal'):
            raise OSError('Cannot safely ignore a rollback journal. Preserve all SQLite files.')
        uri += '&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        if not conn.in_transaction:
            conn.execute('BEGIN')
        yield conn


@contextmanager
def open_directory(folder, relative):
    """Open each component without following links, including during traversal."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(folder, flags)
    try:
        for part in relative.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def message_size(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError('Unsafe message file')
    # stat alone can succeed on an unreadable message.
    file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        opened = os.fstat(file_fd)
        if not os.path.samestat(info, opened):
            raise OSError('Message file changed')
        return opened.st_size
    finally:
        os.close(file_fd)


class PathIssues:
    """Count all occurrences and keep a small, single-line sample for cron logs."""

    def __init__(self):
        self.count = 0
        self.paths = []

    def add(self, path):
        self.count += 1
        if len(self.paths) < 5:
            text = repr(str(path))
            self.paths.append(text if len(text) <= 160 else text[:78] + '...' + text[-78:])

    def report(self, label):
        print(f'{label}: {self.count}')
        for path in self.paths:
            print(f'  {path}')
        if self.count > len(self.paths):
            print(f'  {self.count - len(self.paths)} more')


def scan_folder(folder, excluded):
    # Avoid walking an unrelated directory if the backup path is wrong.
    backup_path(folder)
    # Keep one entry per path. Files start as untracked until matched to a row.
    indexed = defaultdict(dict)
    scan_errors = PathIssues()
    directories = [Path('.')]
    while directories:
        parent = directories.pop()
        try:
            with open_directory(folder, parent) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    if not parent.parts and entry.name in excluded:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(parent / entry.name)
                    elif entry.name.lower().endswith('.eml') and entry.is_file(follow_symlinks=False):
                        indexed[parent][entry.name] = False
        except OSError:
            scan_errors.add(parent)
    return indexed, scan_errors


def check_files(folder, filenames, excluded, indexed, scan_errors):
    inaccessible = PathIssues()
    missing = PathIssues()
    empty = PathIssues()
    untracked = PathIssues()
    for name in filenames:
        if not isinstance(name, str) or '\0' in name or '\\' in name:
            inaccessible.add(name)
            continue
        path = Path(name)
        if (path.anchor or '..' in path.parts or path.suffix.lower() != '.eml'
                or path.parts[0] in excluded):
            inaccessible.add(name)
            continue
        indexed[path.parent][path.name] = True

    for parent, entries in indexed.items():
        names = []
        for name, recorded in entries.items():
            if recorded:
                names.append(name)
            else:
                untracked.add(parent / name)
        if not names:
            continue
        try:
            with open_directory(folder, parent) as fd:
                for name in names:
                    try:
                        if not message_size(fd, name):
                            empty.add(parent / name)
                    except FileNotFoundError:
                        missing.add(parent / name)
                    except OSError:
                        inaccessible.add(parent / name)
        except FileNotFoundError:
            for name in names:
                missing.add(parent / name)
        except OSError:
            for name in names:
                inaccessible.add(parent / name)

    print('Current files (no content verification)')
    missing.report('Missing message files')
    empty.report('Empty message files')
    untracked.report('Untracked message files')
    inaccessible.report('Inaccessible or unsafe message files')
    scan_errors.report('Directory scan errors')
    problems = bool(missing.count or empty.count or untracked.count)
    return problems, bool(inaccessible.count or scan_errors.count)


def snapshot_name():
    stamp = datetime.now(timezone.utc).strftime(TIMESTAMP)
    return f'gyb-{stamp}-{secrets.token_hex(8)}.sqlite'


def write_snapshot(source, path, version):
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as target:
        source.backup(target)
    # Reopen the finished file on its own, without replaying any sidecar.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as copy:
        check_database(copy, version)


def publish_snapshot(source, directory, fd, version):
    temp = f'.gyb-{secrets.token_hex(16)}.tmp'
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    file_fd = os.open(temp, flags, 0o600, dir_fd=fd)
    try:
        write_snapshot(source, directory / temp, version)
        os.fsync(file_fd)
        info = os.fstat(file_fd)
        if info.st_nlink != 1 or not os.path.samestat(info, os.stat(temp, dir_fd=fd, follow_symlinks=False)):
            raise OSError('Temporary snapshot changed')
        # A same-directory hard link publishes atomically without replacing
        # any existing entry, even if another job picked the same name.
        for _ in range(10):
            name = snapshot_name()
            try:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                return name, info
            except FileExistsError:
                continue
        raise FileExistsError('Could not allocate a unique snapshot name')
    finally:
        try:
            if os.path.samestat(os.fstat(file_fd), os.stat(temp, dir_fd=fd, follow_symlinks=False)):
                os.unlink(temp, dir_fd=fd)
        finally:
            os.close(file_fd)


def prune_snapshots(directory, fd, latest, keep, version):
    previous = []
    for name in os.listdir(fd):
        match = SNAPSHOT_NAME.fullmatch(name)
        if not match or name == latest:
            continue
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            continue
        try:
            datetime.strptime(match[1], TIMESTAMP)
            uri = (directory / name).as_uri() + '?mode=ro&immutable=1'
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                check_schema(conn, version)
        except (ValueError, sqlite3.DatabaseError):
            # Leave unrelated files and unreadable copies alone.
            continue
        previous.append((name, info))

    removed = 0
    # Always retain this run's validated copy, even if the clock moved back.
    for name, info in sorted(previous, reverse=True)[keep - 1:]:
        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not os.path.samestat(info, current) or current.st_ctime_ns != info.st_ctime_ns:
            raise OSError(f'Snapshot changed during retention: {name}')
        os.unlink(name, dir_fd=fd)
        removed += 1
    print(f'Retention: kept {1 + len(previous) - removed}, pruned {removed} (limit {keep})')


def snapshot_db(folder, keep, version):
    import fcntl

    folder = Path(folder).absolute()
    directory = folder / SNAPSHOTS
    with backup_connection(folder, snapshot=True) as source:
        check_schema(source, version)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass  # open_directory refuses symlinks and non-directories.
        with open_directory(folder, Path(SNAPSHOTS)) as fd:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ValueError(f'Unsafe snapshot directory: {directory}')
            # Overlapping jobs must never prune each other's new copies.
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise OSError('Another snapshot job is running') from exc
            latest, published = publish_snapshot(source, directory, fd, version)
            print(f'Database snapshot: {directory / latest}')
            os.fsync(fd)
            if not os.path.samestat(info, directory.lstat()):
                raise OSError('Snapshot directory changed')
            current = os.stat(latest, dir_fd=fd, follow_symlinks=False)
            if not os.path.samestat(published, current) or current.st_size != published.st_size:
                raise OSError('Published snapshot changed')
            try:
                prune_snapshots(directory, fd, latest, keep, version)
            except OSError as exc:
                raise OSError(f'Retention incomplete: {exc}') from exc
