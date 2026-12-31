from __future__ import annotations

import gzip
import base64
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
import zipfile

import codex_session_archive as archive
from codex_monitor.capsules.publishing import chat_dump_api
from codex_monitor.capsules.session_archive import api as archive_redaction


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class AgeRedactionTests(unittest.TestCase):
    identity = "AGE-SECRET-KEY-1" + "Q" * 58

    def test_mask_inline_and_encoded_identities_but_keep_public_recipients(self):
        public = "age1" + "q" * 58
        text = f"prefix_{self.identity}\n{self.identity.lower()} {public} age-secret-key"
        clean = archive_redaction.redact_text(text)
        self.assertEqual(clean, f"prefix_[REDACTED]\n[REDACTED] {public} age-secret-key")
        self.assertEqual(archive_redaction.redact_text(clean), clean)
        encoded = self.identity.replace("-", r"\u002d")
        self.assertEqual(archive_redaction.redact_text(encoded), "[CREDENTIAL_CONTENT_REDACTED]")

    def test_publish_only_redacted_records_and_preserve_original_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            session = "11111111-2222-3333-4444-555555555555"
            source = root / f"rollout-{session}.jsonl"
            repo = root / "repo"
            write_jsonl(source, [{"payload": {"output": [self.identity, "visible"]}}])
            original = source.read_bytes()
            self.assertEqual(chat_dump_api.append_rollout(repo, source)["records"], 1)
            chunk, = repo.rglob("*.jsonl")
            self.assertEqual(json.loads(chunk.read_bytes()), {"payload": {"output": ["[REDACTED]", "visible"]}})
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(chat_dump_api.append_rollout(repo, source)["changed"])


class AssertionRedactionTests(unittest.TestCase):
    def test_adjacent_public_monitor_labels_remain_intact_on_separate_lines(self):
        exporter = "discord_exporter"
        freshness = "prompt_history_chatgpt_freshness"
        text = repr([exporter, freshness])
        rendered = archive_redaction.redact_text(text)
        self.assertEqual(rendered, f"[{exporter!r}, \n{freshness!r}]")
        self.assertEqual(archive_redaction.redact_text(rendered), rendered)

    def test_monitor_display_names_in_exported_text(self):
        freshness = "prompt_history_chatgpt_freshness"
        for label in ("Discord exporter", "Discord Exporter", "discord-exporter", "discord_exporter"):
            for quote in ("'", '"', ""):
                with self.subTest(label=label, quote=quote):
                    left = f"{quote}{label}{quote}, "
                    right = f"{quote}{freshness}{quote}"
                    event = {"payload": {"text": left + right}}
                    clean = archive_redaction.redact_obj(event)
                    self.assertEqual(clean["payload"]["text"], left + "\n" + right)
                    encoded = json.dumps(clean)
                    self.assertEqual(archive_redaction.redact_obj(json.loads(encoded)), clean)
                    self.assertEqual(encoded.count(r"\n"), 1)

    def test_monitor_display_rule_only_separates_the_known_public_pair(self):
        label = "Discord exporter"
        freshness = "prompt_history_chatgpt_freshness"
        for left, right in ((label, freshness + "_other"), ("Other exporter", freshness),
                            (label, "different_public_metric")):
            text = f"{left}, {right}"
            self.assertEqual(archive_redaction.redact_text(text), text)

    def test_redaction_keeps_unicode_and_encoded_credential_checks(self):
        fake_token = "abc1" * 10
        self.assertEqual(archive_redaction.redact_text("ſgp_" + fake_token), "[REDACTED]")
        escaped_url = r"https:\/\/example\u003aplaceholder\u0040example.test"
        self.assertEqual(archive_redaction.redact_text(escaped_url), "[CREDENTIAL_CONTENT_REDACTED]")

    def test_assertion_and_unittest_diff_hide_high_entropy_value(self):
        candidate = "a1b2" * 10
        output = f"AssertionError: '{candidate}' != 'fixture'\n- {candidate}\n+ fixture\n"
        saved = archive_redaction.redact_text(output)
        self.assertNotIn(candidate, saved)
        self.assertEqual(saved.count("[ASSERTION_VALUE_REDACTED]"), 2)
        self.assertEqual(archive_redaction.redact_text(saved), saved)

    def test_normal_commit_hash_and_short_assertion_are_preserved(self):
        text = "commit " + "a1b2" * 10 + "\nAssertionError: 'a' != 'b'\n"
        self.assertEqual(archive_redaction.redact_text(text), text)


