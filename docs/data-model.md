# Data model

The quota store is `~/.local/share/codex-usage-monitor/codex_usage_monitor.db`.
Quota observations are append-only. Views include latest_state, history,
quota_overview, quota_diagnostics, reset_count_changes and recent_failures.
Reset-credit metadata is stored with quota snapshots; missing expiry is an
explicit unknown, not an inferred date. Schema ownership stays in the quota
capsule, including its migrations.

The session archive under `~/.local/share/codex-session-archive` contains local
raw gzip copies, normalized JSONL, Markdown, manifests and archive.sqlite.
An archive_id identifies one materialized source; session_id is a native chat
identity and can have multiple archive records. Incremental import compares
source size and stored fingerprints instead of rebuilding unchanged sources.

Derived cost indexes under `index/` include task_costs.sqlite and CSV outputs.
Native token counters are cumulative; prompt costs are derived deltas and do
not prove a still-running prompt's final cost. Native sessions remain the
source; do not replace them with generated indexes.

Raw copies, auth databases, cookies and credentials must not enter Git. Only
redacted derived publication belongs in the private codex-usage repository.
Back up a live SQLite database through its backup API, preserving WAL and
schema; use the owning application for migrations and semantic writes.

Diagnostic bundles sanitize disposable SQLite snapshots, including historical
text cells, omit opaque blobs and remove old free pages before packaging.
Schema, numeric metrics and original databases are preserved. Source archives
remain private; no historical Git publication is automatically rewritten.

## Published prompt cycle identity

Published prompt metrics, prompt index rows, and the latest-prompt summary use
`cycle_id` with the original stable cycle identifier. Readers accept the historical
`cycle_key` name as a fallback. The publisher still uses `cycle_key` in its internal
records and SQLite state. Neither the value nor the prompt-cycle directory name
changes when the field is migrated.

## Private telemetry

`~/.local/share/codex-usage/private-archive.sqlite` keeps immutable compressed
objects keyed by SHA-256, versioned path changes, current file receipts and
local cycle fingerprints. The `exports/` view consists of `prompts`, `chats`,
`metadata`, `index` and `native-sessions`. Only derived redacted artifacts
are imported. A removed path retains all prior content in SQLite. A failed
transaction leaves the previous version readable. The next cycle rescans
differences before advancing its input checkpoint.

The existing `publisher.sqlite` owns chat identifiers and verified transcript
provenance. Historical commit and notification receipts retain their original
meaning. Native sessions, the session archive and quota snapshots stay with
their respective owners. Credentials stay in 1Password. Schema changes require
a verified SQLite backup and an additive migration.
