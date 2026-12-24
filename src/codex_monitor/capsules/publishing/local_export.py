"""Use the existing redaction pipeline with a local-only, versioned destination."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from . import archive_store as store, base, legacy
from .verified_transcripts import VerifiedTranscripts, rules_digest


def local_sources(source):
    if not source.is_dir() or source.resolve() != source:
        raise store.ArchiveError("Missing or linked source directory")
    sources = sorted(source.rglob("*.jsonl"))
    if not sources or any(not p.is_file() or p.resolve() != p for p in sources):
        raise store.ArchiveError("No readable regular session files")
    return sources


def usage(db, view, state, sources, quota):
    from . import implementation

    cache = state / "local-export"
    store.private_dir(cache)
    archive_id = db.execute("SELECT id FROM archive_id").fetchone()[0]
    verified = VerifiedTranscripts(view, base.SOURCE_SCAN_GENERATION + ":" + rules_digest() + ":" + archive_id)
    generation = verified.snapshot_generation()
    snapshot = legacy._source_snapshot(sources)
    if snapshot is None:
        raise store.ArchiveError("Inputs unavailable")
    dirty = list(store.scan(db, view, "usage"))
    if not dirty and (
        legacy._source_snapshot_matches(cache, generation, snapshot) or
        legacy._source_snapshot_can_advance_without_rescan(cache, generation, snapshot)
    ):
        legacy._write_source_snapshot(cache, generation, snapshot)
        return {"status": "noop_unchanged_sources"}
    cycles = []
    chats = {}
    with base.connect_state(state) as connection:
        for path in sources:
            parsed, events = implementation.parse_session(path, connection, transcripts=verified)
            cycles.extend(parsed)
            if parsed:
                chats[int(parsed[0]["metrics"]["chat_id"])] = events
        legacy.dedupe_cycle_keys(cycles)
        for cycle in cycles:
            meta = cycle["metrics"]
            store.safe_id(meta["cycle_key"])
            if meta.get("prompt_id"):
                store.safe_id(meta["prompt_id"])
        if not cycles and db.execute("SELECT 1 FROM current_files WHERE path LIKE 'chats/%'").fetchone():
            raise store.ArchiveError("Empty scan with a nonempty archive")
        base.mark_export_required()
        implementation.export_repo(view, cycles, chats, quota)
        verified.confirm(connection)
        # Existing mappings and provenance stay in publisher.sqlite. Historical
        # published_commit and telegram_sent receipts are never synthesized here.
        connection.commit()
        changed = store.capture(db, view, "usage", cycles)
    legacy._write_source_snapshot(cache, verified.snapshot_generation(), snapshot)
    return {"status": "local", "cycles": len(cycles), "files": changed,
            "transcripts_checked": verified.parsed, "transcripts_reused": verified.reused}


def sessions(db, view, sources):
    from . import chat_dump

    # Check every existing path before reading manifests or following any directory.
    dirty = list(store.scan(db, view, "sessions"))
    records = 0
    for source in sources:
        result = chat_dump.append_rollout(view, source)
        records += result["records"]
    if not records and not dirty and (view / "index/native-sessions.jsonl").is_file():
        return {"status": "local", "records_written": 0, "files": 0}
    chat_dump.rebuild_index(view)
    return {"status": "local", "records_written": records,
            "files": store.capture(db, view, "sessions")}


def execute(args, producer):
    if getattr(args, "data_repo", None):
        raise store.ArchiveError("The Git data destination is retired")
    root = Path(args.archive_dir).expanduser().absolute()
    state = Path(args.state_dir).expanduser().absolute()
    reading = args.command in ("verify-archive", "restore-archive")
    if (args.command == "run" and root == store.DEFAULT_ROOT and
            (Path.home() / "projects/codex-usage/.git").exists() and
            not (root / store.DATABASE).exists()):
        raise store.ArchiveError("Import the existing private history first")
    if root == state or root in state.parents or state in root.parents:
        raise store.ArchiveError("Overlapping state and data roots")
    store.private_dir(state, create=not reading)
    lock = state / "publisher.lock"
    if os.path.lexists(lock):
        store.check_file(lock)
    for name in ("publisher.sqlite", "source-snapshot.json"):
        path = state / name
        if os.path.lexists(path):
            if name.endswith(".sqlite"):
                store.check_db(path)
            else:
                store.check_file(path)
    with legacy.ExclusiveLock(lock, wait_seconds=getattr(args, "wait_lock_seconds", 0.0)):
        with store.archive(root, readonly=reading) as db:
            view = root / "exports"
            if args.command == "import-history":
                count = store.import_history(db, root, args.source.expanduser().absolute())
                return {"status": "imported", "files": count}
            if args.command == "restore-archive":
                count = store.restore(db, args.destination.expanduser().absolute())
                return {"status": "restored", "files": count}
            initialized = db.execute("SELECT 1 FROM versions").fetchone()
            store.private_dir(view, create=not reading and not initialized)
            if args.command == "verify-archive":
                return {"status": "verified", "files": store.verify(db, view)}
            if args.command != "run":
                raise store.ArchiveError("Unknown command")
            sources = local_sources(Path(args.source_root).expanduser().absolute())
            if producer == "both":
                # Same discovery, lock and DB connection; each producer retains
                # its own transaction/receipt and exact parsing contract.
                usage_result = usage(db, view, state, sources, Path(args.quota_db).expanduser())
                session_result = sessions(db, view, sources)
                return {"status": "local", "usage": usage_result, "sessions": session_result}
            if producer == "usage":
                return usage(db, view, state, sources, Path(args.quota_db).expanduser())
            return sessions(db, view, sources)


def command(args, producer):
    previous = os.umask(0o077)
    try:
        print(json.dumps(execute(args, producer), sort_keys=True))
        return 0
    except BlockingIOError:
        print(json.dumps({"status": "locked"}))
        return 75
    except Exception as exc:
        # Never pass source text, identifiers, pathnames or remote output into journald.
        print(json.dumps({"status": "error", "category": type(exc).__name__}), file=sys.stderr)
        return 75
    finally:
        os.umask(previous)