class SessionArchiveTests(unittest.TestCase):
    def test_archive_password_switches_are_omitted_in_transcripts(self) -> None:
        marker = "[CREDENTIAL_CONTENT_REDACTED]"
        for cmd in (
            "7z x -pfixture! sample.7z || unzip -P 'fixture!' sample.zip",
            "7za a -p'first part; last part' sample.7z file",
            '"/opt/my tools/7zz" t file.zip -p"first part last part"',
            "7zr x -p1234 sample.7z",
            '7z x "a & b.7z" -pfixture',
            '7z x "-p fixture" sample.7z',
            "7z.exe x /pfixture/part sample.7z",
            "7z x /tmp/zip -pfixture",
            "7z x archive.7z 2>&1 -pfixture",
            "TYPE=zip 7z x -pfixture archive.7z",
            "7zz t /pfixture archive.7z",
            "unzip\t-P\tfixture sample.zip",
            json.dumps({"args": ["unzip", "-P", "fixture", "a.zip"]}, indent=2),
            r'"C:\Program Files\7-Zip\7z.exe" x /pfixture sample.7z',
            "unzip -P 'first part last part' sample.zip",
            "unzip -oPfixture sample.zip",
            "zip -Pfixture sample.zip file",
            "/usr/bin/unzip -q \\\n -P 'fixture!' sample.zip",
            r"unzip \u002dP \u0022fixture!\u0022 sample.zip",
            "7z x -p'first part\nlast part' sample.7z",
        ):
            for depth in range(3):
                with self.subTest(command=cmd, depth=depth):
                    self.assertEqual(archive_redaction.redact_text(cmd), marker)
                    self.assertEqual(archive_redaction.redact_text(marker), marker)
                cmd = json.dumps(cmd)

    def test_archive_argv_and_dump_hide_passwords_and_leave_input_untouched(self) -> None:
        for args in (["7z", "x", "-pfixture!", "a.7z"],
                     ["7z", "x", "-p fixture!", "a.7z"],
                     ["7z.exe", "x", "/pfixture!/end", "a.7z"],
                     ["7z", "x", "/tmp/zip", "-pfixture!"],
                     ["7z", "x", "a;b.7z", "-pfixture!"],
                     ["/usr/bin/unzip", "-P", "fixture!", "a.zip"]):
            payload = {"args": args, "note": "keep", "output": json.dumps(args)}
            clean = archive_redaction.redact_obj(payload)
            self.assertNotIn("fixture!", json.dumps(clean))
            self.assertEqual(clean["note"], "keep")
            self.assertEqual(archive_redaction.redact_obj(clean), clean)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "rollout-11111111-2222-3333-4444-555555555555.jsonl"
            write_jsonl(source, [{"payload": {"output": "unzip -P 'fixture!' sample.zip"}},
                                 {"payload": {"output": "unzip -p sample.zip data"}}])
            original = source.read_bytes()
            self.assertEqual(chat_dump_api.append_rollout(root / "repo", source)["records"], 2)
            chunk, = (root / "repo").rglob("*.jsonl")
            self.assertNotIn(b"fixture!", chunk.read_bytes())
            self.assertIn(b"unzip -p sample.zip data", chunk.read_bytes())
            self.assertEqual(source.read_bytes(), original)

    def test_archive_streaming_and_unrelated_flags_remain_visible(self) -> None:
        for command in (
            "unzip -p sample.zip data > output.txt", "zip -p sample.zip data",
            "7z x sample.7z -oout -y", "7z l /projects/sample.7z",
            "git add -p src", "ssh -p 2222 example.test", "gzip -P two",
            "ls sample.7z -p", "cat sample.zip -P", "unzip a.zip && ssh -P tag host",
            "7z t a.7z\npython -p task", "zipinfo -P file.zip",
            json.dumps("unzip -p a.zip data\nssh -P tag host"),
            json.dumps(json.dumps("unzip -p a.zip data\nssh -P tag host")),
        ):
            with self.subTest(command=command):
                self.assertEqual(archive_redaction.redact_text(command), command)
        args = ["unzip", "-p", "a.zip", "data"]
        self.assertEqual(archive_redaction.redact_obj(args), args)
        git = ["git", "show", "7z", "-p"]
        self.assertEqual(archive_redaction.redact_obj(git), git)

    def test_shell_authentication_arguments_and_nested_json_are_redacted(self) -> None:
        candidate = "synthetic-auth-value-1234567890"
        for flag in ("code", "pin", "password", "passwd", "token", "api-key", "api_key",
                     "secret", "cookie", "authorization", "credential"):
            for argument in (f"--{flag}={candidate}", f"--{flag} {candidate}",
                             f'--{flag}="{candidate}"', f"--{flag} '{candidate}'"):
                text = "start-host " + argument + " --redirect-url=https://example.test --name=desktop"
                for depth in range(3):
                    with self.subTest(flag=flag, argument=argument, encoding_depth=depth):
                        saved = archive_redaction.redact_text(text)
                        self.assertNotIn(candidate, saved)
                        self.assertIn("--redirect-url=https://example.test --name=desktop", saved)
                        self.assertEqual(archive_redaction.redact_text(saved), saved)
                    text = json.dumps(text)
        self.assertEqual(archive_redaction.redact_text("command --pin 123456 --name=desktop"),
                         "command --pin [REDACTED] --name=desktop")
        for quote in ("'", '"'):
            text = "command --password=" + quote + "synthetic multi word value" + quote + " --name=desktop"
            for depth in range(3):
                with self.subTest(quote=quote, encoding_depth=depth):
                    saved = archive_redaction.redact_text(text)
                    self.assertNotIn("synthetic", saved)
                    self.assertNotIn("multi word value", saved)
                    self.assertIn("--name=desktop", saved)
                    self.assertEqual(archive_redaction.redact_text(saved), saved)
                text = json.dumps(text)
        self.assertEqual(archive_redaction.redact_text("adb pair 192.0.2.1:12345 123456"),
                         "adb pair 192.0.2.1:12345 [REDACTED]")

    def test_curl_literal_basic_auth_is_redacted_but_references_survive(self) -> None:
        synthetic = "fixture-password-27819"
        userinfo = f"svc-test:{synthetic}"
        url = "https://example.test"
        for command in (
            f"curl -u '{userinfo}' {url}",
            f'curl --user="{userinfo}" {url}',
            f"curl --user {userinfo} {url}",
        ):
            for _ in range(3):
                saved = archive_redaction.redact_text(command)
                self.assertNotIn(synthetic, saved)
                self.assertEqual(archive_redaction.redact_text(saved), saved)
                command = json.dumps(command)
        reference = f'curl --user "${{USERNAME}}:${{PASSWORD}}" {url}'
        self.assertEqual(archive_redaction.redact_text(reference), reference)

    def test_publication_literals_in_terminal_and_provider_context(self) -> None:
        sample = "vF2R8M2u9A4bhQ6z"
        label = "KeyError"
        output = "\n".join(("Earlier diagnostic", label + ": " + repr(sample)))
        saved = archive_redaction.redact_text(json.dumps(output))
        self.assertNotIn(sample, saved)
        self.assertEqual(archive_redaction.redact_text(saved), saved)

        digest = "f9e813a7ca05132b6d2c" * 2
        ordinary = "Git commit " + digest
        provider = "Source" + "graph"
        self.assertEqual(archive_redaction.redact_text(ordinary), ordinary)
        self.assertNotIn(digest, archive_redaction.redact_text(provider + " diagnostic " + digest))
        self.assertEqual(archive_redaction.redact_text("token count: 101010101010"),
                         "token count: 101010101010")

    def test_google_oauth_values_are_redacted_without_surrounding_command(self) -> None:
        for candidate in ("4/0A" + "x" * 40, "ya29." + "x" * 40):
            saved = archive_redaction.redact_obj({"output": candidate, "nested": ["value " + candidate]})
            self.assertNotIn(candidate, json.dumps(saved))
            self.assertEqual(archive_redaction.redact_obj(saved), saved)

    def test_non_authentication_shell_arguments_are_preserved(self) -> None:
        text = "compile --code-file example.py --token-count 32 --pin-mode input --name desktop"
        self.assertEqual(archive_redaction.redact_text(text), text)

    def test_quoted_credential_environment_settings_in_search_snippets(self) -> None:
        token = "x" * 44
        text = json.dumps({"PLAYWRIGHT_MCP_EXTENSION_TOKEN": token, "ordinary": "keep"})
        for depth in range(3):
            with self.subTest(encoding_depth=depth):
                saved = archive_redaction.redact_text(text)
                self.assertNotIn(token, saved)
                self.assertIn("ordinary", saved)
                self.assertIn("keep", saved)
                self.assertEqual(archive_redaction.redact_text(saved), saved)
            text = json.dumps(text)

    def test_base64_runner_credential_bundle_is_not_published(self) -> None:
        payload = {".runner": "test runner", ".credentials": "test OAuth metadata",
                   ".credentials_rsaparams": base64.b64encode(json.dumps({"d": "fake private parameter"}).encode()).decode()}
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        saved = archive_redaction.redact_obj({"output": "restore runner " + encoded})
        self.assertNotIn(encoded, json.dumps(saved))
        self.assertEqual(saved["output"], "restore runner [ENCODED_RUNNER_CREDENTIALS_REDACTED]")
        ordinary = base64.b64encode(json.dumps({"manifest": ["ordinary/file"] * 10}).encode()).decode()
        self.assertEqual(archive_redaction.redact_text(ordinary), ordinary)

    def test_free_text_login_urls_are_redacted_before_publication(self) -> None:
        token = "a" * 64
        text = "single-use login http://127.0.0.1:8001/-/auth-token?token=" + token
        saved = archive_redaction.redact_obj({"output": text, "nested": ["https://example.test/login?oobCode=" + token + "&lang=en"]})
        self.assertNotIn(token, json.dumps(saved))
        self.assertEqual(saved["output"], "single-use login http://127.0.0.1:8001/-/auth-token?token=[REDACTED]")
        self.assertIn("&lang=en", saved["nested"][0])
        self.assertEqual(archive_redaction.redact_obj(saved), saved)
        self.assertEqual(archive_redaction.redact_text("AIza" + "x" * 35), "[GOOGLE_API_KEY_REDACTED]")
        self.assertEqual(archive_redaction.redact_text("token = " + "x" * 30), "token = [REDACTED]")
        self.assertEqual(archive_redaction.redact_text('MEMENTO_TOKEN="' + "x" * 30 + '"'), "MEMENTO_TOKEN=[REDACTED]")

    def make_rows(self, session_id: str, *, complete: bool = True) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = [
            {
                "timestamp": "2026-08-05T10:00:00.000Z",
                "type": "session_meta",
                "payload": {"session_id": session_id, "cwd": "/tmp", "cli_version": "0.test"},
            },
            {
                "timestamp": "2026-08-05T10:00:01.000Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "PROMPT_ID=4 run command"},
            },
            {
                "timestamp": "2026-08-05T10:00:02.000Z",
                "type": "response_item",
                "payload": {"type": "function_call", "name": "exec_command", "arguments": "{\"cmd\":\"printf token 123456:" + "abcdefghijklmnopqrstuvwxyz\"}", "call_id": "call_1"},
            },
            {
                "timestamp": "2026-08-05T10:00:03.000Z",
                "type": "response_item",
                "payload": {"type": "function_call_output", "call_id": "call_1", "output": "Output:\nhello\n"},
            },
        ]
        if complete:
            rows.append(
                {
                    "timestamp": "2026-08-05T10:00:04.000Z",
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": "turn_1"},
                }
            )
        return rows

    def test_import_session_preserves_raw_and_writes_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "2026/08/05" / f"rollout-2026-08-05T12-00-00-{session_id}.jsonl"
            write_jsonl(src, self.make_rows(session_id))

            imported_id, did_import, manifest = archive.import_session(root, source, src)

            self.assertEqual(imported_id, session_id)
            self.assertTrue(did_import)
            self.assertEqual(manifest["status"], "complete")
            self.assertEqual(manifest["prompt_ids"], ["4"])
            self.assertNotIn("markdown_path", manifest)
            self.assertFalse((root / "markdown").exists())
            raw_path = Path(manifest["raw_archive_path"])
            self.assertTrue(raw_path.exists())
            with gzip.open(raw_path, "rt", encoding="utf-8") as handle:
                self.assertIn("PROMPT_ID=4", handle.read())
            norm_path = Path(manifest["normalized_path"])
            events = [json.loads(line) for line in norm_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(events), 5)
            self.assertIn("[TELEGRAM_TOKEN_REDACTED]", events[2]["content_text"])

    def test_resume_append_updates_same_session_without_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            write_jsonl(src, self.make_rows(session_id, complete=False))
            archive.import_session(root, source, src)
            with src.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"timestamp": "2026-08-05T10:00:05.000Z", "type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")

            archive.import_session(root, source, src)

            with archive.connect_db(root) as con:
                rows = con.execute("SELECT session_id,event_count,status FROM sessions").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["event_count"], 5)
            self.assertEqual(rows[0]["status"], "complete")

    def test_prompt_id_migration_and_catalog_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            archive.init_db(root)
            with archive.connect_db(root) as con:
                con.execute("ALTER TABLE sessions ADD COLUMN markdown_path TEXT NOT NULL DEFAULT 'legacy.md'")
                con.execute("DROP TABLE session_prompt_ids")
                con.execute(
                    """INSERT INTO sessions (
                        archive_id,session_id,source_path,raw_archive_path,normalized_path,
                        markdown_path,manifest_path,source_sha256,source_size_bytes,
                        raw_archive_size_bytes,raw_archive_sha256,event_count,invalid_json_lines,
                        status,prompt_ids,imported_at_utc,updated_at_utc
                    ) VALUES ('a1','s1','src','raw','norm','md','manifest','sha',1,1,'rawsha',2,0,
                              'complete','731462, 831004,731462','2026-09-01T00:00:00Z',
                              '2026-09-02T00:00:00Z')"""
                )
            archive.init_db(root)
            archive.init_db(root)
            with archive.connect_db(root) as con:
                raw = con.execute("SELECT prompt_ids FROM sessions WHERE archive_id='a1'").fetchone()[0]
                ids = [r[0] for r in con.execute(
                    "SELECT prompt_id FROM session_prompt_ids WHERE archive_id='a1' ORDER BY prompt_id"
                )]
                catalog = con.execute("SELECT * FROM session_catalog WHERE archive_id='a1'").fetchone()
                indexes = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )}
                foreign_keys = con.execute("PRAGMA foreign_key_check").fetchall()
                integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            self.assertEqual(raw, '731462, 831004,731462')
            self.assertEqual(ids, ['731462', '831004'])
            self.assertEqual(catalog['normalized_prompt_ids'], '731462,831004')
            self.assertEqual(catalog['updated_at_utc'], '2026-09-02T00:00:00Z')
            self.assertIn('idx_sessions_last_timestamp', indexes)
            self.assertIn('idx_sessions_updated_at', indexes)
            self.assertEqual(foreign_keys, [])
            self.assertEqual(integrity, 'ok')
            with archive.connect_db(root) as con:
                self.assertNotIn('markdown_path', [r[1] for r in con.execute('PRAGMA table_info(sessions)').fetchall()])
            self.assertTrue((root / 'index/archive.pre-jsonl-only.sqlite').exists())

    def test_incomplete_session_models_safe_abnormal_termination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            write_jsonl(src, self.make_rows(session_id, complete=False))

            _session_id, _did_import, manifest = archive.import_session(root, source, src)

            self.assertEqual(manifest["status"], "incomplete")
            self.assertEqual(manifest["invalid_json_lines"], 0)

    def test_corrupt_line_is_classified_and_normalized_still_parses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            write_jsonl(src, self.make_rows(session_id))
            with src.open("a", encoding="utf-8") as handle:
                handle.write("{not-json}\n")

            _session_id, _did_import, manifest = archive.import_session(root, source, src)

            self.assertEqual(manifest["status"], "corrupt")
            result = argparse_like(root)
            self.assertEqual(archive.command_verify(result), 0)

    def test_import_command_deduplicates_unchanged_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            codex = Path(tmp) / ".codex"
            source = codex / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            write_jsonl(src, self.make_rows(session_id))
            (codex / "history.jsonl").write_text(json.dumps({"session_id": session_id}) + "\n", encoding="utf-8")
            args = argparse_like(root, source_root=source, codex_dir=codex)

            self.assertEqual(archive.command_import(args), 0)
            self.assertEqual(archive.command_import(args), 0)

            with archive.connect_db(root) as con:
                rows = con.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()
                runs = con.execute("SELECT sessions_imported,sessions_skipped FROM import_runs ORDER BY run_id").fetchall()
            self.assertEqual(rows["n"], 1)
            self.assertEqual(runs[0]["sessions_imported"], 1)
            self.assertEqual(runs[1]["sessions_imported"], 0)
            self.assertEqual(runs[1]["sessions_skipped"], 1)

    def test_export_contains_jsonl_only_without_markdown(self) -> None:
        import tarfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / f"rollout-2026-08-05T12-00-00-{session_id}.jsonl"
            write_jsonl(src, self.make_rows(session_id))
            archive.import_session(root, source, src)
            args = argparse_like(root, source_root=source)
            args.output = str(root / "export.tar.gz")
            args.limit = 100
            args.session_id = None
            args.status = None
            args.prompt_id = None
            args.cwd = None
            args.repo_root = None
            from codex_monitor.capsules.session_archive.implementation import command_export
            command_export(args)
            with tarfile.open(args.output) as tar:
                names = tar.getnames()
            self.assertTrue(any('/raw/' in n and n.endswith('.jsonl.gz') for n in names))
            self.assertTrue(any('/normalized/' in n and n.endswith('.jsonl') for n in names))
            self.assertFalse(any('/markdown/' in n for n in names))

    def test_distinct_rollout_files_with_same_session_id_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            first = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            second = source / "rollout-2026-08-05T12-01-00-019fd1db-1111-7222-8333-444444444444.jsonl"
            write_jsonl(first, self.make_rows(session_id))
            write_jsonl(second, self.make_rows(session_id))

            archive.import_session(root, source, first)
            archive.import_session(root, source, second)

            with archive.connect_db(root) as con:
                rows = con.execute("SELECT archive_id,session_id,normalized_path FROM sessions ORDER BY archive_id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual({row["session_id"] for row in rows}, {session_id})
            self.assertEqual(len({row["normalized_path"] for row in rows}), 2)

    def test_diagnostic_bundle_includes_redacted_diagnostic_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            source = Path(tmp) / "sessions"
            output = Path(tmp) / "bundle.zip"
            session_id = "019fd1da-cc5d-7db1-b880-a14be6111c38"
            src = source / "rollout-2026-08-05T12-00-00-019fd1da-cc5d-7db1-b880-a14be6111c38.jsonl"
            rows = self.make_rows(session_id)
            rows.append(
                {
                    "timestamp": "2026-08-05T10:00:05.000Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 100,
                                "cached_input_tokens": 40,
                                "output_tokens": 20,
                                "reasoning_output_tokens": 10,
                                "total_tokens": 120,
                            }
                        },
                        "rate_limits": {"primary": {"used_percent": 12.5, "resets_at": 1800000000}},
                    },
                }
            )
            write_jsonl(src, rows)
            archive.import_session(root, source, src)
            args = argparse_like(root, source_root=source)
            args.output = str(output)

            self.assertEqual(archive.command_diagnostic_bundle(args), 0)

            with zipfile.ZipFile(output) as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("README.md", names)
                self.assertIn("index/task_costs.sqlite", names)
                self.assertIn("index/task_costs.csv", names)
                self.assertIn("index/archive.sqlite", names)
                self.assertFalse(any(name.startswith("raw/") for name in names))
                csv_text = zf.read("index/task_costs.csv").decode("utf-8")
                self.assertIn("uncached_input_tokens", csv_text)
                normalized_name = next(name for name in names if name.startswith("normalized/sessions/") and name.endswith(".jsonl"))
                normalized = zf.read(normalized_name).decode("utf-8")
                self.assertIn("[TELEGRAM_TOKEN_REDACTED]", normalized)
                fake_token = "123456:" + "abcdefghijklmnopqrstuvwxyz"
                self.assertNotIn(fake_token, normalized)
                manifest = json.loads(zf.read("manifest.json"))
                self.assertEqual(manifest["schema"], "codex-usage-diagnostic-bundle.v1")
                self.assertTrue(manifest["excluded"])


    def test_archive_db_context_closes_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            archive.init_db(root)
            con = archive.connect_db(root)
            with con:
                con.execute("SELECT 1")
            with self.assertRaises(sqlite3.ProgrammingError):
                con.execute("SELECT 1")


def argparse_like(root: Path, **kwargs: Path) -> object:
    class Args:
        pass

    args = Args()
    args.archive_root = str(root)
    args.source_root = str(kwargs.get("source_root", Path("/does/not/matter")))
    args.codex_dir = str(kwargs.get("codex_dir", Path("/does/not/matter")))
    return args


if __name__ == "__main__":
    unittest.main()
