# codex-usage-monitor

Fedora-local monitor, archive and publisher for Codex usage data.

## Canonical runtime topology

The **only canonical runtime for this repository is the Fedora workstation where Codex runs**. This is intentional: quota acquisition talks to the local Codex app-server, session/archive tooling reads `~/.codex`, and the usage/chat publishers read native rollouts from `~/.codex/sessions`.

The Oracle VM is **not** a runtime for `codex-usage-monitor` anymore. It may continue to host genuinely always-on infrastructure such as Uptime Kuma or Datasette, but it must not run a second Codex quota collector/publisher and does not need a working clone of this repository after the migration is verified.

GitHub repository autosync remains owned by the separate `gernalix/github-autosync` repository. Do not add its script or systemd units here.

### Fedora paths

Quota database:

`/home/daniele/.local/share/codex-usage-monitor/codex_usage_monitor.db`

State:

`/home/daniele/.local/state/codex-usage-monitor`

Source checkout:

`/home/daniele/projects/codex-usage-monitor`

Private published data checkout:

`/home/daniele/projects/codex-usage`

Native Codex sessions:

`/home/daniele/.codex/sessions`

### Fedora services

- `codex-usage-monitor.timer` → quota acquisition every 15 minutes.
- `codex-session-archive.timer` → passive local archive/index updates every 5 minutes (calendar-based: survives restarts without an elapsed timer).
- `codex-usage-publisher.timer` → usage/prompt/chat publication and complete redacted native chat dumps.

The quota-monitor service receives `codex-usage-monitor.env` and the shared
`telegram.env` through systemd `LoadCredential=`. Runtime code resolves those
files from `$CREDENTIALS_DIRECTORY` first. Existing mode-`0600` files remain
migration sources/fallbacks so a later host-local switch to
`LoadCredentialEncrypted=` does not require another application-code change.

There must be no equivalent active `codex-usage-monitor` service/timer on the Oracle VM after the Fedora cutover is validated.

## Authority boundary

This repository owns Codex session/archive, tokens, costs and usage telemetry only. Use C3 directly for Inbox, task/prompt lifecycle and recovery; github-autosync for Git/CI; Fedora System Monitor for runtime health and Kuma. The old c2_orchestrator, c2_health and global GitHub Actions watcher are permanently retired and fail closed.

## Quota monitor

Quota acquisition owns a child `codex app-server --listen stdio://` and uses
private JSONL pipes, with initialization, bounded responses, deadlines and child
cleanup. It never reuses a loopback listener. `CODEX_USAGE_APP_SERVER_PORT` and
legacy transport classes remain compatibility names; collection does not use
that port. Sign-in and provider configuration stay unchanged.

The monitor reads the Codex app-server JSON-RPC method `account/rateLimits/read`, stores append-only observations in SQLite, and can send deduplicated Telegram notifications. Individual reset credits (ID, status, grant and expiry timestamps, type and title) are stored in `quota_snapshots.reset_credits_json`. Status and quota notifications show each available free reset’s expiry in Europe/Copenhagen time, earliest first. Existing snapshots fall back to their stored source payload; missing expiry timestamps are shown as unavailable.

Commands:

```bash
python3 codex_usage_monitor.py init-db
python3 codex_usage_monitor.py once
python3 codex_usage_monitor.py status
python3 codex_usage_monitor.py notify-test
```

SQLite views include:

- `latest_state`
- `history`
- `quota_overview`
- `quota_diagnostics`
- `reset_count_changes`
- `recent_failures`

Fedora System Monitor owns service-level health and Uptime Kuma heartbeats.

## Registro leggibile live delle chat Codex

Il servizio osserva passivamente i JSONL nativi e traduce gli aggiornamenti Codex
in italiano comprensibile, senza cambiare task o chat. Dettagli e comandi in
[docs/HUMAN_LOG.md](docs/HUMAN_LOG.md).

## Fedora native Codex session archive

The passive archive imports files Codex already writes under `~/.codex`; it does not wrap or replace Codex.

Archive root:

`/home/daniele/.local/share/codex-session-archive`

Commands:

```bash
python3 codex_session_archive.py init
python3 codex_session_archive.py import
python3 codex_session_archive.py status
python3 codex_session_archive.py search --prompt-id 4
python3 codex_session_archive.py export --session-id SESSION_ID
python3 codex_session_archive.py verify
python3 codex_session_archive.py install-user-systemd
python3 codex_session_archive.py uninstall-user-systemd
```

