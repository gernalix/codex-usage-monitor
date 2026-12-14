# Operations

Run `python3 scripts/verify_repo.py` from the repository root for architecture
checks, unit tests and diff hygiene. Supply unittest module names for targeted
checks. Tests use the source tree through the helper's PYTHONPATH. No venv or
application build is required; runtime uses the global Python installation.

Fedora scheduling definitions are in `systemd/`: quota acquisition, session
archive, telemetry publisher and human-readable log. Their checked-in unit
files describe intended configuration, not current service health. Read-only
status can be inspected separately with systemctl; do not trigger a collector
or publisher to validate documentation. Publishers can write Git and archives;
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

Credential consumers and update modes are tracked in the shared Bitwarden
runtime manifest. A running process retains its startup credentials; a file
prepared for a later restart is not evidence of a completed consumer cutover.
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
atomic replacement and the regular publication hook.

The usage and chat publishers keep an interrupted push in
`push-retry.json` under their existing state directory and share their existing lock.
The next eligible invocation retries the committed data before exporting another
snapshot. A normal Git push, including the pre-push secret check, has up to 20
minutes. On failure the delay grows from five minutes to a maximum of six hours.
Inspect the user unit journal for the reason if the backlog persists. Source
files, local commits and the remote's normal fast-forward protection are preserved.

When the installed Gitleaks hook rejects a specific outgoing tip for a possible
credential, the publisher records its object ID in the private retry receipt.
Subsequent timer ticks leave that history in quarantine, including after local
commits are appended. Rebuild the rejected unpublished history under the publisher
lock after preserving a private backup. The replacement goes through the normal
private-remote and pre-push checks. The timer reports the hold without rescanning.

## Procedura per agenti

1. **Prepara.** Apri `AGENTS.md` e `project-capsule.yaml` nella radice; verifica con `git status --short --branch` e `git rev-parse HEAD` quale sorgente stai leggendo.
2. **Esegui.** Per un ritardo di pubblicazione, verifica raccolta, sanitizzazione, archiviazione e push usando lo stesso ID di ciclo. Riproduci la redazione con stringhe fittizie e fai girare il verificatore del repository. In caso di quarantena conserva commit e ricevute private. Il ripristino è verificato quando l'artefatto sanitizzato del ciclo atteso è visibile sul remoto e il publisher conferma l'esito.
3. **Valida.** Per una modifica esegui `mv-workflow plan --base origin/<ramo-canonico>` e `mv-workflow check --mapped --base origin/<ramo-canonico>` da quel worktree. Sostituisci `<ramo-canonico>` con il ramo indicato dal progetto. Se il piano segnala un percorso senza verifica, esegui il controllo pertinente definito nella capsula e registra il motivo della scelta. Per una regressione generale usa `mv-workflow check --select test_full`.
4. **Registra.** Registra SHA, comando, exit code e prova osservata. Usa `PASS_LOCAL` per i controlli riusciti su Fedora. Riporta a parte il riscontro operativo eventualmente richiesto e il punto esatto da cui riprendere in caso di blocco.

Riferimenti locali: [`docs/architecture.md`](architecture.md), [`docs/data-model.md`](data-model.md).
