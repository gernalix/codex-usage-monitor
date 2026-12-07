#!/usr/bin/env python3
"""Check JSON/JSONL syntax in one explicitly selected private archive snapshot."""

import argparse
import json
import os
from pathlib import Path
import stat


def validate_snapshot(root: Path) -> tuple[dict[str, int], int]:
    counts = dict(json=0, jsonl=0)
    invalid = 0

    def scan_error(_error: OSError) -> None:
        nonlocal invalid
        invalid += 1

    for directory, subdirectories, files in os.walk(root, onerror=scan_error):
        # Don't follow links or inspect Git internals or another checkout.
        subdirectories[:] = [
            name for name in subdirectories
            if name != ".git" and not (Path(directory) / name).is_symlink()
        ]
        for name in files:
            path = Path(directory) / name
            kind = path.suffix.removeprefix(".")
            if kind not in counts:
                continue
            try:
                # Refuse symlinks, and never block opening a FIFO.
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, encoding="utf-8") as handle:
                    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                        raise ValueError("not a regular file")
                    if kind == "json":
                        json.load(handle)
                    else:
                        for line in handle:
                            if line.strip():
                                json.loads(line)
            except (OSError, UnicodeError, ValueError, RecursionError):
                invalid += 1
            else:
                counts[kind] += 1
    return counts, invalid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Local snapshot directory")
    args = parser.parse_args()
    root = args.root
    if root.is_symlink() or not root.is_dir():
        print("validated json=0 jsonl=0 invalid=0 status=unavailable")
        return 2
    counts, invalid = validate_snapshot(root)
    status = "invalid" if invalid else "valid" if sum(counts.values()) else "empty"
    print(f"validated json={counts['json']} jsonl={counts['jsonl']} invalid={invalid} status={status}")
    return {"valid": 0, "invalid": 1, "empty": 2}[status]


if __name__ == "__main__":
    raise SystemExit(main())
