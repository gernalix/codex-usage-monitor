"""Private, versioned storage for derived exports. No publisher credentials or Git."""
from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import zlib

DATABASE = "private-archive.sqlite"
DEFAULT_ROOT = Path.home() / ".local/share/codex-usage"
ROOTS = {"chats", "index", "prompts", "metadata", "native-sessions"}
SCHEMA = """
CREATE TABLE versions (
    id INTEGER PRIMARY KEY,
    producer TEXT NOT NULL CHECK(producer IN ('import','usage','sessions')),
    timestamp INTEGER DEFAULT (unixepoch()) NOT NULL
);
CREATE TABLE objects (
    digest BLOB PRIMARY KEY, payload BLOB NOT NULL
) WITHOUT ROWID;
CREATE TABLE changes (
    version INTEGER REFERENCES versions(id), path TEXT NOT NULL,
    digest BLOB REFERENCES objects(digest), PRIMARY KEY(version,path)
) WITHOUT ROWID;
CREATE TABLE current_files (
    path TEXT PRIMARY KEY, digest BLOB NOT NULL REFERENCES objects(digest),
    stamp TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE local_cycles (
    cycle_key TEXT NOT NULL, chat_id INTEGER NOT NULL, prompt_id TEXT,
    version INTEGER NOT NULL REFERENCES versions(id), fingerprint TEXT NOT NULL,
    PRIMARY KEY (cycle_key,version)
) WITHOUT ROWID;
CREATE TABLE archive_id (id TEXT PRIMARY KEY);
INSERT INTO archive_id VALUES (hex(randomblob(16)));
PRAGMA application_id=1129271896;
PRAGMA user_version=1;
"""


class ArchiveError(RuntimeError):
    pass


def private_dir(path: Path, create=True):
    if path != path.resolve() or any(os.path.lexists(p / ".git") for p in (path, *path.parents)):
        raise ArchiveError("Storage must be a real path outside Git")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_owner(path.lstat(), directory=True)


def check_owner(info, *, directory=False):
    if info.st_uid != os.getuid():
        raise ArchiveError("Incorrect owner")
    if directory:
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
            raise ArchiveError("Expected a private directory")
    elif not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
        raise ArchiveError("Expected a private regular file")


def check_file(path: Path, *, new=False):
    if new:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    check_owner(path.lstat())


def check_db(path: Path):
    check_file(path)
    for suffix in ("-wal", "-shm", "-journal"):
        extra = Path(str(path) + suffix)
        if os.path.lexists(extra):
            check_file(extra)


def check_schema(db):
    if (db.execute("PRAGMA application_id").fetchone()[0] != 1129271896 or
            db.execute("PRAGMA user_version").fetchone()[0] != 1):
        raise ArchiveError("Unrecognized database. Back up before any migration")


@contextlib.contextmanager
def archive(root: Path, *, readonly=False):
    private_dir(root, create=not readonly)
    path = root / DATABASE
    initialize = not os.path.lexists(path) and not readonly
    if initialize:
        if os.path.lexists(root / "exports"):
            raise ArchiveError("Refusing to adopt an existing tree")
        check_file(path, new=True)
    check_db(path)
    mode = "ro" if readonly else "rw"
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if initialize:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "COMMIT;")
        check_schema(db)
        yield db


def safe_id(identifier):
    name = str(identifier)
    if (not name or name in (".", "..", ".git") or "/" in name or "\\" in name
            or any(ord(char) < 32 for char in name)):
        raise ArchiveError("Unsafe identifier")
    return name


def owned(name, producer):
    native = name.startswith("native-sessions/") or name == "index/native-sessions.jsonl"
    return producer == "import" or (producer == "sessions") == native


def walk(root, producer, *, historical=False):
    """Never follow a symlink, including directory links or non-regular leaves."""
    if root != root.resolve() or not root.is_dir():
        raise ArchiveError("Unsafe input root")
    pending = []
    for key in sorted(ROOTS):
        if key != "index" and not owned(key + "/", producer):
            continue
        path = root / key
        if os.path.lexists(path):
            pending.append((path, key))
    while pending:
        parent, prefix = pending.pop()
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ArchiveError("Invalid directory")
        if not historical:
            check_owner(info, directory=True)
        with os.scandir(parent) as entries:
            for entry in entries:
                name = prefix + "/" + safe_id(entry.name)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append((Path(entry.path), name))
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ArchiveError("Unexpected archive member")
                if not historical:
                    check_owner(info)
                if not name.endswith((".json", ".jsonl")):
                    raise ArchiveError("Unexpected file type")
                if owned(name, producer):
                    yield name, info


def stamp(info):
    return str((info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns))


