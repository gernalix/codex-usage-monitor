from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from codex_monitor.capsules.publishing import (
    archive_store as store, base, chat_dump, implementation, legacy, push_retry,
)
from tests.test_usage_publisher import session_rows, write_jsonl


class PrivateExports(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.archive = self.root / "archive"
        self.exports = self.archive / "exports"
        self.state = self.root / "state"
        self.input = self.root / "input"
        self.input.mkdir()
        self.rollout = self.input / "demo.jsonl"
        write_jsonl(self.rollout, session_rows("sample-session"))
        self.opts = ["--source-root", str(self.input), "--archive-dir", str(self.archive),
                     "--state-dir", str(self.state)]
        for obj, func in ((base, "assert_private_repo"), (legacy, "assert_private_repo"),
                          (legacy, "ensure_repo"), (base, "ensure_repo"), (push_retry, "pending"),
                          (push_retry, "push"), (base, "send_batch_telegram"),
                          (base, "record_git_completion_guard")):
            guard = patch.object(obj, func, side_effect=AssertionError("unexpected external action"))
            guard.start()
            self.addCleanup(guard.stop)

    def invoke(self, entry, *args, status=0):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            code = entry(self.opts + list(args))
        self.assertEqual(code, status, stream.getvalue())
        return json.loads(stream.getvalue())

    def usage(self, *args, status=0):
        return self.invoke(implementation.main, "--quota-db", str(self.root / "missing.db"),
                           *args, status=status)

    def test_usage_and_session_paths_use_private_storage(self):
        self.assertEqual(self.usage("run")["status"], "local")
        self.assertEqual(self.usage("run")["status"], "noop_unchanged_sources")
        self.assertGreater(self.invoke(chat_dump.main, "run")["records_written"], 0)
        self.assertEqual(self.invoke(chat_dump.main, "run")["records_written"], 0)
        self.assertGreater(self.usage("verify-archive")["files"], 2)
        self.assertTrue((self.exports / "chats/1/transcript.jsonl").is_file())
        self.assertEqual((self.archive / store.DATABASE).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.archive.stat().st_mode & 0o777, 0o700)
        with store.archive(self.archive, readonly=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM local_cycles").fetchone()[0], 1)
        with closing(sqlite3.connect(self.state / "publisher.sqlite")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM session_chats").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT 1 FROM cycles WHERE published_commit OR telegram_sent").fetchone())

    def test_combined_run_reuses_one_discovery_and_preserves_receipts(self):
        from codex_monitor.capsules.publishing import local_export
        with patch.object(local_export, "local_sources", wraps=local_export.local_sources) as discover:
            first = self.usage("run", "--combined")
            self.assertEqual(discover.call_count, 1)
            self.assertEqual(first["usage"]["status"], "local")
            self.assertGreater(first["sessions"]["records_written"], 0)
        index = self.exports / "index/native-sessions.jsonl"
        old = index.stat().st_mtime_ns
        second = self.usage("run", "--combined")
        self.assertEqual(second["usage"]["status"], "noop_unchanged_sources")
        self.assertEqual(second["sessions"]["files"], 0)
        self.assertEqual(index.stat().st_mtime_ns, old)
        self.assertGreater(self.usage("verify-archive")["files"], 2)

    def test_repair_and_copy_restore(self):
        self.usage("run")
        path = self.exports / "chats/1/transcript.jsonl"
        expected = path.read_bytes()
        path.write_bytes(b"edited")
        self.usage("verify-archive", status=75)
        self.usage("run")
        self.assertEqual(path.read_bytes(), expected)
        recovered = self.root / "recovered"
        self.usage("restore-archive", str(recovered))
        self.assertEqual((recovered / path.relative_to(self.exports)).read_bytes(), expected)
        self.usage("restore-archive", str(recovered), status=75)

    def test_import_only_derived_trees_and_never_repeat(self):
        source = self.root / "old"
        (source / "chats").mkdir(parents=True)
        (source / ".git").mkdir()
        (source / "other.json").write_text("outside")
        data = b'{"value":"synthetic"}\n'
        (source / "chats" / "sample.json").write_bytes(data)
        self.assertEqual(self.usage("import-history", str(source))["files"], 1)
        self.usage("import-history", str(source), status=75)
        self.assertEqual((source / "chats/sample.json").read_bytes(), data)
        self.assertFalse((self.exports / "other.json").exists())
        with closing(sqlite3.connect(self.archive / "backups/initial.sqlite")) as db:
            self.assertEqual(store.verify(db, self.exports), 1)
        self.assertEqual(self.usage("verify-archive")["files"], 1)

    def test_failed_sqlite_transaction_retries_and_keeps_old_objects(self):
        self.invoke(chat_dump.main, "run")
        with store.archive(self.archive) as db:
            total = db.execute("SELECT COUNT(*) FROM objects").fetchone()
            db.execute("CREATE TRIGGER stop BEFORE INSERT ON changes BEGIN SELECT RAISE(ABORT,'demo'); END")
        with self.rollout.open("a") as out:
            out.write('{"type":"fake"}\n')
        self.invoke(chat_dump.main, "run", status=75)
        with store.archive(self.archive) as db:
            self.assertEqual(total, db.execute("SELECT COUNT(*) FROM objects").fetchone())
            db.execute("DROP TRIGGER stop")
        self.assertGreater(self.invoke(chat_dump.main, "run")["files"], 0)
        self.usage("verify-archive")
        with store.archive(self.archive) as db:
            self.assertGreater(db.execute("SELECT COUNT(*) FROM objects").fetchone(), total)

    def test_reject_git_and_retired_destination_without_echo(self):
        self.archive.mkdir(mode=0o700)
        (self.archive / ".git").touch()
        self.usage("run", status=75)
        self.assertFalse((self.archive / store.DATABASE).exists())
        out = self.usage("--data-repo", "private-example", "run", status=75)
        self.assertNotIn("private-example", str(out))
        with self.assertRaises(legacy.PublisherError):
            legacy.git_ok(["git", "push", "origin", "main"], self.root)

    def test_refuse_indirect_paths_and_ambiguous_identity(self):
        for value in ("", "..", "/absolute", "nested/path", ".git"):
            with self.assertRaises(store.ArchiveError):
                store.safe_id(value)
        self.usage("run")
        other = self.root / "unrelated"
        other.mkdir()
        (self.exports / "prompts/leak").symlink_to(other)
        self.usage("run", status=75)
        self.assertFalse(list(other.iterdir()))

    def test_legacy_git_receipts_and_native_rollouts_are_unchanged(self):
        self.state.mkdir(mode=0o700)
        with base.connect_state(self.state) as state:
            state.execute("""INSERT INTO cycles(cycle_key,session_id,chat_id,final_event_id,
                source_path,source_sha256,published_commit,telegram_sent,updated_at_utc)
                VALUES ('fixture','demo',1,'final','private','hash','old',0,'time')""")
        (self.state / "publisher.sqlite").chmod(0o600)
        saved = self.rollout.read_bytes()
        retry = self.state / "push-retry.json"
        retry.write_text("untouched")
        self.usage("run")
        self.invoke(chat_dump.main, "run")
        self.assertEqual(saved, self.rollout.read_bytes())
        self.assertEqual(retry.read_text(), "untouched")
        with closing(sqlite3.connect(self.state / "publisher.sqlite")) as db:
            self.assertEqual(db.execute("SELECT published_commit,telegram_sent FROM cycles").fetchall(),
                             [("old", 0)])
