# .gitignore Manifest

*Plain-language record of every entry in `.gitignore` — what it protects, why, and which category it belongs to. This file is the human-readable explanation; `.gitignore` is the enforcement.*

*Updated automatically by the system when new entries are added. Never edited manually.*

---

## Baseline entries (written at project initialization)

| Pattern | Category | What it protects | Why |
|---------|----------|-----------------|-----|
| `.env` | Secrets | All credential values | Prevents secrets from being committed to git |
| `/security/session_cookies/` | Secrets | Session cookie files written by Playwright | Ephemeral auth tokens — must not be committed |
| `/logs/` | Privacy | All log files | Logs may contain opaque record IDs; permanently excluded per PII protection rule |
| `node_modules/` | Dependencies | Installed packages | Regenerated from package.json — not part of the project artifact |
| `/security/acceptance_receipts/` | Operational (local-only) | Minted receipts recording your acceptance of an external-write action | Local-only, not something you decide to commit. **Not regenerable** — this is the record of what you approved, and nothing recreates it once it is deleted |
| `/security/run_envelopes/` | Operational (local-only) | Persisted per-run consent envelopes for external-write actions | Local-only, not something you decide to commit. **Not regenerable** — this is the record of a run you approved and what that run was allowed to do. If it is deleted, an unfinished run cannot be picked up again |
| `/security/invocation_ledgers/` | Operational (local-only) | Per-run blast-radius invocation ledgers | Local-only, not something you decide to commit. **Not regenerable** — this is the running count of how much of an approved run's allowance has already been set aside. A missing count reads as nothing used, so deleting one can let a run change more than you approved |
| `/security/trial_runs/` | Privacy | Per-trial write-ahead records for a supervised test of a new capability against your live account | Each record holds what the system needs to put a record back exactly as it was — which means it holds copies of your real data (the prior value of a cell, the exact labels a message had). Local only, never committed |
| `/security/capability_acceptance_log.jsonl` | Operational (local-only) | Append-only log of capability acceptance decisions | Local-only, not something you decide to commit. **Not regenerable** — this is the standing record of which capabilities you approved and when |
| `/agents/handoffs/*.copy_run_proof.json` | Privacy | The record of a supervised test of a new capability against your live account | It has to name the exact records the test touched and what their state was before and after, so it holds real identifiers and real values from your own account. Local only, never committed. Note this is a pattern, not the whole folder: everything else in `agents/handoffs/` is ordinary system state and is still committed |
| `/agents/handoffs/.copy_run_proof.*.tmp` | Privacy | A half-written trial proof, left behind only if the system is interrupted while saving one | It holds the same real data as the finished record above. Normally it is deleted the instant the record is saved; this line makes sure that if the machine is interrupted at exactly the wrong moment, what is left behind still stays local |

**The four `Operational (local-only)` entries are not regenerated, and they are not in git.
Nothing else holds a copy of them.** See *Keeping the local-only safety records* below for
what that means for you.

---

## `security/audit/` — the one committed exception (redacted, not gitignored)