The archive stores exact gzip copies of native rollout JSONL files, normalized JSONL, Markdown views, per-rollout manifests, a SQLite index and available Codex history/thread metadata. `archive_id` identifies one materialized rollout file; `session_id` remains the native Codex thread/session id and can appear on multiple archive records when a session is resumed.

Normalized files apply best-effort secret redaction. Exact raw copies remain local with restrictive permissions and are not published to GitHub.

The shared redactor also masks authentication command arguments (including
OAuth `--code` and pairing PINs), Google OAuth codes and access tokens, and
JSON-escaped shell transcripts. A new rule protects future processing; it does
not rewrite already published chunks or Git history. Existing derived data
requires a scoped repair under the publisher lock, preserving private originals.

Standard authentication headers and credential assignments are covered too.
Ambiguous credential-bearing text, including quoted/multiline values, is omitted
in full rather than keeping a possible secret suffix. The human-readable log
uses this same redactor before its additional presentation filters.

The timer hot path is incremental. `codex_session_archive_incremental.py` compares current rollout size with `source_size_bytes` already stored in `archive.sqlite`; unchanged append-only files are not reopened, copied or hashed. The full `codex_session_archive.py import` remains the explicit fallback/rebuild path.

## Per-session and per-prompt cost metrics

`codex_task_costs.py` is the canonical full rebuild from native Codex rollout JSONL. Native `token_count` events are cumulative for a session; derived `prompt_costs` rows are deltas for real `PROMPT_ID=` user messages, so multiple roadmap prompts executed in one Codex chat remain separate measurements.

`codex_task_costs_incremental.py` uses archive fingerprints and reparses only new or changed rollout files. For ordinary lookups use the read-only helper:

```bash
python3 codex_prompt_cost_query.py --prompt-id 284731
python3 codex_prompt_cost_query.py --prompt-id 917364 --reasoning-effort low --latest
python3 codex_prompt_cost_query.py --prompt-id 284731 --json
```

If a lookup happens before the timer has processed a just-finished prompt, use a targeted refresh:

```bash
python3 codex_prompt_cost_query.py --prompt-id 835917 --refresh-prompt --latest --json
```

Outputs under `~/.local/share/codex-session-archive/index/` include:

- `task_costs.sqlite`
- `task_costs.csv`
- `prompt_costs.csv`
- `expensive_sessions`
- `expensive_prompts`
- `model_reasoning_summary`
- `prompt_model_reasoning_summary`

Captured fields include model, reasoning effort, active duration, tool calls, reasoning items, input/cached/uncached/output/reasoning/total tokens, cache ratio and observed weekly quota changes. A prompt cannot know its final cost while it is still running because final `token_count` and `task_complete` events do not exist yet.

## Usage publisher

For the code/data ownership boundary, stale-archive diagnosis and the offline syntax check, see [Published usage archive](docs/PUBLISHED_ARCHIVE.md).

`codex-usage-monitor` is observational only with respect to `codex-roadmap`: it publishes sessions, costs, outcomes and anomalies, but it never starts or terminalizes roadmap prompts. A terminal event without the canonical roadmap finalizer is evidence to investigate, not permission to mutate lifecycle state.

`codex_usage_publisher.py` publishes redacted per-prompt and per-chat usage artifacts to the private `gernalix/codex-usage` repository. It also contains the completion guard used to detect local repositories that were modified but not clean/synchronized when a Codex task finished.

The publisher is a Fedora-local process because it consumes native Codex rollouts and local repository state.

Publisher telemetry is **passive by default**. Missing `PROMPT_ID` cycles are still preserved under the unassigned usage data and can be diagnosed later, but they do not generate Telegram alerts. Telegram remains reserved for actionable quota/runtime signals handled by the dedicated monitor rather than routine publication metadata.

Publisher invocations share one filesystem lock. `run` waits up to 30 seconds by default for a concurrent timer/manual invocation to finish instead of immediately returning `status=locked`; use `run --wait-lock-seconds 0` only when an immediate non-waiting probe is explicitly desired.