def read(path, info):
    with open(path, "rb", opener=lambda n, f: os.open(n, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as src:
        if stamp(os.fstat(src.fileno())) != stamp(info):
            raise ArchiveError("File changed before reading")
        data = src.read()
        if stamp(os.fstat(src.fileno())) != stamp(info):
            raise ArchiveError("File changed during reading")
    return data


def write(path: Path, raw):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(raw)
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def save_object(db, data):
    digest = hashlib.sha256(data).digest()
    if not db.execute("SELECT 1 FROM objects WHERE digest=?", (digest,)).fetchone():
        db.execute("INSERT INTO objects VALUES (?,?)", (digest, zlib.compress(data, level=1)))
    return digest


def unpack(db, digest):
    row = db.execute("SELECT payload FROM objects WHERE digest=?", (digest,)).fetchone()
    if row is None:
        raise ArchiveError("Missing object")
    data = zlib.decompress(row[0])
    if hashlib.sha256(data).digest() != digest:
        raise ArchiveError("Archive content mismatch")
    return data


def record(db, path, digest, info, version):
    db.execute("INSERT INTO changes VALUES (?,?,?)", (version, path, digest))
    if digest is None:
        db.execute("DELETE FROM current_files WHERE path=?", (path,))
    else:
        db.execute("INSERT OR REPLACE INTO current_files VALUES (?,?,?)", (path, digest, stamp(info)))


def scan(db, root, producer):
    """Full path and stat check. Unchanged payloads need no hashing or decompression."""
    current = {name: (digest, value) for name, digest, value in db.execute(
        "SELECT path,digest,stamp FROM current_files") if owned(name, producer)}
    for path, info in walk(root, producer):
        cached = current.pop(path, None)
        if cached is None or cached[1] != stamp(info):
            yield path, info
    for path in current:
        yield path, None


def capture(db, root, producer, cycles=()):
    if producer not in ("usage", "sessions"):
        raise ArchiveError("Unexpected producer")
    with db:
        db.execute("BEGIN IMMEDIATE")
        changed = list(scan(db, root, producer))
        if not changed and not cycles:
            return 0
        version = db.execute("INSERT INTO versions(producer) VALUES (?)", (producer,)).lastrowid
        for path, info in changed:
            digest = save_object(db, read(root / path, info)) if info else None
            record(db, path, digest, info, version)
        for cycle in cycles:
            meta = cycle["metrics"]
            data = (meta["cycle_key"], meta["chat_id"], meta.get("prompt_id"), version, cycle["source_sha256"])
            db.execute("""INSERT INTO local_cycles SELECT ?,?,?,?,? WHERE NOT EXISTS (
                SELECT 1 FROM local_cycles WHERE cycle_key=? AND chat_id=? AND prompt_id IS ?
                AND fingerprint=? AND version=(SELECT max(version) FROM local_cycles WHERE cycle_key=?)
            )""", data + data[:3] + (data[4], data[0]))
    return len(changed)


def verify(db, tree, *, historical=False, deep=True):
    check_schema(db)
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or
            db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ArchiveError("Invalid database")
    if deep:
        for digest, in db.execute("SELECT digest FROM objects"):
            unpack(db, digest)
    expected = dict(db.execute("SELECT path,digest FROM current_files"))
    total = len(expected)
    for path, info in walk(tree, "import", historical=historical):
        if expected.pop(path, None) != hashlib.sha256(read(tree / path, info)).digest():
            raise ArchiveError("File comparison failed")
    if expected or not total:
        raise ArchiveError("Missing files")
    return total


def restore(db, destination):
    """Restore to an empty, private directory. Never overwrite the source."""
    private_dir(destination)
    if any(destination.iterdir()):
        raise ArchiveError("Destination is not empty")
    for path, digest in db.execute("SELECT path,digest FROM current_files"):
        parts = path.split("/")
        if parts[0] not in ROOTS or not path.endswith((".json", ".jsonl")):
            raise ArchiveError("Unexpected path")
        write(destination.joinpath(*map(safe_id, parts)), unpack(db, digest))
    return verify(db, destination, deep=False)


def import_history(db, root, source):
    """One offline import. The former private checkout remains untouched."""
    if db.execute("SELECT 1 FROM versions").fetchone() or os.path.lexists(root / "exports"):
        raise ArchiveError("An archive already exists")
    if source == root or root in source.parents or source in root.parents:
        raise ArchiveError("Overlapping directories")
    target = root / "exports"
    backups = root / "backups"
    private_dir(backups)
    backup = backups / "initial.sqlite"
    if os.path.lexists(backup):
        raise ArchiveError("Preserve and review the previous backup")
    with tempfile.TemporaryDirectory(dir=root) as work:
        staging = Path(work) / "snapshot"
        private_dir(staging)
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("INSERT INTO versions(producer) VALUES ('import')").lastrowid
            count = 0
            for path, info in walk(source, "import", historical=True):
                data = read(source / path, info)
                write(staging / path, data)
                record(db, path, save_object(db, data), (staging / path).lstat(), version)
                count += 1
            if count == 0:
                raise ArchiveError("No previous exports")
            verify(db, source, historical=True)
        check_file(backup, new=True)
        with contextlib.closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
            verify(copy, staging)
        staging.rename(target)
    return count