`security/audit/` is deliberately **not** in `.gitignore` and **is committed**. It holds a
**redacted audit projection** — a summary record (counts, digests (a one-way fingerprint
that can't be turned back into the original id), a consent timestamp, and
an overall outcome) of an external-write run, written specifically so the *fact that a run
happened and what it did* survives even if the working copy is lost or wiped. It is built
FROM the raw, local-only records above (`run_envelopes/`, `invocation_ledgers/`,
`acceptance_receipts/`, `capability_acceptance_log.jsonl`) but never carries what those raw
records carry: no message-ids, no subjects, no account identifiers, no other per-item
personal/identifying data. Only aggregate counts and one-way digests over the raw ids ever
appear in a `security/audit/*.json` file — nothing in it can be reversed back into a raw
identifier. That is why it is safe to commit while its raw sources are not.

The commit-hygiene guard treats `security/audit/` as a **known-committable path**: a file it
recognizes there is auto-committed at session close, the same as system config/state at a
known path. This is narrow — it does **not** make `.json` files generally committable, and
it does **not** exempt this path from the guard's other checks: a data-shaped file placed
under `security/audit/` (for example a stray `.csv`) is still refused like anywhere else,
because the built-in secret/data check always runs first.

---

## Keeping the local-only safety records

The four `Operational (local-only)` entries above — `security/acceptance_receipts/`,
`security/run_envelopes/`, `security/invocation_ledgers/` and
`security/capability_acceptance_log.jsonl` — are written as the system runs and are **never
rebuilt**. They are kept out of git on purpose: they are local to this machine and they carry
identifiers from your own account. So git is not a backup of them, and neither is
`security/audit/` — the committed audit record above preserves *that* a run happened and a
summary of what it did, deliberately without the detail these records hold, so it cannot
stand in for them.

**Do not delete them.** One of them is the running count of how much of an approved run's
allowance has already been used, and a missing count reads as nothing used — so deleting it
can let a run change more than you approved.

**Putting an older copy back is not a repair either, and that is the one that looks
harmless.** An older copy holds an older count, so restoring it hands back the allowance that
was used between the copy being taken and now, and nothing in the system can tell that
happened. If a copy is taken when 5 items of an approved 25 have been used, and it is put
back after all 25 have been used, the run can go on to change 20 more — 45 against a limit of
25. Deleting the file does the same thing, more completely. **This is true whether or not the
project has been upgraded since the copy was made.**

**So a copy of these files is a record of what happened, not a spare you can put back.** If a
run stops because one of these records cannot be read, the system tells you at that moment
what will actually clear it — the right fix depends on what went wrong, so follow the step it
names there rather than a general rule from this page. If that step is to restore the file
from a copy, it will also tell you what restoring costs, which is the same thing this section
says: an older copy hands back allowance that was already used.

If you want a copy for your own records, on those terms, copy only those four. Run these two
lines from your project folder:

```
mkdir -p ~/system-records-copy
cp -R security/acceptance_receipts security/run_envelopes security/invocation_ledgers security/capability_acceptance_log.jsonl ~/system-records-copy/
```

If the system has not written one of them yet, that one does not exist and the command will
say so — that is expected, not a problem. Do not copy the rest of `security/`:
`security/session_cookies/` holds live sign-in tokens, which should not be copied anywhere.
Keep the copy wherever you keep private things, for the same reason these files are not in
git: they carry identifiers from your own account.

---

## Project-specific entries

*Added during wizard setup and at runtime when new file types requiring protection are identified.*

| Pattern | Category | What it protects | Why | Added |
|---------|----------|-----------------|-----|-------|

*No project-specific entries yet. Entries are added here when the system identifies a new file type that should not be committed.*

---

## Categories

| Category | Description |
|----------|------------|
| Secrets | Credential values, tokens, keys — never committed under any circumstances |
| Privacy | Data that may identify individuals — permanently excluded |
| Dependencies | Generated files that can be recreated from a manifest |
| Cache | Temporary or generated files that should not be versioned |
| Operational (local-only) | Records the system writes as it runs — local by construction, not a commit decision. These are **not** regenerated: once deleted they are gone, and some of them are what an approved limit is checked against |

---

## Code-vs-data classification (what the commit-hygiene guard enforces)

`.gitignore` above says what to *exclude*. This section states the positive rule the
always-on commit-hygiene guard (`.claude/commit_hygiene.sh`) applies at every session
close, so "reversible because it is git-tracked" is enforced, not merely assumed.

**The guard is fail-safe (deny-by-default).** It auto-commits *only* what it can
**positively** classify as safe. Anything it cannot — data-shaped files, unknown file
types, ambiguous paths, a `.json` that is not a known config file — is **never
auto-committed**; instead it is **surfaced for your decision** (never silently committed,
never silently discarded). A brand-new data extension nobody enumerated is refused because
it is not on the safe list, not allowed because it is not on a deny list.

| Class | Examples | Auto-committed? |
|-------|----------|-----------------|
| **Code / docs** | source (`.py`, `.sh`, `.js`, …), documents (`.md`, `.rst`), configuration source (`.yml`, `.yaml`, `.toml`, `.cfg`, `.ini`), and known config files by name (`.gitignore`, `Makefile`, `requirements.txt`) | **Yes — committed automatically** |
| **System config / state by known path** | `.claude/settings.json`, `.wizard/manifest.json`, and the system's own state/tracker files under its config directories | **Yes — committed automatically** |
| **Data** | datasets, record exports, and dumps — `.csv`, `.tsv`, `.xlsx`, `.sqlite`, `.db`, `.parquet`, `.jsonl`, `.ndjson`, `.pkl`, `.npy`, `.dat`, **a `.json` that is a data export rather than a known config file**, and any unknown / data-shaped extension | **No — surfaced for your decision, never auto-committed** |
| **Secrets** | `.env`, private keys (`*.pem`, `*.key`, `id_rsa*`), credential/service-account JSON, session cookies | **No — never committed** |

**Config vs. data — the `.json` / `.txt` rule.** A `.json` is committed only when it sits
at a **known configuration path** (for example `.claude/settings.json` or
`.wizard/manifest.json`). A `.json` anywhere else — or any data-shaped file such as
`client_export.json`, a `.jsonl` event log, or a `.pkl` model dump — is treated as data:
the guard will not auto-commit it and will surface it so you can decide. `.txt` is likewise
**not** blanket-committable: a `.txt` is committed only when it is a known config file by
name (e.g. `requirements.txt`); a `.txt` data dump is surfaced, not committed.

The never-commit set is enforced two ways: a path is refused if it is git-ignored by this
project's `.gitignore` **or** if it matches a built-in secret/data pattern — the built-in
set is a defense-in-depth backstop, so a `.gitignore` that forgets to list a secret still
cannot leak it, and a data file is refused even if it is placed under a known config path.
Because classification is deny-by-default, the guard errs firmly toward *not* committing: a
data file you genuinely want tracked, you commit yourself.

**Already-tracked detection (the `.gitignore` illusory-protection gap).** `.gitignore`
only stops files that are *not yet tracked*. A data or secret file that was committed
**before** its ignore rule existed stays tracked forever — the policy is stated but never
enforced. At every session start and close the guard scans the tracked files for any that
are now git-ignored or match a sensitive pattern; when it finds one it untracks it
(`git rm --cached`, which leaves your working copy on disk) and surfaces a **history-scrub
prompt** — because untracking stops future commits, but the file still lives in the
repository's past history until history is scrubbed (`git filter-repo` / BFG) and any
exposed secret is rotated. It never silently leaves a tracked secret in place.
