from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/archive_validation/validate_archive.py"


class ArchiveValidationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def invoke(self, root=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root or self.root)],
            text=True,
            capture_output=True,
            timeout=10,
        )

    def assert_result(self, result, code, output):
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (code, output, ""))

    def test_synthetic_snapshot_and_git_exclusion(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "ignored.json").write_text("not JSON")
        (self.root / "index").mkdir()
        record = self.root / "index" / "records.jsonl"
        before = b'{"a":1}\n\n{"a":2}\n'
        record.write_bytes(before)
        (self.root / "manifest.json").write_text('{"schema":"fixture"}')
        self.assert_result(self.invoke(), 0, "validated json=1 jsonl=1 invalid=0 status=valid")
        self.assertEqual(record.read_bytes(), before)

    def test_rejects_malformed_and_undecodable_without_exposing_text_or_path(self):
        (self.root / "synthetic-private-name.jsonl").write_text('invalid synthetic private payload')
        (self.root / "undecodable.json").write_bytes(b"\xff")
        self.assert_result(self.invoke(), 1, "validated json=0 jsonl=0 invalid=2 status=invalid")

    def test_rejects_symlinked_archive_files_and_skips_linked_directories(self):
        with tempfile.TemporaryDirectory() as external:
            target = Path(external) / "outside.json"
            target.write_text("{}")
            (self.root / "link.json").symlink_to(target)
            (self.root / "outside").symlink_to(external, target_is_directory=True)
            self.assert_result(self.invoke(), 1, "validated json=0 jsonl=0 invalid=1 status=invalid")

    def test_empty_and_unavailable_are_not_success(self):
        self.assert_result(self.invoke(), 2, "validated json=0 jsonl=0 invalid=0 status=empty")
        self.assert_result(
            self.invoke(self.root / "missing"),
            2,
            "validated json=0 jsonl=0 invalid=0 status=unavailable",
        )