The source fast-path is append-aware. If a live Codex rollout only grows with non-terminal reasoning/tool/token events, the publisher inspects just the appended bytes, advances its source snapshot and returns `status=noop_unchanged_sources` without reparsing historical sessions. A new `task_complete`/`turn_aborted`, file replacement/truncation, generation change or pending unpublished state still forces the full parser. This prevents an active Codex conversation from invalidating the fast-path on every tool round-trip.

Repository ownership lookup is memoized by exact path only while parsing one rollout. Repeated historical cycles reuse that lookup; the next parse resolves paths again, including paths previously outside Git or inside a different repository. No persistent repository cache is introduced.

## Complete redacted chat dumps

`codex_chat_dump_publisher.py` incrementally mirrors native Codex rollout records to the private `gernalix/codex-usage` repository for remote inspection without manual copy/paste.

Published layout:

```text
native-sessions/<session-id>/sources/<source-key>/
  manifest.json
  chunks/000001.jsonl
  chunks/000002.jsonl
  ...
```

Global lookup index:

```text
index/native-sessions.jsonl
```

The GitHub copy is structurally complete for readable native records but secret-redacted. Exact raw rollouts remain only in the local archive. See `CHAT_DUMPS.md`.

## Diagnostic usage bundle

Generate a ChatGPT-uploadable diagnostic bundle with:

```bash
python3 codex_session_archive.py diagnostic-bundle
```

Default output:

`~/.local/share/codex-session-archive/exports/codex-usage-diagnostic-bundle-YYYYMMDDTHHMMSSZ.zip`

The bundle contains the usage databases/CSVs, redacted normalized session JSONL, per-session manifests and archive metadata. Raw rollouts, raw gzip archives, native Codex auth/state databases, shell snapshots, locks and secrets are excluded.

Database copies are consistent SQLite snapshots with text-cell redaction, opaque
binary values omitted, and free pages removed before packaging. This includes
historical rows; originals are untouched. Schema/constraint failure aborts export
rather than including an unsanitized copy. Review before sharing: heuristics
cannot recognize arbitrary sensitive prose. Existing publication is not rewritten.

## Repository verification

Use the repository verification helper for local and Codex checks; it injects the src-layout path and keeps targeted unittest runs reproducible:

```bash
python3 scripts/verify_repo.py tests.test_publishing_status tests.test_publication_semantic_backfill
```

Targeted `python3 -m unittest tests.<module>` runs from the repository root are also source-layout safe. When ResourceWarnings are part of the acceptance gate, use `scripts/verify_repo.py --fail-on-resource-warning ...`; the helper treats unclosed-SQLite diagnostics as a real verification failure even when CPython emits them from finalizers without a non-zero unittest exit code. When verification and deployment share one shell call, use fail-fast shell semantics (`set -euo pipefail` or `&&`) so a failed test can never fall through to deployment.

## Deployment rule

Production Fedora runtime must be deployed from a **clean, upstream-synchronized** `main` using `deploy_runtime.py`. The immutable runtime lives under:

`/home/daniele/.local/lib/codex-usage-monitor`

Do not maintain a second production deployment on the Oracle VM. If the VM still contains historical service/timer units or a checkout of this repository, retire them only after Fedora acquisition, archive, publisher, chat-dump publication and heartbeat behavior have all been verified.

## Dashboard live: processi, sessioni e quota

La dashboard in sola lettura su Fedora mostra PID Codex attivi, eventi token delle
sessioni locali (aggiornati ogni 2 secondi) e quota settimanale dall'SQLite
canonico (campionata dal timer esistente ogni 15 minuti). Non chiama modelli,
non invia notifiche, non modifica il database e non crea un secondo collector.
I token osservati **non** sono la quota esatta fatturata a ciascun PID;
le esecuzioni cloud e da altri dispositivi possono non avere un JSONL locale.
Non viene dedotta un'associazione PID→chat non provata.

Dopo il deploy immutabile tramite `python3 deploy_runtime.py` sul ramo main sincronizzato, avviare systemd utente:

```bash
install -m 0644 systemd/codex-live-dashboard.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now codex-live-dashboard.service
```

Aprire **http://127.0.0.1:8787/** su Fedora. L'interfaccia è intenzionalmente
vincolata a localhost: non esporla senza autenticazione tramite un proxy fidato.
Verifica: `curl -f http://127.0.0.1:8787/healthz`.
