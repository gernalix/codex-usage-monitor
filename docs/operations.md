# Operations

Run `python3 scripts/verify_repo.py` from the repository root for architecture
checks, unit tests and diff hygiene. Supply unittest module names for targeted
checks. Tests use the source tree through the helper's PYTHONPATH. No venv or
application build is required; runtime uses the global Python installation.

Fedora scheduling definitions are in `systemd/`: quota acquisition, session
archive, telemetry publisher and human-readable log. Their checked-in unit
files describe intended configuration, not current service health. Read-only
status can be inspected separately with systemctl; do not trigger a collector
or publisher to validate documentation. Publishers write local SQLite and private files.
notification tests can contact Telegram.

A quota read can retry twice within the original source timeout, after two
and six seconds. This applies only when the app server specifically reports
a transport failure sending the rate-limit request. Authentication failures,
rate limiting, invalid data and an expired budget still fail immediately.
Each retry uses a new request ID in the same child. Snapshot recording and
notification processing run only after the read has finished. A monthly
window alone cannot satisfy the weekly quota check.

Deployment is a separate operation through `deploy_runtime.py`, only from a
clean upstream-synchronized main. The immutable installed runtime is under
`~/.local/lib/codex-usage-monitor`; changing source docs does not reinstall it.
Do not create a second Oracle runtime. Preserve the previous installed runtime
and private SQLite backups before a runtime migration.

The installed unit and its drop-ins determine the credential source. A running
process retains its startup credentials. Verify the next normal invocation to
confirm a change.
Native rollouts and raw archive copies stay private and local.

On Fedora the publisher can read cleaned event text from a previously exported
chat transcript. Its private SQLite state records the native file SHA-256, chat
ID, byte count, export SHA-256 and a fingerprint covering the Python runtime and
publisher rules. It records a receipt only after independently rendering the
events and verifying the actual export bytes. A change to the input, rules or
transcript requires fresh redaction. Sessions whose whole-fragment masking
changes an event also use fresh redaction. Paths, prompt IDs and completion
metrics are derived during each parse. The journal fields `transcripts_checked`
and `transcripts_reused` count native sources during a productive scan.

The publisher compares the resulting bytes with each private regular output file before
replacing it. Identical files retain their inode and modification time. Each
assigned prompt's flat alias contains the latest cycle. Changed files retain
atomic replacement.

## Local telemetry

The existing timer retains its name. For migration, pause it and confirm the
service is idle. Preserve the private Git history, native inputs, prior release,
unit fragments and original publisher state. Use SQLite's backup API on
`~/.local/state/codex-usage-publisher/publisher.sqlite`, verify integrity,
foreign keys and the logical contents, and ensure the owner has exclusive
access (0700 directories, 0600 files). Use a clean, synchronized release.
GitHub Actions runs synthetic source tests on standard public runners only.

Run these commands offline, using the existing archived checkout as input.

```sh
python3 -B codex_usage_publisher.py import-history "$HOME/projects/codex-usage"
python3 -B codex_usage_publisher.py verify-archive
```

Preserve the previous version of every original file. The import reads only
the five managed trees. It does not initialize, fetch, commit or push Git
history. The source and a private SQLite API backup are compared against
the imported data. Never restart on a partial import. Preserve the failed
directory for review before retrying in an empty one.

Install the reviewed `99-local-archive.conf` after the old credential
fragments, reload user systemd and verify the effective unit. Check for no
credential or repository paths, a private network namespace and writable
paths restricted to publisher state and the archive. Resume the existing
timer. Verify the following scheduled receipt and confirm unchanged Git tips.
The previous push-retry and quarantine receipts remain historical records.

Use `python3 -B codex_usage_publisher.py restore-archive EMPTY_DIRECTORY`
to recover the latest version into an empty private directory outside Git.
Check the restored files before changing readers. If a rollback is needed,
stop the timer, preserve the current files and recover from a verified backup.
Do not start a retired Git publisher. Store secrets separately in 1Password.
Standard SQLite does not provide encryption at rest.

## Procedura per agenti

Usa sessioni sintetiche nel CI pubblico. Controlla separatamente l'integrità
locale e l'ultimo esito del timer autorizzato. Non avviare i produttori per
una verifica e non includere eventi, nomi o percorsi privati nei risultati.

## Deferred Telegram delivery on Fedora

The human log and quota timers retain their scheduled intervals. With
`CODEX_TELEGRAM_PROVIDER=1password`, policy, cooldown, deduplication and
dry-run checks precede any request. Only the short-lived sender receives the
bot and destination from the one Codex API credential. Project 136 owns the
[provider and recovery procedure](https://github.com/gernalix/1password-workflows/blob/main/docs/CODEX.md).
The report travels through stdin. No Telegram environment file, vault token
or sender credentials enter the collector. The native quota settings remain
available. An unavailable provider records a failed delivery according to
the existing policy. There is no implicit retry or provider fallback.

Deploy the verified release from the synchronized main branch before switching
the two units. In existing installations replace only the Telegram prefetch
in each `90-bitwarden.conf` with the provider switch, UnsetEnvironment
and LimitCORE from the tracked service. Retain the quota configuration and
the removal of the legacy Telegram credential. Back up the two fragments
privately first. Reload the user manager, verify effective settings and
observe the next normal cycles. Never start a second collector for a test.
For rollback restore the two saved fragments, reload the manager and, if
needed, restore the previous verified release. Do not copy secret values.

### Local publisher hot path (2026-12-24)

The existing publisher timer runs every five minutes. Its combined local invocation
shares native rollout discovery, lock and connection between the usage and chunk
producers. Their separate receipts, storage and parser semantics remain intact.
An unchanged native-session index is not rebuilt when no files or records changed.
The maximum additional scheduled freshness delay is four minutes, not a change
in collection coverage. Deploy from clean main; update the effective local-only
service override to the combined invocation and verify the timer and next run.

### Native cost cutover

Deploy the synchronized release first. With private permissions, seed
`~/.local/share/codex-usage-monitor/costs/index/task_costs.sqlite` once from a
verified SQLite backup of the old cost DB, including history unavailable on
disk. Run `python3 codex_task_costs_incremental.py` and compare completed prompts
before disabling the copy timer. Native mode reads sessions and archived_sessions,
including Zstandard rollouts. It retains history when a file disappears and
retries unstable rollouts on the next quota cycle. The state table stores
a stat-based change token prefixed with `stat:` in its legacy hash column.
Install the native costs service and usage-monitor service drop-in under the
user unit directory. The existing quota timer owns cadence. The old index, raw
and normalized copies are read-only historical evidence after cutover.
