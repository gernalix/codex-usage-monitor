# Published usage archive: validate, diagnose, preserve

**Code owner:** this repository. Quota collection, redaction, usage publication and
the offline validator have source here. **Data destination:** the private
`gernalix/codex-usage` checkout, used by the existing publishers and analytics
consumers. It is not a second runtime and must not be copied into this repository.
Preserve private data, Git history, destinations, and consumer paths as-is.

## Validate a local snapshot without publishing

Point the standalone Fedora/Linux validator at a specific immutable synthetic
fixture or a separately authorized private snapshot, not an actively updated
checkout. It neither contacts services nor reads native Codex rollouts on its own.

```bash
python3 scripts/archive_validation/validate_archive.py --root /path/to/selected-snapshot
python3 scripts/verify_repo.py tests.test_archive_validation
```

It prints only aggregate file counts. Exit 0 means at least one regular JSON or
JSONL file parsed successfully and no scanned candidate failed. Exit 1 means a
read, syntax, encoding or invalid archive-file error; exit 2 means no scanned
source or candidate files. It does not enter Git internals or symlinked
directories. Valid syntax is **not** proof of schema conformance, redaction,
coverage, content integrity, provenance, freshness, or successful publication.

## Diagnose stale publication

Check the same cycle in publisher state and the expected data destination.
Follow [publisher operations](operations.md); do not edit telemetry, start a
publisher as a test, or infer success from the syntax check. Preserve recovery
references privately. Never print archived contents in a report or fixture.

## Provenance and delivery boundary

The validator adapts `tools/validate_archive.py` from `gernalix/codex-usage`
at `7ce5f43c6c590f013b8ff5f6268a451fa52d3b04` to take an explicit root and
fail on invalid or unobservable input. The [v1 metadata record](../scripts/archive_validation/archive_contract_v1.json)
is a byte-identical copy of `metadata/schema.json` at that revision. It describes
historical publisher output, not a JSON Schema and not the current runtime's
configuration. This source consolidation does not change installed units,
publisher code, archive readers, remote ownership, or live verification.
