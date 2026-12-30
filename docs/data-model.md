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

## Response and delegation diagnostics (2026-12-30)

Use `python3 -B codex_prompt_cost_query.py --thread ID --tree --limit 10` locally.
Omit `--tree` for one thread. The private JSON contains native identifiers.
Use `--state` for the native thread database and `--source-root` for its
session directory. Latest response detail is capped per thread. Counts cover
all eligible observations in the selection. Missing links or no usable usage
return exit 1. Identity conflicts, untrusted paths and changing files cannot
be promoted to complete measurements.

The read-only query uses the existing native parser on demand. No table,
session copy, scheduled job, interception or change to published costs.
Use a thread id, since children can share a session id. Follow native spawn
edges, check the header and exclude inherited history. A response id is
counted at most once. Conflicting identities are withheld. Count guardian
usage separately within the total. Cached input and reasoning are subsets.
When only legacy counters exist, accept exact increments of the last usage
with no invented response id. Unattributed snapshots remain unknown.
Sum exclusive counts, never cumulative parent totals. Duration is the union
of observed task intervals. Missing end points are excluded. Completion and
reported tool failures do not establish task quality.

Compare adjacent observed model responses only within the same model.
An input increase of at least 2,048 and 25%, three rises of at least 1,024,
and a 20 percentage-point drop with both inputs at least 1,024 are screening
rules. Compaction markers relate a before/after pair without adding the
embedded snapshot. Only an explicit matching invalidation event can mark
one as such. Exact repeated inputs of at least 256 characters and matching
sibling requests, answers or observed command/result pairs use temporary
fingerprints only. Flag a child at least twice as expensive as its parent
and at least 4,096 tokens for review. Similarity does not establish that
a check was unnecessary. No automatic reuse, retry suppression or quota
inference follows from these signals.

Both structured guardian metadata and standalone guardian threads are
recognized. The total includes each eligible response once. The subagent
and guardian figures are disjoint subsets of it. A review can also appear
as a completion on its parent. With both threads selected, attribute it
to the native review only if exactly two records agree on response,
session, ancestry, parent and root turn, model and all usage fields.
The mirror count records the excluded echo. A different, missing or
ambiguous link keeps both records out of the verified total. With only
the parent selected the completion can still provide the review cost.
Equal requests and final
answers in two completed, single-turn siblings with measured additional
tokens are review candidates. The candidate amount describes the second
observation in traversal order. It cannot establish causal savings or the
value of independent confirmation. A link to an unseen predecessor breaks
the trend. Growth is counted once per run. Malformed input, missing usage
or a conflicting identity make usage coverage partial. A tool failure
signal can include a deliberate negative check.
