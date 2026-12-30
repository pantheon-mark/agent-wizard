"""Emitted capability health-check module (F-55 C — session_2026-07-14 estate finding).

Why this exists
----------------
The estate dogfood found the session-start orientation inviting the operator
into a capability whose source file was import-broken (F-55 A/estate finding):
nothing DETERMINISTIC stood between "a capability exists on disk" and "an
agent tells the operator it is available to use". This module is that missing
composite health signal: a typed, deterministic, per-capability record an
agent's orientation prose (T5) reads BEFORE ever inviting the operator into a
capability, so it can refuse to invite the operator into one that is broken
(import-broken or scanner-red) or paused/pending-migration.

The typed status this module produces lives BELOW the LLM — pure, disk-read,
deterministic Python, no model judgment involved in computing it. What
happens with that status ("don't invite the operator into a red capability")
is agent-followed prose consuming this status, not a runtime/OS-level gate —
the same build-time + operator-as-approver enforcement ceiling every other
module in this package discloses, not a stronger claim.

What "health" means here
-------------------------
For each capability this module finds, health is RED iff ANY of:
  * the capability's source is not statically scanner-clean (an
    external_write.scan violation was found in it), OR
  * the capability could not be imported at all (a broken dependency, a
    syntax the AST scanner missed catching some other way, or a plain
    ImportError), OR
  * the capability is paused (an upgrade-reconcile safe-pause marker exists
    for it under ``.wizard/paused-mechanisms/``), OR
  * the capability has a pending migration request queued in
    ``agents/handoffs/pending_migrations.json``, OR
  * ``state_read_error`` is True — the pause-marker state and/or the
    migration queue EXISTS but could not be read/parsed for this capability,
    so "paused"/"pending_migration" could not be POSITIVELY determined
    either way (xvendor Fix B; see ``_is_paused`` / ``_is_pending_migration``
    below). Treated the same as a confirmed-paused/confirmed-pending
    capability: fail-closed to RED, never a silent "not paused" guess, OR
  * (Task B2b-fix, Critical 2) ``acceptance_stale`` is True — the capability
    is currently accepted, but ``lifecycle_state.acceptance_hash_is_stale``
    reports its code changed since it was approved (a conformant rebuild that
    stayed scanner-clean, or a legacy record with no verifiable hash at all —
    see that function's own fail-safe docstring). This module is STRICTLY
    READ-ONLY about acceptance: it surfaces the SAME verdict
    ``lifecycle_state``/``upgrade_reconcile`` already compute, it never itself
    forces ``accepted: false`` — see ``_capability_acceptance_stale`` below.
Otherwise health is GREEN. Two additional, narrowly-scoped states exist ONLY for a
descriptor-only capability_id (no source file on disk) that is an identity TWIN — differs only by
letter case or hyphen-vs-underscore — of some OTHER, ALREADY-BUILT canonical capability (Task A4,
F-72; see "Identity-twin classification" below): ``PENDING`` (declared but never built, never
accepted, no recorded history of its own — safe to retire) and ``IDENTITY_CONFLICT`` (the same
twin shape, but carrying real recorded history, so it cannot simply be discarded). A
descriptor-only id with no such twin is entirely unaffected by this and stays RED exactly as
before — there is still nothing on disk to positively verify it against, and this module still
never guesses a capability healthy in the absence of evidence (fail-closed, mirroring every other
disclosed-bound convention in this package, e.g. ``write_gate.load_descriptor_set``'s "any missing
input ... returns []", not a raise and not a silent permissive default).

Identity-twin classification (Task A4, F-72)
------------------------------------------------------------------------------
The shape: a stale descriptor entry (hyphen spelling, never built, never accepted) alongside the
canonical, built one (underscore spelling) — two descriptor rows for one real capability identity,
differing only by separator. Before this fix, the never-built twin was reported RED (the SAME state
as a genuinely broken capability), an operator-facing PHANTOM: session-start orientation would
refuse to invite the operator into it as if something were actually wrong, when the entry was
really just a dead identity remnant.

★ THE POPULATION, STATED, BECAUSE THIS FILE USED TO STATE IT WRONG. On the one operator estate
this family has been measured against, the descriptor set holds exactly TWO ids and neither
normalizes to the other, so there is no twin there and the classification below is reached ZERO
times. The hyphenated spelling that names the original finding — ``"inbox-management"`` — is not
in that descriptor set and was not in it at any recorded state of that project's history: the
underscore spelling replaced it, in the same change, and the two never appeared together. It
survives today only in a build-handoff document, which this check does not read. So every twin
example below is a CONSTRUCTED case, and the tests use deliberately generic ids for that reason.
A fixture cannot falsify an assumption it was written from, and calling one a real-data result is
how it gets to.

For a descriptor-only capability_id (``cap_path is None`` below), ``_find_identity_twin`` checks
whether it normalizes (``capability_identity.normalize_capability_id`` — case/separator-folded,
reused rather than a second hand-rolled fold) to the SAME identity as some OTHER id that DOES have
a real source file on disk. If it does not, nothing changes — RED, as always. If it does, the twin
is classified by whether it carries any recorded STATE of its own (``accepted: true`` on its own
descriptor entry, a pause marker, a queued migration, an acceptance-audit record, a persisted
blast-radius invocation-ledger run belonging to a window it opened, a run record approved for its
own id — see "Ledger-attributed run history" below, a never-accepted twin can still have run
through the write-gate's LIVE_BOUNDED pre-acceptance trial path — or an unreadable/ambiguous read
on any of those): no state at all → ``PENDING`` (tombstone-eligible — safe to retire);
ANY state → ``IDENTITY_CONFLICT`` (a DISTINCT state from RED — this needs a person to look at both
entries and merge them, never a silent auto-discard). Both carry a plain-language
``operator_message`` describing exactly what to do; every other record's ``operator_message`` is
``None``.

Ledger-attributed run history (Fix 2, A4 post-merge review)
------------------------------------------------------------------------------
``has_state``'s original formula assumed "never accepted" meant "never ran" for a never-accepted
twin. That is unsound: the write-gate's LIVE_BOUNDED path (``write_gate.py``'s ``_declared_entry``
/ ``_enforce_live_funnel``) authorizes a REAL bounded-live write for a merely-DECLARED (not yet
accepted) descriptor entry — the pre-acceptance trial every capability goes through before an
operator ever approves it. A never-accepted twin can therefore still carry real recorded run
history of its own via that path, persisted in
``security/invocation_ledgers/*.ledger.json`` (``write_gate.PersistentInvocationLedger``).
``_ledger_run_history_for_twin`` asks, of every record in that directory, WHOSE WINDOW IT IS —
and it asks the one decoder, which is the only thing in this package that reads a blast-radius
record. A CURRENT-format record declares its own six-part window identity and re-derives its own
window id from it, so it names its owner outright. An EARLIER-format record declares nothing: it
carries a stored window id and no description of the run, so its owner is established by deriving
a window id from a separate run record's own six inputs and finding it equal to the one the ledger
stores. Two files, two sources, and a digest over all six inputs between them.

THREE ANSWERS, NOT TWO, and the third is the point. A record can belong to this capability, belong
to another one, or belong to somebody this reader cannot establish — and the third is reported as
a state that could not be determined, never as an absence. Only an absence licenses retiring an
identity, and retiring one that carried real runs deletes the only evidence they happened. The
third answer is ordinary rather than exceptional: run records are not durable while blast-radius
records are, so a long-lived project can hold a record that certainly belongs to someone with
nothing left on disk to say who.

TWO RECORD FAMILIES, READ INDEPENDENTLY, because either can be present without the other.
``_run_record_history_for_twin`` asks the separate question the reader above cannot: does any RUN
record on disk declare that it was approved for this exact id? An approval is filed under the
identity it was granted for, and it survives — or is lost — independently of whether a gated
operation ever wrote a blast-radius record for it. Reading only the blast-radius family and
returning as soon as THAT directory turned out to be absent is how "there is no directory of that
kind" came to be reported as "nothing of any kind ever ran", for a twin whose own approved run,
carrying an applied and verified change, was on disk the whole time. The two are composed by the
caller into one ``has_state`` verdict, exactly like the acceptance flag, the pause marker, the
queued migration and the acceptance-audit log already are — one evidence source per function.

AND THE BOUND ON ALL OF IT, because the retirement sentence is an operator-facing claim. Both
families are joins on a DECLARED id, so what they establish is "nothing on disk records history
under this exact name" — not "nothing ever ran". The sanctioned trial driver mints no run record
and, unless its caller hands it a durable one, counts its blast radius in memory, so a trial can
complete leaving nothing on disk that names the capability it ran for; its own durable journal
records units and their states, not whose they were. The sentence says what was checked.

WHAT WAS RETIRED, because the surface it read is not an identity. This check used to match the
earlier format's per-operation key — ``f"{op.surface}::{op.op_kind}"`` — against the twin's ``id``
or its descriptor ``name``. ``op.surface`` names the external place a write lands, is chosen by
whatever built the operation, and is legitimately many-to-one across capabilities; the write-gate
lookups (``_covering_entry``, ``_declared_entry``, ``resolve_effective_cap``) never consult it when
selecting which descriptor entry authorized a write. On the one real operator estate this was
measured against it equalled neither the capability's id nor its descriptor name, so a capability
with 26 finalized runs and 13 records holding 25 spent units reported no run history and no error.
Not a warning and not a degraded answer: a confident false one, in the direction that discards
evidence.

A missing/absent file (nothing yet written) is a NORMAL, non-error input for
every one of these checks — it is only an EXISTING-but-unreadable/malformed
file that signals ``state_read_error`` or the descriptor-enumeration sentinel
below; "absent" and "unreadable" are deliberately never conflated (the same
distinction ``write_gate._load_paused_op_kinds`` draws between a genuinely
absent marker directory and an inaccessible one).

Descriptor-enumeration degradation (xvendor Fix B)
------------------------------------------------------------------------------
``_load_descriptor_entries`` reads and parses
``security/capability_descriptors.json`` exactly ONCE per ``check_capabilities``
call (Fix 1, A4 post-merge review — see its own docstring); ``_load_descriptor_ids``
and ``_load_descriptor_accepted`` are pure derivations over that single parsed
result, never independent readers of the file (see "Enumeration" below). If
that file EXISTS but cannot be read or parsed, this module does NOT silently
resolve to the empty set — doing so would DROP a descriptor-only capability
(one with no source file, so it is enumerated ONLY via the descriptor set)
from the result entirely: a false all-clear, not a red flag, for exactly the
capability this checker exists to protect against inviting the operator into.
Instead ``check_capabilities`` inserts one additional sentinel record, keyed
``SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID``, with ``health: "red"`` — so an
agent reading this module's output sees the health check ITSELF is degraded,
never a false all-clear for the capabilities it could still enumerate from
disk.

AST-first, import-second (the side-effect-safety ordering this module exists
to get right)
------------------------------------------------------------------------------
A retired-surface capability that references the raw kernel write primitive
(``run_operation``) trips ``external_write.scan``'s
``raw_run_operation_reference`` rule (CAPABILITY zone) even though the SAME
file might raise an ImportError if actually imported (e.g. a stale relative
import, a renamed dependency). Importing a module runs its module-scope code
— including any side effect a retired/compromised capability's top level
might perform. So this module NEVER imports a capability whose source is
already scanner-RED: the deterministic AST scan runs first, and an import is
attempted ONLY for a capability that scanned clean. This is not a performance
optimization; it is a safety ordering (see ``check_capabilities`` below).

The import itself then runs in an ISOLATED SUBPROCESS (``sys.executable -c``),
never in this process — a broken OR merely unexpected capability module must
never be able to crash, hang, or otherwise disturb the process running this
health check. The subprocess is given a bounded timeout, a controlled ``cwd``
(the project root — capability modules are written assuming they run from
there) and a controlled ``PYTHONPATH`` (the project's own
``agents/lib``, since a capability module imports ``external_write.*``
relative to that directory), and its stderr is captured (discarded here, but
never allowed to propagate as a crash in THIS process).

Enumeration — the union, not either set alone
------------------------------------------------------------------------------
A capability can exist in the machine-readable descriptor set
(``security/capability_descriptors.json`` — every DECLARED capability,
`accepted` flag varying, mirroring ``write_gate.load_descriptor_set``'s own
"holds the FULL set" discipline) without a source file (e.g. removed on disk
but never un-declared), or as a source file
(``agents/capabilities/<capability_id>_capability.py``) without a descriptor
entry (e.g. add-capability wrote the code before the descriptor step ran).
Checking only one side would silently miss the other half of a real broken
state, so this module enumerates the UNION of both, keyed by capability_id —
a capability_id present in ONLY the descriptor set (no source file to scan or
import) is reported RED (not importable, not scanner-clean — there is nothing
on disk to positively verify either property against), never silently
skipped.

Reconcile-on-read (Task A2, F-70's crash-safety half)
------------------------------------------------------------------------------
Task A1 folded ``lifecycle_state.reconcile_state`` into the NORMAL accept path
(``operator_acceptance.record_operator_acceptance``), so an accept that
completes cleanly never leaves a stale ``paused_live_write`` marker behind.
But a crash BETWEEN that accept write and its own reconcile call (or any
other drift — a marker hand-restored from a backup, a partially-applied
upgrade) can still orphan a marker for a capability that is, in the SSOT
(``descriptor.accepted``), genuinely accepted. Nothing that only ever READS
health would ever clear that marker, so the capability would report
paused/red forever until an operator/agent happened to run a hand reconcile.

``check_capabilities_with_self_heal`` is the fix: it is a SEPARATE function
from ``check_capabilities`` (not a parameter on it) that best-effort
self-heals every capability with a real source file on disk — via
``lifecycle_state.reconcile_state``, fail-safe, never raising — BEFORE
delegating to ``check_capabilities`` for the actual composite read. This is
deliberately not folded into ``check_capabilities`` itself:
``lifecycle_state.check_completion`` calls ``check_capabilities`` directly and
is explicitly documented as READ-ONLY / never-writing (see that function's own
module-section docstring, "No mutation — a check that changes what it is
checking is not a check"); giving ``check_capabilities`` itself a write side
effect, even opt-in, would put that guarantee at risk for every existing and
future caller. ``check_capabilities_with_self_heal`` is for the ACTUAL read
path an agent runs before inviting the operator into a capability
(``operating_discipline.md``'s rule, and this module's own CLI entrypoint
below) — the one place this fix is intended to act.

FAIL-SAFE ON THE WRITE (design nuance, required): ``reconcile_state`` is
itself a WRITE — it can clear a marker or close a migration-queue entry. A
READ must never become a hard error just because the write it attempts along
the way could not complete (a read-only filesystem, an unresolvable identity,
a corrupted descriptor/queue file). Every reconcile attempt here is wrapped so
NOTHING it raises ever propagates — see ``_attempt_self_heal``. On a failed
attempt, the health read that follows simply reports whatever is ACTUALLY on
disk afterward (still paused/orphaned, honestly), never a fabricated "healed"
state that did not actually happen.

Stdlib only — no third-party dependencies (this module ships into the
operator's own runtime, agents/lib/external_write/).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

# sys.path bootstrap: mirrors scan.py's own convention so this module also
# works if ever run/imported in a context where the ``external_write``
# package's parent (``agents/lib``) is not already on sys.path (e.g. invoked
# as a standalone script rather than imported as part of the package).
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write import scan  # noqa: E402
from external_write import run_envelope  # noqa: E402
# THE ONE READER OF A BLAST-RADIUS RECORD, imported rather than re-implemented.
# Whether a record can be read, which format it is in, whether its identity holds
# up and whose window it belongs to are all decided in exactly one place. This
# surface used to answer the last of those itself, from a per-operation key the
# record's writer no longer produces, with a rule that disagreed with the
# decoder's about which records are readable at all -- two readers of one map.
from external_write import write_gate  # noqa: E402
# DISCOVERY, and the single home of every instruction this surface hands over.
#
# `trial_journal` carries the read-only scan of the durable trial records a killed
# process leaves behind; `state_actions` carries the declared way out of each state
# it (and the bespoke-writer view below) can report. Neither instruction is written
# here: two independently-authored copies of the same operator-facing guidance is a
# recorded finding in this package, and this surface held one of them.
from external_write import state_actions  # noqa: E402
from external_write import trial_journal  # noqa: E402
# The durable record of an entrypoint pause guard FIRING -- a scheduled run that was
# stopped, in a project where the guard's own message goes to a log nobody reads.
# This surface is the delivery; the record is what makes the delivery possible. The
# scan it exposes is strictly READ-ONLY, which matters here specifically: this
# module's read path self-heals other state, and if it healed THIS the act of
# looking would destroy the evidence of the harm.
from external_write import suppressed_invocation  # noqa: E402
# (Cut 1.5 / v0.19.0, Task A -- V15-3 keystone) the ONE canonical open-bespoke-writer-bypass
# predicate, consumed by overall_status below to forbid normal status PROJECT-WIDE on any open
# bespoke-writer entry. Stdlib-only, imports nothing from this package -- no import cycle.
from external_write import _ext_write_state  # noqa: E402
from external_write.capability_identity import (  # noqa: E402
    build_capability_index,
    IdentityResolutionError,
    normalize_capability_id,
)
from external_write.lifecycle_state import (  # noqa: E402
    acceptance_hash_is_stale,
    is_retrial_family_entry,
    PROJECT_RECONCILE_INDETERMINATE,
    ProjectReconcileResult,
    reconcile_project,
    reconcile_state,
    ReconcileStateError,
)
# The operator's terminal keep-disabled decision: the records, the join that decides whether
# one still binds, and the ONE renderer of the command that records one. Imported rather than
# re-derived — this surface must not carry a second opinion about whether a decision is
# settled, and it must never compose that command itself. It imports `lifecycle_state`, which
# this module already imports above, and nothing imports this module back, so no cycle.
from external_write import capability_keep_disabled  # noqa: E402
from external_write import operator_decision_log  # noqa: E402
# The ONE spelling of this module's own operator invocation, declared in the manifest because
# `lifecycle_state` names it too and cannot import this module (it is imported BY it). The
# `--overall` flag below is pinned equal to the flag inside that string by test.
from external_write.command_manifest import HEALTH_OVERALL_COMMAND  # noqa: E402

#: The composite session-start status invocation, as an operator is told to run it. Re-exported
#: from the manifest so any surface reaching for it through this module gets the same string.
HEALTH_CLI_COMMAND = HEALTH_OVERALL_COMMAND

#: A capability that is switched OFF BY THE OPERATOR'S OWN TERMINAL DECISION, with nothing
#: outstanding about it. It is NOT green — it does not run, and it is still listed as paused —
#: and it is NOT red, because red means an unresolved problem and this one is resolved: the
#: operator was asked and answered, and the answer was "leave it off". Treating a decided state
#: as an unresolved one is how a session-start report becomes a standing alarm nobody can
#: silence, which is the same alert-fatigue direction that made an operator-unpause command the
#: wrong answer in the first place.
#:
#: It withholds nothing an unresolved state would withhold and grants nothing an accepted one
#: would grant: `accepted` is untouched, the pause marker is untouched, and the write gate reads
#: the marker exactly as before.
HEALTH_OPERATOR_DISABLED = "operator_disabled"


# ---------------------------------------------------------------------------
# Project-root-relative locations this module reads. Every one of these is
# duplicated-by-value from its own canonical owner (never imported across the
# build/runtime boundary — this module is emitted runtime code, the owners
# below are build-side or sibling-runtime modules) and pinned equal to that
# owner BY VALUE in a build-side cross-test in
# scripts/lib/test_capability_health.py (TestPathConstantsAntiDrift) — same
# discipline write_gate.py's PAUSED_MECHANISMS_DIR uses against
# upgrade_reconcile.py's PAUSED_MECHANISMS_DIR_REL, pinned in
# scripts/lib/test_external_write_write_gate.py
# (TestPausedMechanismsDirAntiDrift).
# ---------------------------------------------------------------------------

# Reserved base-descriptor id prefix — DUPLICATED from
# capability_descriptor_registry.BASE_DESCRIPTOR_ID_PREFIX (not importable here) and pinned equal
# by test, exactly as `capability_registration` and `acceptance_ceremony` already do. A base entry
# is a placeholder recording that a built-in op EXISTS and is unaccepted; it is NEVER a real
# capability.
#
# WHY THIS MODULE NEEDED IT, and it is the whole reason the constant is here rather than assumed:
# this was the ONE module in the package without it. It therefore enumerated the three base
# sentinels a fresh writes-back emit writes, found each had no source file, and reported them as
# RED capabilities — so every freshly emitted project read `overall: red` /
# `normal_status_allowed: False` from its first health check. That was not a withheld all-clear
# pending acceptance (`accepted` is never consulted on that branch); it was PERMANENT, because
# `capability_registration` and `acceptance_ceremony` both refuse `__builtin__:` ids BY NAME, so
# no rebuild, trial or acceptance could ever clear it. An operator taught on day one that `red`
# is unactionable is the enabling condition for every narration failure recorded against this
# project — softening a status nobody can act on is a rational response to it.
#
# THE EXEMPTION IS NARROW AND ITS BOUND IS TESTED IN BOTH DIRECTIONS: a base sentinel produces no
# capability record; a REAL declared capability with no source file still reads red. It also does
# NOT touch the coverage gate these sentinels exist to satisfy — that gate reads the descriptor
# file directly and is unaffected by what health enumerates.
BASE_DESCRIPTOR_ID_PREFIX = "__builtin__:"

CAPABILITIES_DIR_REL = "agents/capabilities"
CAPABILITY_FILE_SUFFIX = "_capability.py"
DESCRIPTOR_SET_REL = "security/capability_descriptors.json"
PAUSED_MECHANISMS_DIR_REL = ".wizard/paused-mechanisms"
MIGRATION_QUEUE_REL = "agents/handoffs/pending_migrations.json"

# (Task A4 / F-72) duplicated-by-value from lifecycle_state.ACCEPTANCE_LOG_REL /
# acceptance_ceremony.DEFAULT_AUDIT_LOG_PATH -- pinned equal to lifecycle_state's copy by
# TestPathConstantsAntiDrift.test_acceptance_log_rel_matches_lifecycle_state_constant, the same
# discipline every other path constant in this section already carries. Used ONLY by
# `_has_acceptance_audit_record` (identity-twin classification), never by the acceptance-staleness
# check above (`_capability_acceptance_stale`), which instead calls into `lifecycle_state` directly.
ACCEPTANCE_LOG_REL = "security/capability_acceptance_log.jsonl"

# (Fix 2, A4 post-merge review) duplicated-by-value from write_gate.DEFAULT_LEDGER_DIR -- pinned
# equal by TestPathConstantsAntiDrift.test_ledger_dir_rel_matches_write_gate_default_ledger_dir,
# the same discipline every other path constant in this section already carries. Used ONLY by
# `_ledger_run_history_for_twin` (the identity-twin `has_state` soundness fix -- see the module
# docstring's "Ledger-attributed run history" section): a never-accepted twin can still have real
# run history via the write-gate's LIVE_BOUNDED pre-acceptance trial path, persisted here by
# `write_gate.PersistentInvocationLedger`.
LEDGER_DIR_REL = "security/invocation_ledgers"

# NO COPY OF THE RECORD FORMAT'S TAG LIVES HERE, and its removal is the point rather
# than tidying. One was kept while this module recognised the current record shape
# itself, in order to skip the shape it had no key to attribute. Nothing here
# recognises a record's format any more: the one decoder does, it joins on the same
# declaration, and a second copy of a classification decision is the defect it looks
# like it is protecting against. A test pins that no such copy comes back.

# Bounded so a hung/broken capability import can never hang this checker.
IMPORT_TIMEOUT_SECONDS = 20

# (xvendor Fix B) The sentinel capability_id `check_capabilities` inserts, with
# health "red", when the descriptor set file EXISTS but could not be read or
# parsed -- signaling the health CHECK ITSELF is degraded (enumeration may be
# missing a descriptor-only capability_id) rather than silently reporting a
# false all-clear. See `_load_descriptor_ids` / `_DescriptorEnumerationError`.
SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID = "__capability_health_check_degraded__"


class _DescriptorEnumerationError(Exception):
    """Raised internally by `_load_descriptor_entries` (Fix 1, A4 post-merge review -- the single
    read/parse of the descriptor set; `_load_descriptor_ids` / `_load_descriptor_accepted` are
    pure derivations over its result and can no longer raise this themselves) when the descriptor
    set file EXISTS but could not be read/parsed -- the capability_id union this module enumerates
    from might be missing a descriptor-only capability. Always caught by `check_capabilities`,
    which converts it into the single RED sentinel record
    (`SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID`). Never escapes this module."""

# The subprocess program that attempts the import, path-addressed (capability
# files are not necessarily importable by dotted module name — they live
# under agents/capabilities/, not inside a package this process has already
# imported), via importlib.util rather than a bare ``import`` statement.
_IMPORT_HARNESS = """
import importlib.util
import sys

_spec = importlib.util.spec_from_file_location("_capability_health_probe", {path!r})
if _spec is None or _spec.loader is None:
    sys.exit(1)
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)
"""


def _load_descriptor_entries(project_root: Path) -> List[Dict[str, Any]]:
    """(Fix 1, A4 post-merge review) The SINGLE read+parse of ``security/capability_descriptors.json``
    for one ``check_capabilities`` call. Before this fix, ``_load_descriptor_ids`` and
    ``_load_descriptor_accepted`` each independently opened and parsed the same file -- two reads
    per call of a file that could, in principle, be mutated BETWEEN them (an inconsistent-snapshot
    risk). This function reads it exactly once; ``_load_descriptor_ids`` /
    ``_load_descriptor_accepted`` are now pure derivations over its already-parsed result, never
    independent readers.

    Fail-safe on the genuinely-ABSENT case ONLY: a descriptor set file that
    does not exist yields the empty list — never raises, never crashes the
    checker (mirrors ``write_gate.load_descriptor_set``'s own fail-safe
    discipline, though this module deliberately does not import that runtime
    module — it reads the same file independently so this checker has no
    dependency on the write-gate's own import surface).

    (xvendor Fix B) EXISTING-but-unreadable/malformed is NOT the same as
    absent, and must not silently collapse to the empty set: doing so would
    DROP a descriptor-only capability_id (one enumerated ONLY via this file,
    with no source file on disk) from ``check_capabilities``'s result
    entirely — a false all-clear for exactly the capability this checker
    exists to catch. So this function RAISES ``_DescriptorEnumerationError``
    when the file exists but cannot be read (``OSError`` other than
    ``FileNotFoundError``), is not valid JSON, or is not a JSON array;
    ``check_capabilities`` catches that and inserts a RED sentinel record
    instead of silently under-enumerating. Non-dict entries in an otherwise-valid list are
    silently skipped (mirrors both former readers' own per-entry tolerance) -- the returned list
    contains only dict entries."""
    path = project_root / DESCRIPTOR_SET_REL
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _DescriptorEnumerationError(
            f"descriptor set {path} exists but could not be read: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _DescriptorEnumerationError(
            f"descriptor set {path} exists but is not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise _DescriptorEnumerationError(
            f"descriptor set {path} exists but is not a JSON array")
    return [entry for entry in data if isinstance(entry, dict)]


def _load_descriptor_ids(entries: List[Dict[str, Any]]) -> Set[str]:
    """The set of capability_ids declared in the descriptor set -- a pure derivation over
    ``entries`` (the single already-parsed read from ``_load_descriptor_entries``; see Fix 1, A4
    post-merge review). This function itself can no longer raise -- by the time it is called,
    ``check_capabilities`` has already funneled any read/parse failure into the degraded-sentinel
    record via ``_load_descriptor_entries``."""
    ids: Set[str] = set()
    for entry in entries:
        cap_id = entry.get("id")
        if isinstance(cap_id, str) and cap_id:
            ids.add(cap_id)
    return ids


def _load_descriptor_accepted(entries: List[Dict[str, Any]]) -> Dict[str, bool]:
    """(Task A4 / F-72) capability_id -> accepted (bool) -- a pure derivation over ``entries``
    (the SAME single already-parsed read ``_load_descriptor_ids`` derives from; see Fix 1, A4
    post-merge review -- this and ``_load_descriptor_ids`` are no longer two independent readers
    of the file, just two projections of one parsed list). Used ONLY to classify a descriptor-only
    identity TWIN (see ``_find_identity_twin`` / ``check_capabilities``) as ``pending`` (no
    recorded state) vs. ``identity_conflict`` (``accepted: true`` is itself state) -- a capability
    that HAS a source file never consults this; that branch's health formula is unchanged by this
    task.

    An empty ``entries`` list yields ``{}`` (nothing declared, no accepted flags to report).
    Missing/non-bool ``accepted`` resolves to False (fail-safe: an absent/ambiguous flag is never
    treated as accepted). This function itself can no longer raise -- see ``_load_descriptor_ids``
    above."""
    accepted_by_id: Dict[str, bool] = {}
    for entry in entries:
        cap_id = entry.get("id")
        if isinstance(cap_id, str) and cap_id:
            accepted_by_id[cap_id] = entry.get("accepted") is True
    return accepted_by_id


def _same_id_unaccepted_conflict_ids(entries: List[Dict[str, Any]]) -> Set[str]:
    """(Task 4 / F-2) The set of capability_ids for which the RAW descriptor set carries MORE
    THAN ONE entry sharing that EXACT ``id`` string, with more than one of those entries
    unaccepted (``accepted`` is not literally ``True``).

    This is a DIFFERENT trigger from ``_find_identity_twin`` above: that function finds two
    DIFFERENT id strings that merely NORMALIZE (case/separator-folded) to the same identity;
    this one finds the exact same id string repeated -- a plain data-integrity defect, since
    the registry (``security/capability_descriptors.json``) never enforces ``id`` as a primary
    key. A same-id twin where only ONE entry is unaccepted (the other already ``accepted:
    true``) is not this check's concern -- an accepted entry alongside a stray unaccepted
    duplicate is a different, out-of-scope oddity; this only flags the case where the registry
    itself cannot say which of two-or-more still-pending rows is the real one.

    A pure derivation over ``entries`` (the SAME single already-parsed read every other
    function in this module derives from) -- never a second file read."""
    counts: Dict[str, int] = {}
    for entry in entries:
        cap_id = entry.get("id")
        if isinstance(cap_id, str) and cap_id and entry.get("accepted") is not True:
            counts[cap_id] = counts.get(cap_id, 0) + 1
    return {cap_id for cap_id, count in counts.items() if count > 1}


def _same_id_conflict_message(cap_id: str) -> str:
    """(Task 4 / F-2) Plain-language guidance for a same-id descriptor-twin ``identity_conflict``
    -- distinct wording from ``_identity_conflict_message`` (which explains a NORMALIZED twin,
    two different id spellings). Points at healing the registry, never at an operator-run
    dedup, and never suggests accepting either duplicate row directly."""
    return (
        f'the descriptor set has more than one entry for "{cap_id}" -- the registry does not '
        "enforce this id as unique, and more than one of the duplicate entries is still "
        "unaccepted. This is a data-integrity problem with the registry itself, not a normal "
        f'"which one do you mean" ambiguity -- it needs to be healed at the source (the '
        "duplicate, unaccepted entries removed) before this capability can be accepted. The "
        "next upgrade/reconcile pass heals this automatically; if it persists, review "
        "security/capability_descriptors.json by hand.")


def _find_identity_twin(cap_id: str, canonical_ids: Any) -> Optional[str]:
    """(Task A4 / F-72) Return the OTHER, ALREADY-BUILT canonical capability id (a real
    ``agents/capabilities/<id>_capability.py`` source file exists for it) that ``cap_id``
    normalizes (case/separator-folded, ``capability_identity.normalize_capability_id`` -- reused,
    never a second hand-rolled fold) to the SAME identity as -- or ``None`` if there is no such
    collision. ``cap_id`` itself is excluded from the search (a capability can never be its own
    twin).

    Called ONLY for a capability_id with no source file of its own (``cap_path is None`` in
    ``check_capabilities``) -- this is the "dead identity remnant" shape F-72 found: a stale
    descriptor entry (``"inbox-management"``, hyphen) that was never built, coexisting with the
    canonical, live, already-BUILT capability (``"inbox_management"``, underscore) under a
    different exact spelling. A descriptor-only id with NO twin among the REAL built capabilities
    returns ``None`` and is left completely unchanged by this task -- it stays the existing,
    unconditional-RED "nothing on disk to verify against" treatment (see
    ``TestDescriptorOnlyCapabilityWithNoSourceFile``), because there is no live capability it
    could be merged into or safely retired in favor of."""
    normalized_cap = normalize_capability_id(cap_id)
    for other in canonical_ids:
        if other == cap_id:
            continue
        if normalize_capability_id(other) == normalized_cap:
            return other
    return None


def _has_acceptance_audit_record(project_root: Path, capability_id: str) -> Tuple[bool, bool]:
    """(Task A4 / F-72) Returns ``(has_record, read_error)``: ``has_record`` is True iff the
    acceptance-audit log (an append-only JSONL, ``acceptance_ceremony``'s own write target) has
    ANY line whose ``capability_id`` equals ``capability_id`` exactly. Used ONLY to classify a
    descriptor-only identity TWIN (see ``_find_identity_twin``) as carrying real history
    (``identity_conflict``) rather than being safely tombstone-eligible (``pending``).

    An ABSENT log is normal: ``(False, False)`` -- nothing has ever been accepted, for this id or
    any other. An EXISTING-but-unreadable file sets ``read_error=True`` (folded into the twin's
    ``has_state`` verdict by the caller, exactly like every other state-read failure in this
    module -- never silently "no record"). A malformed INDIVIDUAL line is skipped, not treated as
    a whole-file read error -- mirrors ``lifecycle_state._read_latest_acceptance_record``'s own
    per-line tolerance (this module reads the file independently rather than importing that
    private helper -- every emitted-runtime reader here is self-contained, see the module's own
    "Stdlib only" convention).

    DELIBERATELY NOT REPUDIATION-AWARE, and that is a decision rather than an oversight. The
    acceptance log also carries repudiation events now, and every reader whose question is "is
    this acceptance CURRENT" routes through ``acceptance_ceremony.reduce_acceptance_log``, so a
    withdrawal changes those readers' answers. This one asks a DIFFERENT question -- "did this id
    ever carry real acceptance history" -- and a repudiated acceptance is still real history: the
    twin genuinely did hold live authorization once. Reducing here would answer False for such a
    twin and make it look safely tombstone-eligible, which is the opposite of true. The answer
    stays "yes, there is history", and a test pins that it does."""
    path = project_root / ACCEPTANCE_LOG_REL
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, False
    except OSError:
        return False, True
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("capability_id") == capability_id:
            return True, False
    return False, False


def _verified_run_scopes(project_root: Path) -> List[write_gate.LedgerScope]:
    """Every run record on disk, as the six-part blast-radius window identity it declares.

    WHY THE RUN RECORDS AT ALL, when the reader is asking about a ledger. An EARLIER-FORMAT
    blast-radius record carries a stored window id and no description of the run, so it
    cannot show whose it is; the only evidence of ownership that format admits is a window
    id DERIVED from a run record's own six inputs matching the id the ledger stores. Two
    files, two sources — and the derivation is a digest over all six inputs, so a run record
    cannot be edited into claiming somebody else's ledger without inverting it.

    NOT FILTERED ON SPENDABILITY, and that is measured rather than assumed: on the operator
    estate this was checked against, 26 of 26 run records are FINALIZED and therefore NOT
    spendable, so a filter on spendability would have attributed nothing at all there.
    Spendability is about whether a run may still write; this asks who a record belonged to,
    which a closed run answers as well as an open one.

    FAIL-SOFT ON PURPOSE, because of what the caller does with silence. The survey below
    reports an unreadable directory or file rather than raising, and a run record this
    cannot read simply is not in the returned set — which makes some ledger record
    unattributable, which the caller reports as a state it could not determine.

    THAT CHAIN HAS A BREAK IN IT, AND IT IS COVERED SOMEWHERE ELSE RATHER THAN HERE. It
    only degrades to "I cannot tell" if there is a ledger record left to be unattributable;
    on a project holding none, an unreadable run record made nothing unattributable and the
    answer came back as an absence. ``_run_record_history_for_twin`` reads the same survey
    for the other question — whose approvals are on disk — and reports what the survey could
    not establish directly, so the missing half is answered by the reader whose question it
    belongs to rather than by widening this one into a second one."""
    survey = run_envelope.survey_run_envelopes(str(project_root))
    envelope_dir = os.path.join(str(project_root), run_envelope.DEFAULT_ENVELOPE_DIR)
    scopes: List[write_gate.LedgerScope] = []
    for summary in survey.summaries:
        envelope = run_envelope.load_run_envelope(summary.run_id, envelope_dir=envelope_dir)
        try:
            scopes.append(envelope.ledger_scope)
        except ValueError:
            # A run record missing part of its identity cannot name a window. The
            # scope refuses to exist rather than hashing a half-empty identity into
            # a plausible-looking digest, and that refusal is the right answer here:
            # this run corroborates nothing.
            continue
    return scopes


def _owner_named_by(decode: Any, scope: Optional[write_gate.LedgerScope]) -> Optional[str]:
    """The capability_id one decode of one blast-radius record establishes, or None if that
    decode establishes nobody. ``scope`` is the run identity that decode was given, if any.

    THE TWO WAYS A RECORD CAN NAME ITS OWNER, and they are different in kind:

      * THE CURRENT FORMAT DECLARES IT. The record carries the whole six-part identity and
        re-derives its own window id from it, so a reader with no run record in hand still
        learns whose it is, and learns it from a value the record states rather than from
        anything incidental to it. That identity is corroborated by nothing outside the
        record — which is exactly why it may answer "has this capability run" and may never
        stand behind a write. This function is only ever asked the first question.
      * THE EARLIER FORMAT DECLARES NOTHING. It reports what it says was set aside and, with
        it, whether anybody established WHOSE it is — RECOMPUTED when the reader derived a
        window id from a verified run's own inputs and the record's stored id equalled it,
        UNESTABLISHED when there was no run to derive anything from. Both arrive under the
        SAME refusal condition, so keying on the condition would attribute a record that
        names nobody to whichever capability happened to be asking. The identity verdict is
        what is joined on.

    A file that is absent by the time it is read names nobody: something listed it a moment
    ago, so its disappearance is not evidence that nothing ran in it."""
    if decode.decoded:
        state = decode.state
        if state.verification_status == write_gate.LEDGER_STATUS_ABSENT_FILE:
            return None
        record_scope = state.scope
        if record_scope is None:
            # No status that carries an identity reaches here without one; a future
            # status that carries none resolves to "could not determine" rather than
            # to an answer this reader made up.
            return None
        return record_scope.capability_id
    if scope is None:
        # An earlier-format record holds no identity to return. The name below comes
        # from the run record that recognised it, so with no run in hand there is
        # nothing this could answer WITH, let alone answer.
        return None
    history = decode.refusal.legacy_history
    # THE IDENTITY VERDICT IS READ, NOT INFERRED FROM HAVING PASSED A RUN IN. Today the
    # decoder reports RECOMPUTED whenever it was given a run to recompute against, so
    # this comparison cannot currently disagree with the condition beside it -- and it
    # is written this way anyway, because "I supplied a scope, therefore the identity
    # was established" is a conclusion about the decoder's internals drawn from this
    # function's own arguments. The verdict is a value the decoder states; a reader that
    # inferred it instead would attribute silently and wrongly the day the decoder gains
    # an arm that reads a record cleanly without establishing whose it is.
    if (decode.refusal.condition == write_gate.LEDGER_REFUSAL_SCHEMA_LEGACY_V1
            and history is not None
            and history.identity_status == write_gate.LEDGER_LEGACY_IDENTITY_RECOMPUTED):
        return scope.capability_id
    return None


def _ledger_record_owner(path: Path,
                         run_scopes: Sequence[write_gate.LedgerScope]) -> Optional[str]:
    """Which capability's window this ONE blast-radius record belongs to, or None if that
    could not be established from what is on disk.

    Read through the one decoder, once with no run identity in hand — which is enough for a
    record that describes itself — and then, only if that established nobody, against each
    run record in turn until one recognises it. The join is on the identity the record
    VALIDATES, never on the file's name: on every record of the real operator estate the
    file stem equals the stored window id, but the same act wrote both, so they agree by
    construction and comparing them establishes only which file to open.

    A record the first read refuses can still be recognised by a run record: the earlier
    format has nothing to check its stored id against until one is supplied. A record in the
    current format that refused with no run identity in hand refuses with one too — every
    check it failed comes before the run-identity comparison — so the loop simply finds
    nobody for it, which is the honest answer for a damaged record."""
    owner = _owner_named_by(
        write_gate.decode_ledger_file(str(path), expected_scope=None), None)
    if owner is not None:
        return owner
    for scope in run_scopes:
        owner = _owner_named_by(
            write_gate.decode_ledger_file(str(path), expected_scope=scope), scope)
        if owner is not None:
            return owner
    return None


def _ledger_run_history_for_twin(project_root: Path,
                                 capability_id: str) -> Tuple[bool, bool]:
    """Returns ``(has_run, undetermined)``: ``has_run`` is True iff some persisted
    blast-radius record (``security/invocation_ledgers/*.ledger.json`` —
    ``write_gate.PersistentInvocationLedger``'s own write target) belongs to a window
    ``capability_id`` opened. Used ONLY to classify a descriptor-only identity TWIN (see
    ``_find_identity_twin``) as carrying real history (``identity_conflict``) rather than
    being safely tombstone-eligible (``pending``) — see the module docstring's
    "Ledger-attributed run history" section for why a never-accepted twin can still have
    real run history via the write-gate's LIVE_BOUNDED pre-acceptance trial path.

    ATTRIBUTION IS NO LONGER A HEURISTIC OVER A NAME, and the two answers it now gives are
    different in strength, which is stated here rather than averaged into one sentence:

      * A CURRENT-FORMAT record's owner is the identity THE RECORD DECLARES, checked for
        internal consistency (its own six-part identity must re-derive the window id it
        files itself under) and corroborated by nothing outside the record. That is enough
        to answer this question and is explicitly not enough to authorize a write — which
        this function never does, and could not: it reads no count and returns no number.
      * An EARLIER-FORMAT record's owner is established by RECOMPUTATION against a separate
        run record, which is a real join between two independent files.

    What is gone is the guess this used to make: the earlier format's per-operation key was
    ``f"{op.surface}::{op.op_kind}"``, and ``op.surface`` is the outside system's name,
    chosen by whatever built the operation. On the one real operator estate this was
    measured against, that name equalled neither the capability's id nor its descriptor
    ``name``, so a capability with 26 finalized runs and 13 records holding 25 spent units
    reported no run history and no error — a confident false answer in the direction that
    destroys evidence. The descriptor ``name`` is no longer consulted at all; it is a
    human-readable label, and joining a capability identity against one is the kind of raw
    string join every trust-critical consumer in this package is forbidden.

    THE FAIL DIRECTION, DECIDED AND STATED. "I could not determine whose this is" and "there
    is no history" are different findings, and only the second may retire an identity. A
    record whose owner could not be established therefore sets the SECOND element — the same
    signal every other unreadable state file in this module raises, and the caller folds it
    into the twin's ``has_state`` exactly the same way, so the twin is held for a person to
    look at rather than silently discarded. This is reachable in normal operation and not
    only under damage: run records are not durable while blast-radius records are, so a
    long-lived project can hold a record that certainly belongs to someone with nothing left
    on disk to say who. The cost is a stale descriptor entry that cannot be auto-retired;
    the cost of the other direction is deleting the only evidence that runs happened.

    An ABSENT ledger directory is normal: ``(False, False)`` — nothing has ever run, for
    this id or any other, and this is the shape of every freshly built project. An
    EXISTING-but-unlistable directory sets the second element, because an existing directory
    nobody can list is not evidence that it is empty.

    THE MATCH ON THE ESTABLISHED IDENTITY IS EXACT, never case- or separator-folded. Two
    spellings of one identity is precisely the shape this classification exists to resolve,
    so folding them here would hand every twin its canonical sibling's history and no twin
    could ever be retired. The question is whether THIS spelling ran."""
    ledger_dir = project_root / LEDGER_DIR_REL
    try:
        # The lock file the ledger takes per window is zero bytes and sits in this same
        # directory, one per record. Reading one as a record would report every project
        # that has ever run a single operation as damaged, so only records are read.
        names = sorted(p.name for p in ledger_dir.iterdir()
                       if p.name.endswith(write_gate.LEDGER_FILE_SUFFIX))
    except FileNotFoundError:
        return False, False
    except OSError:
        return False, True

    run_scopes = _verified_run_scopes(project_root)
    undetermined = False
    for name in names:
        owner = _ledger_record_owner(ledger_dir / name, run_scopes)
        if owner is None:
            undetermined = True
            continue
        if owner == capability_id:
            return True, undetermined
    return False, undetermined


def _run_record_history_for_twin(project_root: Path,
                                 capability_id: str) -> Tuple[bool, bool]:
    """Returns ``(has_run, undetermined)``: ``has_run`` is True iff some run record on
    disk (``security/run_envelopes/``) was approved for ``capability_id`` — the identity
    the record itself DECLARES. Used ONLY to classify a descriptor-only identity TWIN
    (see ``_find_identity_twin``), as one more state signal beside the acceptance flag,
    the pause marker, the queued migration, the acceptance-audit record and the
    blast-radius records; the caller folds all of them into one ``has_state`` verdict.

    WHY THIS IS A SECOND SIGNAL AND NOT PART OF THE BLAST-RADIUS ONE. They are different
    records answering the same question independently, and either can be present without
    the other: a project can hold a run record whose blast-radius record was never
    written (an approval that never reached a gated operation) and can hold a
    blast-radius record whose run record has since rotated away. Reading one and
    returning before the other was reached is how "there is no directory of THAT kind"
    became "nothing of any kind ever ran" — the answer that licenses discarding an
    identity. One evidence source per function, composed by the caller, is this module's
    existing shape for exactly that reason.

    THE JOIN IS THE EXACT DECLARED ID, never case- or separator-folded, for the same
    reason the blast-radius join is: two spellings of one identity is what this
    classification exists to resolve, so folding them would hand every twin its
    canonical sibling's runs and no twin could ever be retired.

    AN ABSENT run-record directory is the one sound absence: ``(False, False)`` — no run
    was ever approved, for this id or any other, and that is the shape of every freshly
    built project. Anything the survey could not read sets the SECOND element instead: a
    directory nobody can list, a record that is not readable JSON, or a record that
    declares no identity at all. A record that exists and names nobody could be this
    twin's, so reading it as "not this one" is the direction that discards evidence."""
    survey = run_envelope.survey_run_envelopes(str(project_root))
    for summary in survey.summaries:
        if summary.capability_id == capability_id:
            return True, False
    # ``fully_established`` is the survey's own account of whether every record on disk
    # was read -- read from it rather than re-derived here, so there is one definition
    # of "the survey is a floor, not a census". A summary carrying no identity is the
    # third way it can be a floor: the record WAS read, and it still names nobody.
    undetermined = (not survey.fully_established
                    or any(not s.capability_id for s in survey.summaries))
    return False, undetermined


def _tombstone_eligible_message(cap_id: str, twin_of: str) -> str:
    """(Task A4 / F-72) Plain-language guidance for a ``pending`` identity twin -- safe to retire
    (tombstone), never RED, because it has no recorded history of its own.

    WHAT THIS SENTENCE MAY CLAIM, AND WHY IT NO LONGER CLAIMS MORE. It used to say the
    entry had "no recorded run of any kind — including a bounded live-write trial". No
    reader here can establish that, and the clause named the one case that leaves the
    least behind: the sanctioned trial driver mints no run record and, unless its caller
    supplies a durable one, counts its blast radius in memory — so a trial can complete
    leaving nothing on disk that names the capability it ran for. The trial's own durable
    journal records units and states, not which capability they belonged to, so it cannot
    close the gap either. What IS established is a join on this entry's own name over the
    records that carry one, and the sentence says that instead. Retiring the entry does
    not delete any of those records; what it discards is the name they would be found
    under."""
    return (
        f'"{cap_id}" is a leftover descriptor entry for the same capability as "{twin_of}" -- '
        "they differ only by letter case or a hyphen/underscore. It was declared but never built "
        "and never accepted, and nothing on disk records any history under this exact name: no "
        "acceptance, no queued migration, no pause, and no approved run or record of work done "
        f'under this exact name. It is safe to retire (tombstone) "{cap_id}"; "{twin_of}" is the '
        "real, live capability going forward.")


def _identity_conflict_message(cap_id: str, twin_of: str) -> str:
    """(Task A4 / F-72) Plain-language guidance for an ``identity_conflict`` identity twin --
    blocked, never silently discarded, because it carries recorded history of its own or
    because this check could not establish that it does not.

    THE LIST IN THIS SENTENCE NAMES EVERY WAY THIS STATE IS REACHED, including the one where
    nothing was found and nothing could be ruled out either. That arm was always reachable --
    any unreadable state file lands here -- and it is reachable in ordinary operation now that
    a blast-radius record whose run record is gone resolves to "could not be established". A
    sentence listing only the four positive findings tells an operator their entry carries a
    flag or a marker it may not carry."""
    return (
        f'"{cap_id}" and "{twin_of}" are the SAME capability identity, spelled two different '
        "ways -- a letter-case or hyphen/underscore difference. But unlike a clean, "
        f'never-touched duplicate, "{cap_id}" carries its own recorded history (an acceptance '
        "flag, a queued migration, a pause marker, an acceptance-audit record, or a recorded "
        "run) -- or some of that could not be read, so it cannot be shown to be clean. Either "
        f'way it cannot simply be discarded. This needs a person to look at both "{cap_id}" '
        f'and "{twin_of}" and merge them into one -- decide which spelling is the real one '
        "going forward, and fold the other one's history into it.")


def _capability_source_files(project_root: Path) -> Dict[str, Path]:
    """capability_id -> source file path, for every
    ``agents/capabilities/<capability_id>_capability.py`` on disk. Fail-safe:
    an absent capabilities directory yields the empty dict."""
    cap_dir = project_root / CAPABILITIES_DIR_REL
    found: Dict[str, Path] = {}
    if not cap_dir.is_dir():
        return found
    for path in sorted(cap_dir.glob(f"*{CAPABILITY_FILE_SUFFIX}")):
        if not path.is_file():
            continue
        cap_id = path.name[: -len(CAPABILITY_FILE_SUFFIX)]
        if cap_id:
            found[cap_id] = path
    return found


#: The pause marker pair, and which half of it means what. ONE spelling of these two
#: suffixes; every reader below takes them from here.
#:
#: ``.pause`` is the half the inserted entrypoint guard's own ``[ -e ]`` test reads,
#: so it alone decides whether an invocation is actually stopped. ``.json`` is the
#: state record other surfaces parse. The distinction is load-bearing for the
#: suppression surface: keyed on the pair, that surface kept asserting a run was
#: "still switched off" after the ``.pause`` had been removed and the wrapper had in
#: fact resumed -- a false operator-facing claim produced by following its own
#: instruction. Per-capability health still keys on the PAIR, because for that
#: question either file existing means the mechanism is not in a clean state.
PAUSE_MARKER_SUFFIXES: Tuple[str, ...] = (".pause", ".json")
GUARD_READ_MARKER_SUFFIXES: Tuple[str, ...] = (".pause",)


def _is_paused(project_root: Path, capability_id: str,
               suffixes: Tuple[str, ...] = PAUSE_MARKER_SUFFIXES,
               ) -> Tuple[bool, bool]:
    """Returns ``(paused, read_error)``. ``paused`` is True iff an
    upgrade-reconcile safe-pause marker exists for ``capability_id`` —
    either the bare ``.pause`` sentinel or the ``.json`` pause-state record
    (either one existing is sufficient; this module does not need to parse
    the JSON to know the mechanism is paused). ``read_error`` is True iff a
    marker path EXISTS but could not be positively verified as a normal
    paused/absent signal (e.g. permission-denied, or a ``.json`` path of the
    wrong shape) — a case that must NOT be silently treated as "not paused":

    (xvendor Fix B) the prior implementation used ``Path.is_file()``, which
    INTERNALLY SWALLOWS ``PermissionError``/``OSError`` and returns ``False``
    on any stat failure — indistinguishable from a genuinely-absent marker,
    so an existing-but-unreadable pause marker silently read as "not paused"
    (fail-OPEN). This stat-based check distinguishes the two:
    ``FileNotFoundError`` is the only genuinely-absent signal (fine, not an
    error); any other ``OSError`` sets ``read_error`` and the caller
    (``check_capabilities``) folds it into the RED verdict rather than
    guessing "not paused".

    (xvendor round-2, R2-3) SHAPE handling differs by suffix, and is itself
    fail-closed:
      * ``.pause`` — this module's own writer (``upgrade_reconcile.
        _safe_pause_entrypoint`` / ``_write_paused_live_write_state``) always
        creates it as an empty REGULAR file, but the entrypoint wrapper this
        marker gates checks for it with a plain shell ``[ -e ... ]`` test —
        which pauses on ANY existing path, regardless of shape. So ANY
        existing ``.pause`` path — regular file, directory, or anything
        else — is treated as a positive pause signal here too, matching the
        wrapper's own check exactly. The prior ``stat.S_ISREG``-only gate
        silently read a ``.pause`` marker that existed as a directory (the
        wrong shape — never legitimately written that way) as "not paused":
        a false green for a capability the wrapper itself would refuse to
        run.
      * ``.json`` — this is a STATE RECORD this module (and write_gate's
        runtime deny-branch) actually parses; an existing path of the wrong
        shape (not a regular file) is not a genuine pause-state record and
        not a genuinely-absent marker either — it is unreadable/malformed
        state, so it is folded into ``read_error`` (forces RED) rather than
        silently treated as absent."""
    paused_dir = project_root / PAUSED_MECHANISMS_DIR_REL
    read_error = False
    for suffix in suffixes:
        marker = paused_dir / f"{capability_id}{suffix}"
        try:
            st = os.stat(str(marker))
        except FileNotFoundError:
            continue
        except OSError:
            read_error = True
            continue
        if suffix in GUARD_READ_MARKER_SUFFIXES:
            # Any EXISTING path counts as paused, regardless of shape (see
            # docstring) — mirrors the wrapper's own `[ -e ]` check.
            #
            # Bound to the constant, not re-spelled. The literal ".pause" sat here
            # eight lines under a comment claiming "ONE spelling ... every reader
            # below takes them from here", and it is load-bearing: changing the
            # constant's spelling would have silently routed every existing marker
            # into the `.json` branch below, which applies a different shape rule.
            return True, read_error
        if stat.S_ISREG(st.st_mode):
            return True, read_error
        # ".json" of the wrong shape: existing but not a genuine state
        # record — force red via read_error, never silently "not paused".
        read_error = True
    return False, read_error


def _settled_keep_disabled_ids(project_root: Path) -> Set[str]:
    """The capability ids whose waiting decision the operator has terminally settled.

    FAIL-CLOSED BY EMPTINESS, and that is the whole of it. An existing-but-unreadable decision
    store resolving to the EMPTY set leaves every capability exactly as red as it was before
    this existed. There is no direction in which an unreadable store makes something wrongly
    green.

    ★ THE SENTENCE THAT USED TO BE HERE IS CORRECTED RATHER THAN DELETED. It read: *"This set
    can only ever REMOVE a red verdict — never add a green one."* The first half no longer
    holds. This set now also turns a **green** verdict into ``operator_disabled``, for a
    capability the operator settled off whose pause marker is absent — previously that
    capability read green, because the verdict arm required marker presence as well as the
    decision. The direction is CONSERVATIVE (nothing becomes green that was not; something
    stops being green that should not have been), and the emptiness guarantee above is
    unchanged: an unreadable store still yields the empty set and still cannot green anything.
    Corrected in place because the next reader, finding the comment and the code disagreeing,
    would otherwise restore the marker conjunct to make the comment true again.

    ★ IT DELIBERATELY DOES NOT RAISE A read_error, AND THAT IS A CORRECTION MEASURED RATHER
    THAN ASSUMED. It did, at first, folded into every capability's ``state_read_error``. A
    mutation probe showed the fold was inert (the emptiness above already covers the case) --
    and then showed what it was NOT inert about: one unparseable file turned an unrelated,
    perfectly healthy capability RED, because this value is computed once per call and OR'd
    into every record. A fail-closed check whose input set is one file must not be able to
    brick a whole project's health read.

    The unreadability is NOT swallowed: ``overall_status`` reports it on
    ``capability_decision.read_error``, scoped to the surface it is actually about."""
    # ★ THIS NOW READS THE ONE DECISION READER, NOT A STORE. Two independent stores with two
    # independent readers and no supersession between them meant both could bind to one
    # capability at once, and each surface answered from its own half. The reducer is the single
    # authority on DIRECTION, so this asks it rather than reading half the truth.
    #
    # ONE CONSEQUENCE IS VISIBLE HERE AND IT IS CONSERVATIVE: a capability with opposed decisions
    # on file is NOT terminally settled, so it leaves this set -- which un-suppresses its
    # pending-migration notice. Same direction this function's own note above sanctions: nothing
    # becomes green that was not, and something stops being green that should not have been.
    #
    # THE FAIL-CLOSED-BY-EMPTINESS PROPERTY IS UNCHANGED. The reducer reports an unreadable store
    # on a SCOPED field and never withholds project-wide status from it, so an unreadable store
    # still resolves to the empty set here rather than becoming a whole-project verdict -- which
    # is the exact fold the note above records as having turned an unrelated healthy capability
    # red.
    try:
        return set(operator_decision_log.project_decisions(str(project_root)).decided_off_ids)
    except capability_keep_disabled.CapabilityKeepDisabledError:
        return set()


def _is_pending_migration(project_root: Path, capability_id: str,
                          settled_ids: Optional[Set[str]] = None) -> Tuple[bool, bool]:
    """Returns ``(pending, read_error)``. ``pending`` is True iff
    ``agents/handoffs/pending_migrations.json`` carries an entry whose
    ``mechanism_id`` (or, defensively, ``capability_id``) equals
    ``capability_id``. An ABSENT queue file is a normal, non-error input:
    reads as ``(False, False)`` — nothing has ever been queued.

    (xvendor Fix B) an EXISTING queue file that is unreadable or malformed
    is NOT the same as absent, and must not silently collapse to "not
    pending" (fail-OPEN — the prior implementation folded both cases into a
    bare ``False``, and this field feeds directly into the RED/GREEN
    verdict). Such a file returns ``read_error=True``; the caller
    (``check_capabilities``) folds that into the RED verdict rather than
    guessing "no pending migration". This is best-effort enrichment on top
    of the entrypoint-level safe-pause (``_is_paused``), not the sole gate,
    but a read failure here must never present as a clean bill of health."""
    path = project_root / MIGRATION_QUEUE_REL
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, False
    except OSError:
        return False, True
    try:
        data = json.loads(text)
    except ValueError:
        return False, True
    if not isinstance(data, list):
        return False, True
    for entry in data:
        if not isinstance(entry, dict):
            continue
        if entry.get("mechanism_id") == capability_id or entry.get("capability_id") == capability_id:
            # A re-trial entry the operator has TERMINALLY SETTLED is no longer a decision
            # waiting on anybody, so it is no longer PENDING. It is deliberately not removed
            # from the queue — see `capability_keep_disabled`'s docstring, where removing it is
            # shown to be an unpause path — so "settled" has to be read here rather than
            # inferred from the entry's absence.
            #
            # NARROWLY SCOPED, TWICE. Only an entry this predicate's own owner wrote
            # (`is_retrial_family_entry`, the same single implementation the queue writer's
            # replace clause uses) and only for a capability that is in the settled set. A
            # contract-class repair ticket sharing this mechanism_id still reads as pending,
            # which is right: that one is a build-time fact, not the operator's to settle.
            if (settled_ids and capability_id in settled_ids
                    and is_retrial_family_entry(entry, capability_id)):
                continue
            return True, False
    return False, False


def _scan_source(cap_path: Path) -> List[scan.Violation]:
    """Run the Task-5 AST bypass scanner against exactly this one capability
    file. Fail-safe: any unexpected exception from the scanner itself (not
    expected in normal operation — ``scan_paths`` already handles unparseable
    / unreadable source internally) is treated as a violation, not a crash
    and not a silent clean pass."""
    try:
        return scan.scan_paths([cap_path])
    except Exception as exc:  # noqa: BLE001 - fail-closed, never let this crash the checker
        return [scan.Violation(path=str(cap_path), lineno=0, kind=f"scan_error:{exc}")]


def _attempt_isolated_import(cap_path: Path, project_root: Path) -> bool:
    """Attempt to import ``cap_path`` in an ISOLATED SUBPROCESS. Returns True
    iff the import completed with no error. Never called for a capability
    whose static scan was not clean — see ``check_capabilities``.

    Isolation: a fresh ``sys.executable -c`` process, never this one — a
    broken or merely unexpected capability module can raise, exit, hang, or
    otherwise misbehave without ever touching this process's own state.
    Bounded by ``IMPORT_TIMEOUT_SECONDS`` so a hang cannot hang this checker
    either. ``cwd`` is the project root (capability modules are written
    assuming they run from there) and ``PYTHONPATH`` is set to the project's
    own ``agents/lib`` (capability modules import ``external_write.*``,
    which lives at ``agents/lib/external_write/``)."""
    agents_lib = str((project_root / "agents" / "lib").resolve())
    env = dict(os.environ)
    existing_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        agents_lib + os.pathsep + existing_path if existing_path else agents_lib
    )
    program = _IMPORT_HARNESS.format(path=str(cap_path.resolve()))
    try:
        result = subprocess.run(
            [sys.executable, "-c", program],
            cwd=str(project_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=IMPORT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        # Could not even launch/finish the probe (missing interpreter, a
        # timeout, ...) -- fail-safe: not importable, never a crash.
        return False
    return result.returncode == 0


def _capability_acceptance_stale(project_root: Path, capability_id: str) -> bool:
    """(Task B2b-fix, Critical 2) READ-ONLY reporting of
    ``lifecycle_state.acceptance_hash_is_stale`` for ``capability_id`` — this module NEVER
    writes ``accepted: false`` itself (that write belongs solely to
    ``lifecycle_state.revoke_stale_acceptance`` / ``upgrade_reconcile``'s own upgrade-time
    pass); it only SURFACES the same verdict as a health signal, so an agent's orientation
    prose (``operating_discipline.md``) and ``add-capability``'s Step A — both of which already
    refuse to invite the operator into a ``health: "red"`` capability — decline to invite the
    operator into a capability whose code changed since it was approved, without health itself
    ever mutating anything on disk.

    Fail-safe: any error resolving/reading the acceptance state
    (``IdentityResolutionError``, ``ReconcileStateError``, or any other unexpected exception) is
    treated as True (stale / can't verify) — never a silent "not stale" guess, mirroring every
    other disclosed-bound convention in this module. Only called for a capability_id that has a
    real source file on disk (see ``check_capabilities``) — ``acceptance_hash_is_stale`` itself
    requires a resolvable module-stem identity, which a descriptor-only (no source file)
    capability_id cannot supply; that capability is already RED for other reasons regardless."""
    try:
        return acceptance_hash_is_stale(str(project_root), capability_id)
    except (IdentityResolutionError, ReconcileStateError):
        return True
    except Exception:  # noqa: BLE001 - fail-closed, never let this crash the checker
        return True


def _operator_disabled_message(capability_id: str) -> str:
    """The plain-language line for a capability the operator decided to leave off.

    It says the thing that is true and stops: this is off because they said so, nothing is
    waiting on them, and it does not run. It does NOT say the capability is fine, and it does
    not offer a way to switch it back on — there is none in this version, and naming an action
    the system cannot perform is the failure this whole exit exists to remove."""
    return (f"{capability_id} is switched off because you decided to leave it off. Nothing is "
            "waiting on you for it, and it does not run.")


def check_capabilities(project_root: Any) -> List[Dict[str, Any]]:
    """Return one composite health record per capability found under
    `project_root`, enumerated from the UNION of the descriptor set
    (``security/capability_descriptors.json``) and the source files on disk
    (``agents/capabilities/*_capability.py``) — see the module docstring's
    "Enumeration" section.

    Each record:
      ``{"capability_id": str, "importable": bool, "scanner_clean": bool,
        "violations": List[str], "paused": bool, "pending_migration": bool,
        "state_read_error": bool, "acceptance_stale": bool,
        "identity_twin_of": Optional[str], "operator_message": Optional[str],
        "health": "green" | "red" | "pending" | "identity_conflict"
                  | "operator_disabled"}``

    ``health == "red"`` iff (NOT importable) OR (NOT scanner_clean) OR paused
    OR pending_migration OR state_read_error OR acceptance_stale; else ``"green"`` -- with TWO
    exceptions, and the second one is newer than this paragraph's original wording.

    (Cut 1.11) ``"operator_disabled"`` -- a capability whose ONLY red cause is that it is
    paused, and whose waiting keep-disabled decision the operator has terminally settled. Every
    other red cause still wins: an unimportable or scanner-red module, an unreadable state file
    or a stale acceptance reads ``"red"`` regardless of the decision, so a decision can never
    mask a defect. It is NOT green (it does not run, and it stays in ``paused_capabilities``)
    and it is NOT counted in ``overall_status``'s ``red_capabilities`` (nothing is waiting on
    anyone). It no longer withholds ``normal_status_allowed`` either; it is NAMED beside the
    all-clear instead (``settled_exceptions``). See ``HEALTH_OPERATOR_DISABLED``.

    And EXCEPT for a
    descriptor-only capability_id (no source file) that is an identity TWIN of some OTHER,
    already-built canonical capability (Task A4 / F-72; see ``_find_identity_twin`` and the module
    docstring's "Identity-twin classification" section): that shape reports ``"pending"`` (no
    recorded state of its own -- tombstone-eligible) or ``"identity_conflict"`` (carries real
    state -- blocked, needs a person to merge) instead of ``"red"``. ``identity_twin_of`` names the
    OTHER canonical id it collides with (``None`` for every other record); ``operator_message`` is
    a plain-language explanation of what to do, populated for those two states and for
    ``"operator_disabled"`` (``None`` otherwise).

    ``acceptance_stale`` (Task B2b-fix, Critical 2) is True iff the capability is currently
    ``accepted`` and ``lifecycle_state.acceptance_hash_is_stale`` reports its code changed since
    approval (see ``_capability_acceptance_stale`` and the module docstring's own bullet on this).
    READ-ONLY: this function never itself forces ``accepted: false`` — it only surfaces the
    verdict so orientation prose / add-capability's Step A can decline to invite the operator
    into a stale capability, the same way they already decline for a scanner-red or paused one.

    ``state_read_error`` (xvendor Fix B) is True iff the pause-marker state
    and/or the migration queue EXISTS but could not be positively read for
    this capability (see ``_is_paused`` / ``_is_pending_migration``) — an
    unreadable state is never silently treated as "not paused"/"not
    pending"; it forces RED exactly like a confirmed pause would.

    AST-FIRST, IMPORT-SECOND (safety ordering, not an optimization): a
    capability is only ever handed to the isolated-subprocess import attempt
    if its static scan came back clean. A scanner-RED capability is marked
    red immediately, with `importable` fixed at False, and is NEVER imported
    -- see the module docstring's "AST-first, import-second" section for why.

    A capability_id present ONLY in the descriptor set (no matching source
    file on disk) is reported red -- there is nothing on disk to positively
    verify `importable`/`scanner_clean` against, and this module never
    guesses a capability healthy in the absence of evidence (fail-closed,
    same direction as every other disclosed-bound convention in this
    package).

    DESCRIPTOR-ENUMERATION DEGRADATION (xvendor Fix B): if the descriptor set
    file itself exists but could not be read/parsed, this function does NOT
    silently enumerate only the capabilities it could still find on disk --
    that would drop a descriptor-only capability_id from the result with no
    signal at all (a false all-clear). Instead it inserts ONE additional
    sentinel record, keyed ``SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID``, with
    ``health: "red"``, alongside every capability_id it could still enumerate
    from source files on disk.

    Deterministic, ordered by capability_id (the sentinel record, when
    present, is inserted first). Never raises: every disk read this function
    performs is individually fail-safe or funneled through the sentinel
    above (see the private helpers above); a missing project_root, missing
    descriptor set, missing capabilities directory, and missing
    paused/migration files are all ordinary, silently-tolerated inputs, not
    error conditions -- only an EXISTING-but-unreadable/malformed file
    triggers ``state_read_error`` or the sentinel record.
    """
    root = Path(project_root)
    descriptor_enumeration_degraded = False
    # (Fix 1, A4 post-merge review) ONE read+parse of the descriptor set for this whole call --
    # `_load_descriptor_ids` and `_load_descriptor_accepted` both derive from this SAME parsed
    # snapshot below, rather than each opening and parsing the file independently (an
    # inconsistent-snapshot risk the prior two-reads-per-call shape carried).
    try:
        descriptor_entries = _load_descriptor_entries(root)
    except _DescriptorEnumerationError:
        descriptor_entries = []
        descriptor_enumeration_degraded = True
    descriptor_ids = _load_descriptor_ids(descriptor_entries)
    descriptor_accepted = _load_descriptor_accepted(descriptor_entries)
    # (Task 4 / F-2) Same-id descriptor twins -- see `_same_id_unaccepted_conflict_ids`'s own
    # docstring for why this is a DIFFERENT check from the normalized-twin classification below.
    same_id_conflict_ids = _same_id_unaccepted_conflict_ids(descriptor_entries)
    source_files = _capability_source_files(root)

    # F-61 (Task A3): resolve each descriptor-only id to its OWNING module via the capability
    # identity index BEFORE the same-named-file check below. A capability whose module stem
    # differs from its descriptor id (the estate split: descriptor id "inbox-labels", module
    # stem "inbox_management") previously had no source file under its own exact name and was
    # reported red for "no source file to scan or import against" -- even though a healthy,
    # importable module for it exists on disk under a different name. A descriptor id that
    # already matches a module stem directly is left alone; one that cannot be resolved to
    # exactly one canonical (unresolved -- a genuinely orphaned descriptor entry -- or
    # ambiguous) is also left as its own raw id, unchanged fail-closed behavior (see
    # TestDescriptorOnlyCapabilityWithNoSourceFile / TestPathConstantsAntiDrift below).
    # ONE read of the keep-disabled decision store for this whole call, for the same
    # consistent-snapshot reason the descriptor set is read once above.
    settled_ids = _settled_keep_disabled_ids(root)

    identity_index = build_capability_index(str(root))
    resolved_descriptor_ids: Set[str] = set()
    for d_id in descriptor_ids:
        if d_id in source_files:
            resolved_descriptor_ids.add(d_id)
            continue
        try:
            identity = identity_index.resolve(d_id, "descriptor_id")
        except IdentityResolutionError:
            resolved_descriptor_ids.add(d_id)
            continue
        resolved_descriptor_ids.add(identity.canonical_id)

    # Base sentinels are filtered HERE, at the one place the id set is built, rather than
    # skipped inside each consumer loop — a second copy of this rule would be the defect this
    # package keeps re-finding. See BASE_DESCRIPTOR_ID_PREFIX above for why they must not be
    # enumerated as capabilities.
    all_ids = sorted(
        cap_id for cap_id in (resolved_descriptor_ids | set(source_files))
        if not cap_id.startswith(BASE_DESCRIPTOR_ID_PREFIX)
    )

    records: List[Dict[str, Any]] = []
    if descriptor_enumeration_degraded:
        records.append({
            "capability_id": SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID,
            "importable": False,
            "scanner_clean": False,
            "violations": [],
            "paused": False,
            "pending_migration": False,
            "state_read_error": True,
            "acceptance_stale": False,
            "identity_twin_of": None,
            "operator_message": None,
            "health": "red",
        })

    for cap_id in all_ids:
        # (Task 4 / F-2) A same-id descriptor twin is a data-integrity problem, checked and
        # reported BEFORE any of the normal health computation below -- a corrupted registry
        # entry is never silently treated as green/pending/plain-red. Takes priority even over
        # a same-named source file (there is nothing coherent to import/scan against when the
        # descriptor set itself cannot say which of two-or-more rows for this id is real).
        if cap_id in same_id_conflict_ids:
            records.append({
                "capability_id": cap_id,
                "importable": False,
                "scanner_clean": False,
                "violations": [],
                "paused": False,
                "pending_migration": False,
                "state_read_error": False,
                "acceptance_stale": False,
                "identity_twin_of": None,
                "operator_message": _same_id_conflict_message(cap_id),
                "health": "identity_conflict",
            })
            continue

        cap_path = source_files.get(cap_id)
        paused, paused_read_error = _is_paused(root, cap_id)
        pending_migration, migration_read_error = _is_pending_migration(
            root, cap_id, settled_ids)
        state_read_error = paused_read_error or migration_read_error
        identity_twin_of: Optional[str] = None
        operator_message: Optional[str] = None

        if cap_path is None:
            # Declared but no source file to scan or import against.
            importable = False
            scanner_clean = False
            violations: List[str] = []
            # (Task B2b-fix) Nothing on disk to resolve a module-stem identity against --
            # already RED for the reasons above regardless; acceptance_hash_is_stale would
            # only ever raise IdentityResolutionError here, never a meaningful verdict.
            acceptance_stale = False

            # (Task A4 / F-72) Identity-twin classification -- see the module docstring's
            # "Identity-twin classification" section. A descriptor-only id with no twin among the
            # REAL built capabilities is untouched by this and falls straight through to RED
            # below, exactly as before this task.
            twin_of = _find_identity_twin(cap_id, source_files.keys())
            if twin_of is None:
                health = "red"
            else:
                identity_twin_of = twin_of
                accepted_flag = descriptor_accepted.get(cap_id, False)
                has_audit_record, audit_read_error = _has_acceptance_audit_record(root, cap_id)
                # (Fix 2, A4 post-merge review) A never-accepted twin can still have REAL
                # invocation-ledger run history via the write-gate's LIVE_BOUNDED pre-acceptance
                # trial path -- see the module docstring's "Ledger-attributed run history"
                # section. Soundness fix: silently tombstoning that would discard genuine run
                # history, so it must count as state too, exactly like the other four signals.
                has_ledger_run, ledger_read_error = _ledger_run_history_for_twin(
                    root, cap_id)
                # A run record of the twin's OWN is history too, and it is a separate
                # record family from the one above: the approval is filed under the
                # identity it was granted for, and it survives (or is lost) independently
                # of whether a gated operation ever wrote a blast-radius record. Reading
                # only the other family answered "nothing ever ran" for a twin whose own
                # approved, applied run was on disk the whole time.
                has_run_record, run_record_read_error = _run_record_history_for_twin(
                    root, cap_id)
                has_state = (
                    accepted_flag or paused or pending_migration or state_read_error
                    or has_audit_record or audit_read_error
                    or has_ledger_run or ledger_read_error
                    or has_run_record or run_record_read_error
                )
                if has_state:
                    health = "identity_conflict"
                    operator_message = _identity_conflict_message(cap_id, twin_of)
                else:
                    health = "pending"
                    operator_message = _tombstone_eligible_message(cap_id, twin_of)
        else:
            found = _scan_source(cap_path)
            scanner_clean = not found
            violations = [f"{v.kind}:{v.lineno}" for v in found]
            if scanner_clean:
                importable = _attempt_isolated_import(cap_path, root)
            else:
                # Scanner-RED -- never import (see module docstring).
                importable = False
            acceptance_stale = _capability_acceptance_stale(root, cap_id)

            # (Cut 1.11) A capability the operator has terminally decided to leave SWITCHED OFF
            # is neither green nor an unresolved problem. It reaches that state ONLY when the
            # pause is the sole thing against it: a real defect — unimportable, scanner-red, an
            # unreadable state file, a stale acceptance — still wins and still reads red, so a
            # decision can never mask one. Note what is NOT in that list: `pending_migration`,
            # which the settled decision is exactly what turns off, and `paused`, which is the
            # state being decided about and must stay true (the marker is retained as a visible
            # deny marker, and the write gate reads it as it always did).
            red_causes = ((not importable) or (not scanner_clean) or state_read_error
                          or acceptance_stale)
            if red_causes or pending_migration:
                health = "red"
            # ★ THE OPERATOR'S DECISION IS THE AUTHORITY, AND A MARKER FILE IS NOT ITS
            # CO-AUTHOR. This arm required BOTH a settled decision and a pause marker on
            # disk. `settled_ids` already comes from the operator's own decision store, so
            # conjoining it with marker presence let a file decide a fact it does not own --
            # and the fall-through arm below reads `green` when nothing is paused, so a
            # capability the operator had switched off could read GREEN the moment its
            # marker was absent. Measured, not theorised: with a settled decision and the
            # markers removed, this reported `green` while a still-paused sibling in the
            # same run reported `red`.
            #
            # It is latent rather than live TODAY only because the status surface re-creates
            # the marker it reads; a test pins that self-heal, because a design that clears
            # a consent marker has to survive it.
            elif cap_id in settled_ids:
                health = HEALTH_OPERATOR_DISABLED
                operator_message = _operator_disabled_message(cap_id)
            else:
                health = "red" if paused else "green"

        records.append({
            "capability_id": cap_id,
            "importable": importable,
            "scanner_clean": scanner_clean,
            "violations": violations,
            "paused": paused,
            "pending_migration": pending_migration,
            "state_read_error": state_read_error,
            "acceptance_stale": acceptance_stale,
            "identity_twin_of": identity_twin_of,
            "operator_message": operator_message,
            "health": health,
        })

    return records


def _attempt_self_heal(project_root: Path, capability_id: str) -> None:
    """(Task A2, F-70 crash-safety half) Best-effort, NEVER-RAISING attempt to reconcile
    ``capability_id``'s lifecycle views via ``lifecycle_state.reconcile_state`` — see
    ``check_capabilities_with_self_heal``'s own docstring (module docstring's "Reconcile-on-read"
    section) for the full rationale. ANY exception this raises — ``IdentityResolutionError`` (no
    resolvable module on disk), ``ReconcileStateError`` (an unreadable descriptor/queue file), or
    an ``OSError``/``PermissionError`` from a filesystem that refused the write (e.g. read-only) —
    is swallowed here, never propagated. Returns nothing; the caller always re-reads whatever is
    ACTUALLY on disk afterward, healed or not — this function exists purely for its (possible)
    side effect."""
    try:
        reconcile_state(str(project_root), capability_id)
    except Exception:  # noqa: BLE001 - fail-safe; a read must never hard-error over an attempted write
        pass


def check_capabilities_with_self_heal(project_root: Any) -> List[Dict[str, Any]]:
    """The read-path entrypoint for capability health (Task A2, F-70's crash-safety half): before
    computing the composite health report, best-effort self-heal every capability that has a real
    source file on disk (see ``_attempt_self_heal``) — so a pause marker orphaned by a crash
    between an accept write and its own reconcile step (Task A1 wires the normal case; this covers
    the crash-between-the-two-writes case), or any other drift, converges BEFORE this read reports
    it, rather than the capability reporting phantom-broken/red forever until someone happens to
    run a hand reconcile.

    Deliberately a SEPARATE function from ``check_capabilities`` — see the module docstring's
    "Reconcile-on-read" section for why this is not instead a parameter/default change to that
    function (``lifecycle_state.check_completion``'s own explicit READ-ONLY/never-writes
    contract). Every reconcile attempt is fail-safe (never raises — see ``_attempt_self_heal``);
    this function itself also never raises. Returns the exact same record shape
    ``check_capabilities`` returns, computed AFTER every self-heal attempt has already run (or
    been silently skipped, on a filesystem/state that would not permit it).

    A ONE-LINE VIEW of ``self_heal_and_check`` below, which is the implementation and which also
    reports whether the repair pass ran at all. Use that one when the answer matters; this one
    when only the records do."""
    return self_heal_and_check(project_root).records


class SelfHealOutcome(NamedTuple):
    """Two facts about one self-healing read, not one.

    ``records`` is what is on disk now. ``reconcile`` says whether the repair pass that runs
    BEFORE this read actually got to run -- a read taken while another process holds the
    project lifecycle lock reports state that nobody has reconciled, which is a different fact
    from a read taken after a clean pass found nothing to do.

    Those two used to be indistinguishable to every caller, because the pass's typed outcome was
    discarded at its only call site. A typed status nothing consumes tells nobody anything.
    """
    records: List[Dict[str, Any]]
    reconcile: ProjectReconcileResult


def self_heal_and_check(project_root: Any) -> SelfHealOutcome:
    """THE self-healing read. ``check_capabilities_with_self_heal`` is a one-line view of it.

    There is exactly ONE self-heal implementation in this module. The list-returning function
    above exists because most callers genuinely want only the records and should not have to
    unpack a pair to say so -- not because a self-heal that reports its own outcome is a
    different operation. A second implementation is how two readers come to disagree about
    whether a repair pass ran.

    Still fail-safe: a read must never hard-error over an attempted write, so an exception out
    of the repair pass is absorbed exactly as before. What changes is that absorbing it no
    longer LOOKS like a clean pass. A pass that raised is reported ``indeterminate`` -- nobody
    can say whether it ran -- and never as having run, because "the repair did not happen" and
    "the repair happened and found nothing" are opposite facts about the records that follow.
    """
    root = Path(project_root)
    # ONE held region for the whole project, not one per capability.
    #
    # This used to call the reconciler once per capability. Each of those calls performed its own
    # reap, its own index build, its own descriptor-set read and its own whole-file rewrite of the
    # PROJECT-WIDE migration queue -- so N capabilities meant N independent read-modify-writes of
    # the same two shared files, unserialized against each other and against every other process.
    # ``reconcile_project`` holds the lifecycle lock once and runs the same per-capability
    # reconciliation inside it, which is strictly FEWER lock acquisitions than the loop it
    # replaces, not more.
    #
    # Still fail-safe, and now fail-safe with a REASON. A busy or unavailable lock returns a typed
    # status instead of raising, and this read reports what is on disk rather than refusing to
    # report -- the same posture ``_attempt_self_heal`` had, except that "it did not run" is now a
    # fact the caller could read instead of one indistinguishable from "nothing needed doing".
    try:
        outcome = reconcile_project(str(root), list(_capability_source_files(root)))
    except Exception as exc:  # noqa: BLE001 - fail-safe; a read must never hard-error over an attempted write
        outcome = ProjectReconcileResult(
            status=PROJECT_RECONCILE_INDETERMINATE, results=(), skipped={},
            reason=f"the repair pass could not be attempted: {type(exc).__name__}: {exc}")
    return SelfHealOutcome(records=check_capabilities(root), reconcile=outcome)


def _unsettled_capabilities(paused: List[str], operator_disabled: List[str],
                            decided_off_now: Set[str]) -> List[str]:
    """Paused or decided-off capabilities that are not BOTH: decided off by the operator, on both
    reads of that decision, and actually held off by a pause record."""
    settled = set(paused) & set(operator_disabled) & decided_off_now
    return sorted((set(paused) | set(operator_disabled)) - settled)


def _nothing_needs_the_operator(*, red: Any, unsettled: Any, decision_pending: Any,
                                decision_read_error: Any, orphaned: Any, bypass_blocking: Any,
                                trial_outstanding: Any, suppression_outstanding: Any) -> bool:
    """THE all-clear. Any one of these withholds it.

    Several overlap on ordinary data -- an undecided paused capability is also red -- so dropping
    one changes no whole-report result. It is its own function so each can be tested alone.
    """
    return not any((red, unsettled, decision_pending, decision_read_error, orphaned,
                    bypass_blocking, trial_outstanding, suppression_outstanding))


def _settled_exceptions(*, switched_off: List[str], writer_states: Dict[str, str],
                        nothing_needed: bool) -> Dict[str, Any]:
    """Name what is off or accepted, so an all-clear is never silent about it.

    ``statement`` says "Nothing needs you" and is therefore rendered ONLY when that is true.
    """
    by_state = {
        state: sorted(path for path, value in writer_states.items() if value == state)
        for state in (_ext_write_state.WriterState.ACKNOWLEDGED_RISK,
                      _ext_write_state.WriterState.NON_LIVE)}
    accepted = by_state[_ext_write_state.WriterState.ACKNOWLEDGED_RISK]
    unused = by_state[_ext_write_state.WriterState.NON_LIVE]
    parts = []
    if switched_off:
        parts.append(f"Switched off by your choice: {', '.join(switched_off)}.")
    if accepted:
        parts.append(f"Risk you have accepted: {', '.join(accepted)}.")
    if unused:
        parts.append("Flagged test files, with nothing found in this project that runs them: "
                     f"{', '.join(unused)}.")
    return {
        "switched_off_by_choice": switched_off,
        "accepted_risk": accepted,
        "no_action_needed": unused,
        "statement": " ".join(["Nothing needs you."] + parts) if nothing_needed and parts else "",
    }


def overall_status(project_root: Any = ".") -> Dict[str, Any]:
    """A typed, below-the-LLM honest-status object for session-start.

    ``normal_status_allowed`` is True ONLY when no capability is red AND every PAUSED
    capability is one the operator has terminally decided to leave off AND no run envelope is
    non-finalized AND there is no BLOCKING bespoke-writer external-write bypass anywhere in
    this project AND no trial is interrupted AND nothing is outstanding under
    ``suppressed_invocations``. The agent may not report "everything is running normally"
    unless this is True (relay-verbatim convention).

    WHAT IT NO LONGER WITHHOLDS OVER, since 2026-12-30: a capability the operator decided to
    leave off, a flagged file whose risk they accepted, and a flagged test file nothing uses.
    Those need nobody, and withholding over them made a project permanently red. They are not
    silent: ``settled_exceptions`` lists them, and its ``statement`` must be relayed with the
    all-clear. The paused conjunct stays explicit because a capability decided off is neither
    green nor in ``red_capabilities``, so an UNDECIDED one must be caught here by name.

    The bespoke-writer block is PROJECT-WIDE and attribution-free: any BLOCKING
    bespoke-writer migration entry (a hand-rolled write path that bypasses the
    sanctioned, gated write surface, keyed on a relpath-derived mechanism_id and
    thus invisible to the per-capability ``pending_migration`` view above)
    forbids normal status regardless of which capability, if any, it belongs to.
    Fail-closed: an unreadable pending-migrations queue is treated as blocking
    (``read_error``), never a silent "no bypass" false green -- see V15-3 and
    ``_ext_write_state.open_bespoke_writer_migrations``.

    Not every listed relpath is actually a bespoke writer, though every one of
    them genuinely blocks: this queue is shared with sibling remediations that
    record a different kind of fact on the same non-empty-``writer_relpath`` +
    ``pending`` shape (for example, a safety check that itself could not
    finish).

    WHICH FIELD TO RELAY, and this is the whole answer: read
    ``open_external_write_bypass["actions"]``. It is rendered from the
    state->action registry (``state_actions.instruction_for_state``), so it is
    keyed on the state the writer is actually in and carries the exact command
    that leaves it. Never relay the "hand-rolled write path" framing above, and
    never compose an instruction at a call site.

    ``descriptions`` is the same registry-derived sentence for a real
    bespoke-writer bypass -- by construction, from one source, so the two cannot
    drift -- and for any OTHER entry on this shared queue it is that entry's own
    recorded next step instead (``_ext_write_state.describe_blocking_entry``),
    which is the one thing the registry cannot know. That is the only difference
    between the two fields. This field used to be state-BLIND: it branched on the
    entry's kind and never on the writer's state, so for a writer that needs a
    person it printed "rebuild it" -- the one instruction that cannot work for a
    file no rebuild of ours can rewrite -- while ``actions`` printed the route
    that does. One object carried a right answer and a wrong one.

    That correction was written before this one and did not reach a real project,
    which is worth saying plainly because the paragraph above reads as though it
    had. "A real bespoke-writer bypass" is decided by ``is_bypass_writer_entry``,
    and that predicate was matching an entry ``kind`` no producer ever wrote, so
    on a real operator project every genuine bypass took the OTHER branch and this
    field carried the queue's kind-blind sentence anyway -- including on the one
    entry that was blocking. The rendering was right and the join it depended on
    was dead, which is why the wrong answer was still being exported after the
    field was made state-aware. The join is now on the value a producer writes.

    ``paused_capability_exit`` is where a PAUSE's way out is named, and it exists because
    the write gate cannot name one. That branch's decision is a membership test of
    ``op.op_kind`` against the union of every marker's ``op_kind`` strings -- no
    capability id, no marker, no pause class reaches it -- so the refusal an operator
    meets there names the condition and stops. It used to end by naming a single repair
    ("run the rebuild-paused-capability flow to repair and re-accept it"), which holds
    for a contract-class pause whose marker records the causes to re-derive the repair
    from, and is false for a consent-class one, whose capability has no route back to
    running by design; measured on the one real operator estate, it was false for every
    paused capability on it. The class lives on the migration-queue entry, which this
    function already reads, so the exit is rendered here instead -- one entry per member
    of ``paused_capabilities``, never a silent omission.

    EVERY STRING COMES FROM THE ONE PLACE ENTITLED TO PRODUCE IT, which is the property
    that matters and is not the same as "every string already existed". Two of the five
    dispositions RE-KEY a string already rendered earlier in this same call (the waiting
    keep-disabled command, and the kind-aware sentence for an open queue item). The other
    three CALL a renderer -- the unreadable-source route, the nothing-outstanding route,
    and this module's own settled-decision sentence, which is a function invoked here, not
    a value looked up. What holds across all five is that the renderer is always the module
    entitled to produce that sentence. Nothing in this function authors an instruction.

    ``actions`` is the field to relay; ``read_error`` means the class could not be
    established this read and every entry routes to a person instead.

    ``interrupted_trial`` is a separate discovery: see its own key below.

    ``suppressed_invocations`` is another, and it is the one thing in this object
    that reports work which is NOT HAPPENING. An entrypoint whose pause guard has
    fired printed its message into a scheduled job's log file, which is how a real
    project lost nine days of a scheduled job with nobody told. Each active entry
    names the wrapper, when it was first and last stopped, how many invocations were
    stopped, and which read-only outputs the upgrade found reason to think went dark
    with it (or that it could not establish that either way) -- plus ``action``, the
    registry-rendered way out, which is the field to relay. See that key's own
    comment below for the ``active`` / ``outstanding`` distinction and for why this
    surface never edits those records.

    One thing this key cannot tell you, stated because it is the inference a reader
    reaches for: an EMPTY ``suppressed_invocations`` does not establish that nothing
    was suppressed. Recording is best-effort by construction -- the guard must never
    depend on it -- so a stopped run can go unrecorded. See
    ``suppressed_invocation``'s own docstring.
    """
    _healed = self_heal_and_check(project_root)
    caps = _healed.records
    # NOT `!= "green"`, and the exception is a single named state rather than a general
    # softening. `operator_disabled` means the operator was asked whether to leave a
    # switched-off capability off, answered in their own words, and that answer is on file
    # against the exact picture they were shown. Counting a DECIDED state as an unresolved one
    # leaves the project permanently non-green with no act that could ever change it — a
    # standing alarm the operator cannot silence by doing the right thing, which is the state
    # this exit was built to remove. Every other non-green value (`pending`,
    # `identity_conflict`, plain `red`) still counts, exactly as before.
    red = sorted({c["capability_id"] for c in caps
                  if c.get("health") not in ("green", HEALTH_OPERATOR_DISABLED)})
    # Deliberately unchanged and deliberately NOT filtered: a decided capability is STILL
    # PAUSED and still says so here. Settled never means invisible.
    paused = sorted({c["capability_id"] for c in caps if c.get("paused")})
    operator_disabled = sorted({c["capability_id"] for c in caps
                                if c.get("health") == HEALTH_OPERATOR_DISABLED})
    runs = run_envelope.nonfinalized_runs(project_root)
    orphaned = [{
        "run_id": s.run_id,
        "run_state": s.run_state,
        "capability_id": s.capability_id,
        # legacy old-format runs have no WAL/authorize_resume affordance
        "resumable": s.raw_had_run_state,
    } for s in runs]

    # (Cut 1.6 / Task 2) Two DIFFERENT questions, deliberately answered separately:
    #   * `blocking` -- does anything hold back live-enable? Keys on the BLOCKING SUBSET.
    #   * what is OPEN -- every entry, blocking or not, listed on `writer_relpaths`.
    # Visibility is NOT gated on blocking: a non-live test module or an acknowledged unrepairable
    # writer stops bricking acceptance and, since 2026-12-30, stops withholding the all-clear, but
    # it is still listed here and still NAMED beside the all-clear (`settled_exceptions`).
    # Not blocking must never mean invisible.
    bypass_writer_relpaths: List[str] = []
    bypass_blocking_relpaths: List[str] = []
    bypass_writer_states: Dict[str, str] = {}
    bypass_descriptions: Dict[str, str] = {}
    bypass_actions: Dict[str, str] = {}
    # The same registry-rendered instruction, reachable by the DECLARED
    # mechanism_id -- the key a pause record and a suppressed-invocation record are
    # both stamped with. Populated alongside the relpath-keyed map below rather than
    # rendered a second time: one render, two keys onto it, so the suppression
    # surface and the bypass surface cannot disagree about the way out of the same
    # writer's state.
    bypass_actions_by_mechanism_id: Dict[str, str] = {}
    #: The KIND-AWARE sentence, keyed the same way. See where it is populated for why the
    #: blind one is not enough for every consumer.
    bypass_descriptions_by_mechanism_id: Dict[str, str] = {}
    bypass_read_error = False
    try:
        bypass_writer_relpaths = _ext_write_state.open_bespoke_writer_relpaths(str(project_root))
        for _state, _entries in _ext_write_state.bespoke_writer_state_report(
                str(project_root)).items():
            for _e in _entries:
                _relpath = str(_e.get("writer_relpath"))
                bypass_writer_states[_relpath] = _state
                # The declared WAY OUT of this writer's state, rendered from the
                # state->action registry -- including the exact command, which is
                # the whole point: the accept-the-risk route for a writer that
                # needs a person was real, tested and named by NOTHING an operator
                # or their assistant reads, so it was leavable only by someone who
                # already knew to look.
                #
                # THE FIELD TO RELAY. See `overall_status`'s docstring.
                bypass_actions[_relpath] = state_actions.instruction_for_state(
                    state_actions.writer_state_key(_state), _relpath)
                # `descriptions`: the ready-to-relay sentence per relpath. Kind-aware
                # TEXT only -- every key above this one keys on the same attribution-
                # and kind-free predicate as always, unaffected.
                #
                # A REAL bespoke-writer bypass now gets the SAME registry-derived
                # sentence `actions` carries, from one source, so the two cannot
                # diverge. That is a correction, not a tidy: this field used to
                # branch on the entry's KIND and never on the writer's STATE, so a
                # writer that needs a person -- the state this whole cut exists to
                # make leavable -- was described as "rebuild it", the one instruction
                # that cannot work for a file no rebuild of ours can rewrite. The
                # object carried its own correct answer in `actions` at the same
                # time, and the docstring recommended this one. A `non_live` entry
                # was mis-described the same way.
                #
                # ANY OTHER entry on this shared queue keeps its own recorded next
                # step, which is the one thing the registry cannot know: describing
                # a safety check that could not finish with the bypass wording tells
                # the operator to rebuild the queue file itself, which is meaningless.
                # That branch is `describe_blocking_entry`'s non-bypass half, and it
                # is state-independent by construction.
                bypass_descriptions[_relpath] = (
                    bypass_actions[_relpath]
                    if _ext_write_state.is_bypass_writer_entry(_e)
                    else _ext_write_state.describe_blocking_entry(_e))
                _mech = _e.get("mechanism_id")
                if isinstance(_mech, str) and _mech:
                    bypass_actions_by_mechanism_id[_mech] = bypass_actions[_relpath]
                    # THE KIND-AWARE SENTENCE, reached by the same declared key. Two
                    # maps, one render each, no third rendering: this is the `descriptions`
                    # value above re-keyed, exactly as the line before it re-keys `actions`.
                    #
                    # WHY BOTH EXIST RATHER THAN ONE. They answer different questions and
                    # a caller must pick deliberately. `actions` is the writer-STATE route
                    # and is correct wherever the entry really is a bespoke-writer bypass.
                    # `descriptions` is that same string for a real bypass and the ENTRY'S
                    # OWN recorded next step for anything else sharing this queue --
                    # `missing_evidence_predicates`, for one, whose producer says in terms
                    # that "there is no bypass violation here". Handing that entry the
                    # bypass route tells an operator to rebuild a bypass that does not
                    # exist. The relpath-keyed pair already drew this distinction and the
                    # mechanism_id-keyed side had only the blind half.
                    bypass_descriptions_by_mechanism_id[_mech] = \
                        bypass_descriptions[_relpath]
        bypass_blocking_relpaths = sorted({
            str(e.get("writer_relpath"))
            for e in _ext_write_state.blocking_bespoke_writer_migrations(str(project_root))})
    except _ext_write_state.ExternalWriteStateReadError:
        bypass_read_error = True
    bypass_blocking = bypass_read_error or bool(bypass_blocking_relpaths)

    # ---------------------------------------------------------------------
    # AN INTERRUPTED TRIAL, DISCOVERED FROM DURABLE STATE ALONE
    #
    # Why this is here rather than left to whoever was watching. Process-kill
    # fault injection over the trial protocol measured that at 100% of trial-side
    # kill points the killed process emits ZERO bytes on stdout and stderr --
    # including kills that leave a live, unreversed mutation on the operator's real
    # record. The recovery command works and the refusal that NAMES it is real, but
    # both are produced by code the kill prevented from running, and the trial id
    # survives only as the name of a file in a directory nothing read. So the state
    # was leavable only by someone who already knew to look -- the same shape as the
    # original finding, reproduced inside the new machinery.
    #
    # This is the surface an agent reads at session start, so this is where the scan
    # belongs. It reads the files; it never depends on anything having been printed.
    #
    # FAIL-CLOSED, AND BOUNDED SO IT CANNOT BRICK ANYTHING. Its whole input set is
    # one directory's own .json files. An ABSENT directory (every project that never
    # ran a trial -- the overwhelming majority, including every fresh build) reports
    # nothing outstanding, because a check that fires on every deployment is worse
    # than no check. A directory or record that exists and cannot be READ reports
    # `scan_error`/`unreadable` and withholds the all-clear, because nothing can be
    # established about it. Any unexpected failure of the scan itself is caught here
    # for the same reason: a read-only health probe must degrade to "cannot verify",
    # never crash the orientation step.
    trial_scan: Dict[str, Any]
    try:
        trial_scan = trial_journal.scan_outstanding_trials(
            journal_dir=os.path.join(str(project_root),
                                     trial_journal.DEFAULT_TRIAL_JOURNAL_DIR))
    except Exception as _exc:  # noqa: BLE001 -- reported, never swallowed.
        trial_scan = {
            "trials": [], "unreadable": [],
            "scan_error": ("the record of trial runs could not be examined "
                           f"({_exc!r}), so it is not possible to tell whether a "
                           "trial was interrupted with a change still outstanding"),
        }
    interrupted_trials = []
    for _t in trial_scan["trials"]:
        # The declared way out, rendered from the registry with this trial's real id
        # in it. Deduplicated across the outstanding units' states because every
        # state a resumed trial must drive reaches the same action -- one command for
        # the trial, not one per unit.
        _instructions = sorted({
            state_actions.instruction_for_state(
                state_actions.trial_unit_state_key(_t["unit_states"][_unit_id]),
                _t["trial_id"])
            for _unit_id in _t["outstanding_unit_ids"]
            if _unit_id in _t["unit_states"]})
        interrupted_trials.append({
            "trial_id": _t["trial_id"],
            "path": _t["path"],
            "op_kind": _t["op_kind"],
            "outstanding_unit_ids": _t["outstanding_unit_ids"],
            "unit_states": _t["unit_states"],
            # NEVER EMPTY. An outstanding unit whose state the record does not carry
            # would otherwise be filtered out above and leave this blank -- a trial
            # the operator is told about and cannot act on, which is the exact shape
            # this cut exists to remove. It cannot arise through the validated read
            # today; the fallback is here because "cannot arise today" is not a
            # property, and it routes to a person rather than inventing a command.
            "action": (" ".join(_instructions) if _instructions
                       else state_actions.route_for_unclassified_state(
                           _t["trial_id"])),
        })
    unreadable_trials = [
        {
            "path": _u["path"],
            "reason": _u["reason"],
            # No command can be rendered: the trial cannot be identified from a
            # record that will not parse. The route is a person, and it claims
            # nothing about whether anything is outstanding -- an unreadable
            # recovery record is precisely the thing that cannot establish that.
            "action": state_actions.route_for_unidentified_record(_u["path"]),
        }
        for _u in trial_scan["unreadable"]
    ]
    trial_outstanding = bool(interrupted_trials or unreadable_trials
                             or trial_scan["scan_error"])

    # ---------------------------------------------------------------------
    # A SCHEDULED RUN THAT WAS STOPPED, AND NOBODY WAS TOLD
    #
    # The entrypoint pause guard works: it stops the paused script before any of
    # its own work. What did not work is that its message goes to a log file behind
    # a `>> ...log 2>&1` redirect. On a real project that happened nine times over
    # nine days -- nine scheduled jobs that silently did not happen -- and nothing
    # the operator or their assistant read said so.
    #
    # This is where it now says so, and this surface is the DELIVERY: the structured
    # line the guard also emits lands in the same log that swallowed it before, so
    # it is a convenience for someone already looking, never the delivery.
    #
    # THE ALL-CLEAR IS WITHHELD WHILE SUPPRESSION IS ACTIVE, and that is a decision
    # rather than a default. `normal_status_allowed` is what authorizes an agent to
    # tell the operator everything is running normally; while a guard is firing, a
    # scheduled job is not running, so that sentence is false. It is also not
    # already covered: a bespoke writer's pause marker is keyed on a relpath-derived
    # mechanism_id, so it is invisible to the per-capability `paused` view above, and
    # once the auto-reap closes its queue entry (the writer's file changed and now
    # passes the scan) the bypass block goes quiet -- while the marker, and
    # therefore the guard, is still in force. That is a green status over a wrapper
    # that is still being stopped.
    #
    # IT CANNOT FIRE ON A FRESH BUILD. Quantified over the DECLARED set -- the
    # records a guard actually wrote -- never over everything registered. A project
    # where no guard has ever fired has no directory at all and reports nothing.
    #
    # AND IT IS LEAVABLE, which is the property that makes withholding the all-clear
    # legitimate rather than a new dead end: `active` is DERIVED, never persisted.
    # Clearing the mechanism's pause marker pair -- whether by acceptance reconciling
    # it or by the sanctioned clear -- is the same act that resumes the wrapper, and
    # it clears this immediately, with nothing to delete and no record of what
    # happened lost.
    #
    # DERIVED FROM WHAT, EXACTLY, because the narrower wording was wrong: `_is_paused`
    # answers True on EITHER `<id>.pause` OR `<id>.json`, while the guard's `-e` test
    # reads `.pause` alone. So this is a SUPERSET of "the guard would fire", not the
    # same set: a half-removed pair (`.json` left behind) reports active while the
    # guard no longer fires. That is the over-reporting direction, which withholds an
    # all-clear rather than granting a false one, and it cannot arise from any
    # sanctioned path -- every writer of these markers writes both and
    # `lifecycle_state._clear_paused_marker` removes both. Leavability is unaffected:
    # clearing the pair clears this.
    suppressed_scan = suppressed_invocation.scan_suppressed_invocation_events(
        directory=os.path.join(
            str(project_root),
            suppressed_invocation.SUPPRESSED_INVOCATIONS_DIR_REL))
    _health_root = Path(str(project_root))
    active_suppressions: List[Dict[str, Any]] = []
    past_suppressions: List[Dict[str, Any]] = []
    for _ev in suppressed_scan["events"]:
        _mech_id = str(_ev["mechanism_id"])
        _determination = (_ev.get("known_entangled_outputs") or {}).get(
            "determination")
        _entry = {
            "mechanism_id": _mech_id,
            "entrypoint_relpath": _ev["entrypoint_relpath"],
            "first_suppressed_at": _ev["first_suppressed_at"],
            "last_suppressed_at": _ev["last_suppressed_at"],
            # A count of INVOCATIONS the guard stopped -- one per invocation, a hand
            # invocation included. NOT a count of scheduled runs due. Whether a
            # scheduler retrying one due run would count twice is reasoning rather
            # than something measured; see the recording module, which flags it as
            # such.
            "suppressed_count": _ev["suppressed_count"],
            "known_entangled_outputs": _ev["known_entangled_outputs"],
            # `unknown` answers True here exactly as `entangled` does -- one
            # classifier, in the module that owns the determination. An unverified
            # entanglement must never render as "no read-only outputs affected".
            "read_outputs_may_be_suppressed":
                suppressed_invocation.read_outputs_may_be_suppressed(_determination),
            "path": _ev["path"],
        }
        # Still paused == THE GUARD WOULD STILL FIRE, which is the `.pause` half and
        # only that half. Keyed on the pair, this surface kept reporting a run
        # "switched off" after the `.pause` was removed and the wrapper had actually
        # resumed -- and it kept withholding the all-clear with no further
        # instruction, which is a false claim reachable by following its own advice.
        # Fail-closed is preserved: a marker that exists and cannot be examined is
        # not "no longer paused".
        _still_paused, _marker_read_error = _is_paused(
            _health_root, _mech_id, GUARD_READ_MARKER_SUFFIXES)
        _entry["marker_read_error"] = _marker_read_error
        if _still_paused or _marker_read_error:
            # THE WAY OUT, rendered from the state->action registry and keyed on the
            # state the writer is actually in -- the SAME rendering the bypass view
            # above hands over, reached by the declared mechanism_id.
            #
            # WHEN THERE IS NO OPEN ITEM, this used to fall back to the registry's
            # generic "in a state this system has no recorded way out of". That is
            # exactly the state this cut exists to remove, and it is REACHABLE -- and
            # reachable in the very scenario that justifies blocking here: the
            # auto-reap closes a writer's item once its bytes change and it passes
            # the check, and nothing then clears the pause record for a mechanism
            # that is not a capability. Measured: guard still firing, all-clear
            # withheld, and the exit said there was none.
            #
            # So that case now has its OWN declared route, which names the record
            # holding the run and the actor who can clear it. Still registry-
            # rendered; nothing is composed here.
            # EVERY file that has to go, not the stem. The stem
            # (`.wizard/paused-mechanisms/<id>`) does not exist on disk, and naming
            # one half of the pair meant an operator who did exactly what it said
            # was left with the block still in place.
            #
            # THE KIND-AWARE MAP, not the blind one. `actions` answers "the way out of
            # this WRITER's state" and is correct wherever the entry really is a
            # bespoke-writer bypass -- where the two maps hold the SAME string, so this
            # surface is byte-unchanged for that case. For anything else sharing this
            # queue there is no writer state to answer for, and the blind map handed a
            # suppression the bypass rebuild route: rebuild
            # `agents/handoffs/pending_migrations.json` "so it routes through the
            # sanctioned bulk path". That is the queue, not a writer.
            #
            # The relpath-keyed pair above already drew this distinction; the
            # mechanism_id-keyed side had only the blind half wired to a consumer.
            _entry["action"] = bypass_descriptions_by_mechanism_id.get(
                _mech_id,
                state_actions.route_for_stale_pause_record(
                    str(_ev["entrypoint_relpath"]),
                    [os.path.join(PAUSED_MECHANISMS_DIR_REL,
                                  f"{_mech_id}{_suffix}")
                     for _suffix in PAUSE_MARKER_SUFFIXES]))
            active_suppressions.append(_entry)
        else:
            past_suppressions.append(_entry)
    unreadable_suppressions = [
        {
            "path": _u["path"],
            "reason": _u["reason"],
            # No command can be rendered: the mechanism cannot be identified from a
            # record that will not parse, and an unreadable record of stopped runs
            # is precisely the thing that cannot establish that none are outstanding.
            #
            # The SUPPRESSION route, not the trial one. This branch rendered
            # `route_for_unidentified_record` for one commit, and that sentence
            # names "a trial run" and warns that "a change that trial made may still
            # be live on your real record" -- both false here: no trial is involved
            # and a suppressed run is one that did NOT happen, so nothing was
            # written. This branch withholds the all-clear, so the operator was
            # guaranteed to be shown it.
            "action": state_actions.route_for_unreadable_suppression_record(
                _u["path"]),
        }
        for _u in suppressed_scan["unreadable"]
    ]
    suppression_active = bool(active_suppressions)
    suppression_outstanding = bool(active_suppressions or unreadable_suppressions
                                   or suppressed_scan["scan_error"])

    # ---------------------------------------------------------------------
    # A DECISION THE OPERATOR OWES, AND THE EXACT COMMAND THAT SETTLES IT
    #
    # A capability whose approval was revoked for a CONSENT reason (they took it
    # back, or their approved code moved under them) leaves a re-trial entry that
    # holds the project non-green until somebody acts — and no machine may settle
    # it, because settling somebody's consent is forging it. The entry's own
    # `suggested_next_step` is the only thing that ever named a way out, and it
    # lives ON the entry, so a correction to that sentence does not reach an entry
    # already queued on a real project. This key does: it is rendered fresh, every
    # read, from the current source.
    #
    # `actions` is THE FIELD TO RELAY — the paste-ready command, carrying the
    # compare-and-swap reference for the picture as it is right now, rendered by the
    # module that owns the command. Never compose one at a call site.
    #
    # FAIL-CLOSED: a queue or decision store that exists and cannot be read reports
    # `read_error` and lists nothing, and the per-capability records above have
    # already gone red on the same condition. An unreadable store must never read as
    # "nothing pending" (hiding a decision the operator owes) nor as "decided"
    # (presenting consent that is not on file).
    decision_pending: List[str] = []
    decision_actions: Dict[str, str] = {}
    decided_off: List[Dict[str, Any]] = []
    decision_read_error = False
    decided_off_now: Set[str] = set()
    try:
        # ONE evaluation answers "decided off" and "still owed", through the same reader
        # `_settled_keep_disabled_ids` uses. `decided_off` used to read the keep-disabled store
        # directly, so with two opposed answers on file this object said both "settled" and "red".
        _decisions = operator_decision_log.project_decisions(str(project_root))
        if _decisions.read_error:
            raise capability_keep_disabled.CapabilityKeepDisabledError(_decisions.reason)
        for _cap_id, _offer in sorted(
                capability_keep_disabled.pending_capability_decisions(
                    str(project_root)).items()):
            _view = _decisions.views.get(_cap_id)
            if (_view is not None and _view.status
                    == operator_decision_log.DECISION_REAPPROVAL_REQUESTED):
                # They have answered, so this is not PENDING -- but the other answer stays open.
                decision_actions[_cap_id] = operator_decision_log.changed_mind_text(
                    _view, _offer["command"])
                continue
            decision_pending.append(_cap_id)
            decision_actions[_cap_id] = _offer["command"]
            if (_view is not None and _view.status
                    == operator_decision_log.DECISION_REDECISION_REQUIRED):
                # They answered once already, so a bare command would look like a new question.
                decision_actions[_cap_id] = operator_decision_log.decision_owed_again_text(
                    _view, _offer["decision_ref"], _offer["command"])
        # An unresolved conflict is a decision the operator OWES, so it belongs on the fields they
        # are told to act on. The offers above exclude it on purpose: offering one direction would
        # let the conflict disappear without being settled.
        for _cap_id, _view in sorted(_decisions.views.items()):
            if _view.status == operator_decision_log.DECISION_CONFLICT:
                decision_pending.append(_cap_id)
                decision_actions[_cap_id] = operator_decision_log.conflict_exit_text(_view)
        decision_pending.sort()
        decided_off_now = set(_decisions.decided_off_ids)
        _settled_records = capability_keep_disabled.settled_capability_decisions(
            str(project_root))
        for _cap_id in sorted(_decisions.decided_off_ids):
            _record = _settled_records.get(_cap_id, {})
            decided_off.append({
                "capability_id": _cap_id,
                "decided_at": _record.get("decided_at"),
                # The operator's own words, verbatim. This is the whole content of the
                # decision, and a summary of it would be somebody else's account of what
                # they said.
                "operator_confirmation": _record.get("operator_confirmation"),
            })
    except capability_keep_disabled.CapabilityKeepDisabledError:
        decision_read_error = True
        decision_pending, decision_actions, decided_off = [], {}, []
        decided_off_now = set()

    # ---------------------------------------------------------------------
    # THE WAY OUT OF A PAUSE, PER CAPABILITY — the half the write gate cannot say
    #
    # `write_gate`'s paused-op_kind refusal names the CONDITION and stops, because at
    # that branch the decision is a membership test of `op.op_kind` against the UNION of
    # every marker's op_kind strings, and nothing else reaches it: no
    # capability id, no marker, no pause class. It used to end by naming one repair
    # ("run the rebuild-paused-capability flow to repair and re-accept it"), which is a
    # universal — true for a contract-class pause, and false for a consent-class one,
    # which has no route back to running by design. Measured on the one real operator
    # estate: false for every paused capability on it.
    #
    # So the repair is named HERE, where the class actually is. This block READS NOTHING
    # NEW -- all three inputs are already computed above -- and it AUTHORS NO SENTENCE.
    # Be precise about the second half, because the loose version of it ("each exit is
    # the same string its owning surface already rendered") is false for two of the five:
    # dispositions 2 and 4 RE-KEY a string produced earlier in this same call, while 1, 3
    # and 5 CALL a renderer here. Disposition 3 is the one to be careful about: it invokes
    # `_operator_disabled_message` again rather than reading a value, so calling it a relay
    # is loose -- one sentence before saying a second render would be the defect. It is
    # not a second render: that function is this module's single source for that sentence
    # and the per-capability record above calls the same one. The invariant that actually
    # holds, and the one this key's trustworthiness rests on, is that every string comes
    # from the single module entitled to produce it and none is composed at this call site.
    #
    # QUANTIFIED OVER `paused` ITSELF, and that is the property that makes this
    # trustworthy: EVERY paused capability gets an entry. A capability missing from the
    # mapping reads as "nothing to do about this one", which is the fail-open direction
    # for the surface whose job is to say what is outstanding — the same reason
    # `unactionable_gated_state_keys` quantifies over the declaring modules' blocking
    # sets rather than over the actions declared.
    #
    # The five dispositions, in the order they are decided, and why that order:
    #   1. an unreadable source FIRST — if either input could not be read, the class
    #      cannot be established, and a confident exit rendered over a picture we could
    #      not see is the one thing that must not happen. Routes to a person, claims
    #      nothing actionable. Deny-by-default.
    #   2. a WAITING consent decision — the keep-disabled command, exactly as
    #      `capability_decision.actions` renders it.
    #   3. a SETTLED consent decision — this module's own single-source sentence. Not a
    #      repair: nothing is outstanding, and offering one would ask again for a
    #      decision already on file in the operator's own words.
    #   4. an open queue item for this capability — the KIND-AWARE sentence, reached by
    #      the DECLARED mechanism_id: the registry's bypass route where the entry really
    #      is a bespoke-writer bypass, and the entry's OWN recorded next step for any
    #      other kind sharing this queue. Same rendering `open_external_write_bypass.
    #      descriptions` hands over under its relpath key; one render, two keys onto it.
    #      NOT the `actions` map, which is kind-blind and would tell a capability whose
    #      adapter is merely missing a newly required evidence predicate to rebuild a
    #      bypass its own producer says does not exist.
    #   5. otherwise nothing outstanding explains the pause — the declared registry
    #      route, naming every pause record and the actor. This is a REACHABLE state,
    #      not a defensive branch: the release reads the causes the marker records and
    #      refuses a marker that records none, and refuses again when the queue file is
    #      absent. Before this, such a capability sat red and switched off with no exit
    #      named anywhere in this object.
    #
    # 2 and 4 are checked in that order because a capability carrying both is held by
    # both, and the consent half is the one no machine may settle — naming the
    # build-time repair first would put the machine-closable item in front of the one
    # that needs the operator. Neither is hidden: both remain on their own keys above.
    paused_exit_read_error = decision_read_error or bypass_read_error
    paused_exit_actions: Dict[str, str] = {}
    _settled_ids = set(operator_disabled)
    for _cap_id in paused:
        if paused_exit_read_error:
            paused_exit_actions[_cap_id] = state_actions.route_for_unclassified_state(
                _cap_id)
        elif _cap_id in decision_actions:
            paused_exit_actions[_cap_id] = decision_actions[_cap_id]
        elif _cap_id in _settled_ids:
            paused_exit_actions[_cap_id] = _operator_disabled_message(_cap_id)
        elif _cap_id in bypass_descriptions_by_mechanism_id:
            paused_exit_actions[_cap_id] = bypass_descriptions_by_mechanism_id[_cap_id]
        else:
            paused_exit_actions[_cap_id] = (
                state_actions.route_for_paused_capability_with_no_open_item(
                    _cap_id,
                    [os.path.join(PAUSED_MECHANISMS_DIR_REL, f"{_cap_id}{_suffix}")
                     for _suffix in PAUSE_MARKER_SUFFIXES]))

    # ★ `not paused` IS A RESTORATION, NOT A NEW GATE, AND IT IS HERE BECAUSE THIS TASK
    # BROKE THE IMPLICATION IT RESTORES.
    #
    # Before the keep-disabled exit existed, `paused` implied non-green implied a member of
    # `red`, so this expression already withheld the all-clear over every switched-off
    # capability without naming it. Dropping `operator_disabled` out of `red` broke that chain
    # silently, and the measured consequence was `normal_status_allowed: True` for a project
    # with a capability switched off -- which the emitted orientation prose forbids in those
    # words ("never report all-clear over a switched-off capability") and which is simply
    # false: a capability that is off is not running, whoever decided it should be off.
    #
    # TWO QUESTIONS WERE CONFLATED AND ARE NOW SEPARATE, which is the whole correction:
    #   * "is anything WAITING on the operator?" -- `red_capabilities` and
    #     `capability_decision.pending`. A settled decision drops out of both, and that is what
    #     the keep-disabled exit is for: the standing alarm nobody could clear is gone.
    #   * "may an agent say everything is running NORMALLY?" -- this expression. A settled
    #     decision does NOT make that sentence true, because the capability is still off.
    # Answering the second question with the first one's answer is what produced a green
    # all-clear over a switched-off capability.
    #
    # ★ CHANGED 2026-12-30 BY THE MAINTAINER'S DECISION, and the invariant above moved rather than
    # went away. Withholding this over things the operator had already settled made a real project
    # permanently red with nothing for anybody to do -- a standing alarm teaches people to stop
    # reading it. Two conjuncts are narrowed, each onto a decision that ALREADY exists:
    #   * paused -> paused and NOT terminally decided off by the operator;
    #   * any open flagged file -> any BLOCKING one, by the same classifier acceptance uses. What
    #     drops out is a test file nothing uses, and a file whose risk the operator accepted for
    #     its exact current bytes; an edit voids that and it blocks again.
    # "Never report all-clear over a switched-off capability" is kept by NAMING it instead:
    # `settled_exceptions.statement` is non-empty whenever either exception is in play, and the
    # orientation prose requires it to be relayed. Still keyed on `paused`, so a future health
    # value dropping out of `red` cannot slip through: it has to be a decision, by name.
    #
    # AND NOTHING MAY BE OWED OR UNREADABLE. The capability records were computed BEFORE the
    # decision block, so an answer recorded in between left this keyed on the older picture: one
    # object said a decision was pending and "Nothing needs you". A capability counts as decided
    # only if BOTH reads say so, it must actually be held off by its pause record, and anything
    # pending or unreadable withholds. This marks no individual capability red.
    normal_ok = _nothing_needs_the_operator(
        red=red, unsettled=_unsettled_capabilities(paused, operator_disabled, decided_off_now),
        decision_pending=decision_pending, decision_read_error=decision_read_error,
        orphaned=orphaned, bypass_blocking=bypass_blocking,
        trial_outstanding=trial_outstanding, suppression_outstanding=suppression_outstanding)
    settled_exceptions = _settled_exceptions(
        switched_off=sorted(set(operator_disabled) & decided_off_now),
        writer_states=bypass_writer_states, nothing_needed=normal_ok)
    return {
        "overall": "green" if normal_ok else "red",
        "normal_status_allowed": normal_ok,
        # WHAT IS OFF OR ACCEPTED BY THE OPERATOR'S OWN DECISION. The lists are always populated;
        # `statement` is the sentence to relay WITH the all-clear, and is empty unless both the
        # all-clear holds and there is something to name.
        "settled_exceptions": settled_exceptions,
        # WHETHER THE REPAIR PASS BEFORE THIS READ ACTUALLY RAN. REPORTED, NEVER GATING --
        # deliberately absent from `normal_ok` above, the same posture the composite health
        # verdict has in the completion gate. A skipped pass means another process was
        # part-way through a change, or the lock could not be established; it does not by
        # itself mean anything is wrong, and making a transient lock contention flip the
        # operator's all-clear would trade a real signal for a frequent false alarm.
        #
        # `ran` is False for BOTH "another process holds the lock" and "nobody could tell",
        # and `status` is what separates them. An OK pass can still carry `skipped`: one
        # capability whose module no longer resolves does not stop the rest, and naming it
        # here is the only place that fact survives.
        "self_heal": {
            "ran": _healed.reconcile.ran,
            "status": _healed.reconcile.status,
            "reason": _healed.reconcile.reason,
            "skipped": dict(_healed.reconcile.skipped),
        },
        "red_capabilities": red,
        "paused_capabilities": paused,
        # The capabilities that are off BY THE OPERATOR'S OWN DECISION. A subset of
        # `paused_capabilities` (they are still paused and still listed there), and
        # deliberately absent from `red_capabilities` — see the comment on `red` above.
        "operator_disabled_capabilities": operator_disabled,
        # THE WAY OUT OF EACH PAUSE. `write_gate`'s paused refusal names the condition
        # and stops — it cannot know which repair is true — so this is where the repair
        # is named, per capability, from the class the queue entry actually declares.
        #
        # ★ THE FIELD TO RELAY: `actions`. Exactly one entry per member of
        # `paused_capabilities`, never a silent omission (absence reads as "nothing to
        # do"). Every value comes from the one module entitled to produce it and none is
        # composed here: two re-key a string rendered earlier in this same call, three
        # call the module that owns the sentence. See the block above the return for all
        # five and the order they are decided in.
        #
        # `read_error` True means a source this classification depends on could not be
        # read, so every entry is a route to a person rather than an exit this read
        # could not establish. It holds nothing back on its own: the conditions that
        # produce it already withhold the all-clear on their own keys.
        "paused_capability_exit": {
            # ★ THE FIELD TO RELAY.
            "actions": paused_exit_actions,
            "read_error": paused_exit_read_error,
        },
        "orphaned_runs": orphaned,
        # A DECISION WAITING ON THE OPERATOR about a switched-off capability, and the
        # exact command that settles it. `pending` holds back normal status through
        # `red_capabilities` (an open re-trial entry is still a pending migration);
        # `decided_off` holds nothing back, which is the point of settling it. See
        # the block above the return for the full rationale, including why this is
        # rendered here rather than read off the queue entry's own stored sentence.
        "capability_decision": {
            "pending": decision_pending,
            # ★ THE FIELD TO RELAY.
            "actions": decision_actions,
            "decided_off": decided_off,
            "read_error": decision_read_error,
        },
        # The distinct, named reason + the concrete file(s) to fix. Present (and, when
        # blocking, self-describing via this key's own name) so an agent reading this typed status
        # can name the open external-write bypass to the operator, not just report "not normal".
        "open_external_write_bypass": {
            "blocking": bypass_blocking,
            "writer_relpaths": bypass_writer_relpaths,
            # The subset that actually holds back live-enable, and the per-writer state so a
            # plain-language view can say WHY -- "needs a person" reads very differently to the
            # operator than "rebuild it", and telling someone to rebuild a structurally
            # unrepairable file is a dead end.
            "blocking_writer_relpaths": bypass_blocking_relpaths,
            "writer_states": bypass_writer_states,
            # One ready-to-relay, plain-language sentence per relpath. For a real
            # bespoke-writer bypass this is the SAME registry-derived sentence as
            # `actions` (one source, so no drift); anything else recorded on this
            # same shared queue speaks in its own words instead
            # (``_ext_write_state.describe_blocking_entry``).
            "descriptions": bypass_descriptions,
            # ★ THE FIELD TO RELAY: the declared WAY OUT per relpath, rendered from
            # the state->action registry, keyed on the state the writer is actually
            # in, and carrying the exact command that leaves it. Never hand-author
            # an instruction at a call site.
            "actions": bypass_actions,
            "read_error": bypass_read_error,
        },
        # An interrupted trial -- discovered by READING THE DURABLE RECORDS, because
        # a killed trial prints nothing at all and its id survives only as a
        # filename. `outstanding` True means a change a trial made may still be live
        # on the operator's real record, so it also forbids normal status above.
        # Each entry carries the exact recovery command for that trial, rendered from
        # the registry; `unreadable` carries records that could not be parsed at all,
        # each with a route to a person rather than a command that cannot be built.
        "interrupted_trial": {
            "outstanding": trial_outstanding,
            "trials": interrupted_trials,
            "unreadable": unreadable_trials,
            "scan_error": trial_scan["scan_error"],
        },
        # A SCHEDULED RUN THAT WAS STOPPED AND WENT UNREPORTED -- discovered by
        # READING THE DURABLE RECORDS the fired guard writes, because the guard's own
        # message goes into a log behind a redirect.
        #
        # `active` True means at least one entrypoint is STILL paused and has been
        # stopped at least once: work the operator expects is not happening.
        # `outstanding` is the wider question -- that, or a record about it that
        # could not be read at all -- and it is `outstanding`, not `active`, that
        # forbids normal status above.
        #
        # `previously_suppressed` is history: the guard fired, and the mechanism is
        # no longer paused, so it is no longer firing. It holds nothing back. It is
        # reported rather than deleted because this surface is read-only about these
        # records: the command an agent runs at session start must never be the thing
        # that erases the evidence of what was suppressed.
        #
        # Each active entry carries `action`: the declared way out, rendered from the
        # state->action registry, keyed on the state the writer is actually in. THAT
        # is the field to relay -- the same convention `open_external_write_bypass`
        # documents for itself.
        "suppressed_invocations": {
            "active": suppression_active,
            "outstanding": suppression_outstanding,
            "mechanisms": active_suppressions,
            "previously_suppressed": past_suppressions,
            "unreadable": unreadable_suppressions,
            "scan_error": suppressed_scan["scan_error"],
        },
    }


# ---------------------------------------------------------------------------
# CLI entrypoint -- an agent's orientation step (T5) reads this composite
# status to decide whether to invite the operator into a capability; this
# lets it be checked ad hoc from a shell too. Exits 0 regardless of FINDINGS
# (this is a REPORT, not a gate the process itself enforces) and 2 on a usage
# error -- prints one JSON document to stdout.
#
# (Task A2) Self-heals first (``check_capabilities_with_self_heal``, see module docstring's
# "Reconcile-on-read" section) — this IS the read path an agent runs before inviting the operator
# into a capability, so this is where the self-heal is intended to act.
# ---------------------------------------------------------------------------

EXIT_REPORT = 0
EXIT_BAD_ARGS = 2

CLI_FLAG_OVERALL = "--overall"

CLI_USAGE = (
    "Usage: python3 agents/lib/external_write/capability_health.py "
    f"[<project root>] [{CLI_FLAG_OVERALL}]\n"
    f"  with {CLI_FLAG_OVERALL}: the composite session-start status "
    "(normal_status_allowed, any open external-write bypass, any interrupted "
    "trial, and the exact way out of each).\n"
    f"  without {CLI_FLAG_OVERALL}: the per-capability health list.\n"
    "The project root defaults to the current directory. The two may be given in "
    "either order.\n"
    f"Exit codes: {EXIT_REPORT} = a report was printed (findings and all); "
    f"{EXIT_BAD_ARGS} = the command was not understood, and nothing was printed."
)


def parse_health_cli_args(argv: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Strict, fail-closed parse of this CLI's argv.

    Returns ``(options, None)`` for a recognized shape, or ``(None, message)`` for
    ANY other input. DENY BY DEFAULT, and that is a correction rather than a
    nicety.

    Two defects sat here, one behind the other. The first was positional: only
    ``argv[0]`` was tested against ``--overall``, so the invocation the rebuild
    skill documents -- ``capability_health.py . --overall`` -- fell through and
    printed the per-capability list. Nothing errored and nothing was missing; the
    caller simply never received the composite status, so ``normal_status_allowed``
    and everything hanging off it were invisible to a command that asked for them.
    The second is why the first was not enough: an unrecognized flag was silently
    DROPPED, so ``--overal`` (one keystroke) and ``--json`` both produced a clean,
    empty, exit-0 success -- from the one surface whose whole job is to say when
    something is outstanding. That is the silently-dropped-flag class this package
    has already shipped once, where an unrecognized probe flag was ignored and the
    wrapper ran a full live job anyway.

    So: an unrecognized flag REFUSES, and a second positional REFUSES rather than
    silently picking one project root to answer about.
    """
    args = list(argv or ())
    overall = False
    positional: List[str] = []
    for arg in args:
        if arg.startswith("-"):
            if arg != CLI_FLAG_OVERALL:
                return None, (f"unrecognized argument {arg!r}.\n\n{CLI_USAGE}")
            overall = True
        else:
            positional.append(arg)
    if len(positional) > 1:
        return None, (
            f"more than one project root was given ({positional!r}); this "
            f"command reports on exactly one.\n\n{CLI_USAGE}")
    return {"overall": overall,
            "project_root": positional[0] if positional else "."}, None


if __name__ == "__main__":  # pragma: no cover
    _options, _error = parse_health_cli_args(sys.argv[1:])
    if _error is not None:
        print(_error, file=sys.stderr)
        sys.exit(EXIT_BAD_ARGS)
    if _options["overall"]:
        print(json.dumps(overall_status(_options["project_root"]),
                         indent=2, sort_keys=True))
    else:
        print(json.dumps(
            check_capabilities_with_self_heal(_options["project_root"]),
            indent=2, sort_keys=True))
    sys.exit(EXIT_REPORT)
