"""Emitted lifecycle-state reconciler (Task B1, Phase 3 Cut 1).

Why this exists
----------------
Before this module, a capability's paused/live state was tracked in THREE places that could
independently drift out of sync: the descriptor's ``accepted`` flag
(``security/capability_descriptors.json``), the runtime pause marker
(``.wizard/paused-mechanisms/<canonical_id>.{pause,json}`` -- read by
``write_gate._load_paused_op_kinds`` to deny live writes), and the pending-migration queue
(``agents/handoffs/pending_migrations.json``). A crash between two of those writes (or a manual
edit to one of them) could leave a capability ``accepted: true`` in its descriptor while a stale
pause marker still denied its writes at runtime -- or ``accepted: false`` with no marker at all,
silently permitting nothing to deny it (write_gate's ACCEPTED-descriptor branch still gates on
``accepted``, but a capability that races between "not yet accepted" and "was paused, needs
remigration" is exactly the confusable state this module exists to make impossible).

The fix: ``descriptor.accepted`` is declared the SINGLE SOURCE OF TRUTH. The pause marker and the
pending-migration queue are MATERIALIZED VIEWS, re-derived from that one field (and from whether
a migration is genuinely queued) by ``reconcile_state`` -- ONE idempotent, safely-re-runnable
function. Coherent paused state is exactly ``accepted: false`` + a pause marker + a queued
migration entry, all three together or none of them -- an ``accepted: true`` descriptor with a
still-present pause marker (or a lingering queued migration) is exactly the limbo this function
exists to close on every call.

That sentence describes the state this function AIMS at, and one half of the "none of them"
case went unenforced: a settled migration entry left the pause MARKER exactly where it was.
That is not a cosmetic asymmetry. The marker is what ``write_gate`` reads, and it denies EVERY
write path for the op_kinds it names -- including the copy-run trial that re-approval requires
-- so a capability whose flagged file the operator had already repaired stayed off, with the
repair done and no sanctioned route left that could finish it (a hand-``rm`` of a security
marker is exactly what this package exists to rule out). ``reconcile_state``
now closes that half too, but never on the mere ABSENCE of a queue entry: only on positive
proof, re-derived from the causes the marker itself records, that every one of them is
repaired. A marker recording no such cause -- which is what a pause resting on the operator's
own withdrawn approval materialises as -- is left exactly where it is, because no build-time
fact discharges a decision a person made. See ``_pause_release_is_proven``.

``reconcile_state`` NEVER flips ``accepted`` itself -- that is ``complete_migration``'s job (Task
B3, below). This module only makes the two materialized views agree with whatever ``accepted``
(and the migration queue) already say. Releasing a marker is not an exception to that: it grants
no acceptance, and a released capability is unpaused and UNACCEPTED.

The sanctioned resume/complete-migration tool (Task B3, F-63 fix)
------------------------------------------------------------------------------
Before ``complete_migration`` existed, there was NO sanctioned way to resume a paused capability:
``operator_acceptance.record_operator_acceptance`` closes the pending-migration QUEUE entry but
never touches the pause MARKER ``write_gate._load_paused_op_kinds`` actually reads, so an
operator/agent in the field had nothing to call except a hand ``rm`` of the marker files -- a
manual edit of a security-critical artifact, exactly the failure mode this whole package exists
to rule out elsewhere (see ``acceptance_ceremony``'s own "sole legitimate mechanism" framing).

``complete_migration(project_root, canonical_id, copy_run_proof_ref, operator_receipt_ref)``
closes that gap with ONE call, fail-safe ordered so a crash at any point never leaves the
capability live-authorized without also being reachable:

  1. Read the operator-acceptance receipt (already produced by the Step-6 flow this call
     completes) to route the correct ``capability_id``/``phase_id`` to the ceremony, and confirm
     the receipt names the SAME canonical capability this call was asked to complete -- a receipt
     for a different capability must never drive an acceptance (or a marker-clear) here.
  2. Drive ``acceptance_ceremony.accept_capability_for_live_use`` -- the SOLE writer of
     ``accepted: true`` -- directly (never ``operator_acceptance.record_operator_acceptance``,
     which MINTS a fresh receipt from raw operator-confirmation text; this function's caller
     already has a minted receipt REF, so the ceremony's own receipt-ref signature is the correct
     reuse point, not a second minting path). The ceremony re-verifies every invariant itself
     (proof validity, proof/receipt binding, phase match, hash-bound risk canon, wire-verified
     write path) and appends the durable acceptance-audit record as part of that SAME
     authoritative write -- this is the LIVENESS-ENABLING write. A crash before it completes
     leaves ``accepted`` at its PRIOR value (the ceremony's own atomic-write discipline; see that
     module's docstring) -- OFF, if this was a genuine resume.
  3. ONLY once acceptance holds: call ``reconcile_state`` (reused, not duplicated) to clear the
     pause marker and close the migration-queue entry. This is the LAST liveness-ENABLING step --
     a crash between step 2 and step 3 leaves ``accepted: true`` but the marker still PRESENT, so
     ``write_gate`` still denies the write (fail-safe OFF, not a half-open capability). Re-running
     ``complete_migration`` (or a bare ``reconcile_state`` call) against that same, already-
     accepted capability converges cleanly -- the ceremony's own idempotent
     already-accepted branch means step 2 performs no duplicate write/audit-append, and
     ``reconcile_state`` is idempotent by construction (see this module's own docstring above).

A4-FOLD (Task B3, REQUIRED): step 3's marker-clear is EVIDENCE-BOUND, never a blind
"clear whatever marker resolves to this id". Immediately before handing off to
``reconcile_state`` (whose own accepted-branch deletes the marker unconditionally once
``accepted`` is true), this function reads the EXISTING marker's own recorded ``canonical_id`` and
``paused_op_kinds`` and confirms they are NOT CONTRADICTED by the capability just accepted (its
resolved canonical id, and its proof's own ``op_kind``). A marker that is absent, or present but
carrying no contradicting evidence, is handed to ``reconcile_state`` to clear as normal. A marker
whose own recorded ``canonical_id`` names a DIFFERENT capability, whose recorded
``paused_op_kinds`` does not include the just-accepted operation, or whose informative state file
is present but unreadable/malformed, is left IN PLACE -- fail-closed, with a plain-language
``CompleteResult.reason`` -- rather than risk turning the WRONG capability's write path back on.
The B1 marker shape already stores ``canonical_id`` for exactly this check (see this module's own
A4-fold note in its ``_ensure_paused_marker``/``_merge_marker_state`` section above).

Fail-closed on broken state (never guesses over a corrupt file)
------------------------------------------------------------------------------
``build_capability_index`` (this package's own identity resolver) can detect that the descriptor
set or the migration queue file EXISTS but could not be read/parsed
(``CapabilityIndex.state_read_error``). When that is true, this module refuses to reconcile at
all and raises ``ReconcileStateError`` with a plain-language ``.operator_message`` (no traceback)
-- silently treating a broken state file as "no entry" could clear a marker (or leave one
missing) based on a picture that is actually incomplete, exactly the false-all-clear failure
class ``capability_health.py`` and ``write_gate.py`` already refuse to produce elsewhere in this
package. A ``canonical_id`` that does not resolve to a real capability module on disk raises
``external_write.capability_identity.IdentityResolutionError`` (already plain-language,
no traceback) -- this module does not wrap it further.

Reuse, not duplication, where a sanctioned primitive already exists
------------------------------------------------------------------------------
Closing a pending-migration entry reuses ``operator_acceptance.close_pending_migration_if_matched``
directly (same package, genuinely importable) rather than re-implementing the identity-corroborated
match-and-remove logic a second time. Resolving a raw name to its canonical identity reuses
``capability_identity.build_capability_index`` the same way every other lifecycle consumer in this
package does.

The pause-marker WRITE shape, by contrast, is duplicated-by-value from
``wizard/scripts/lib/upgrade_reconcile.py``'s ``_write_paused_live_write_state`` (never imported --
that module is BUILD-SIDE and this one ships into the operator's own runtime; the same
never-import-across-the-build/runtime-boundary discipline this package already documents
repeatedly, e.g. ``capability_identity.py``'s own module docstring and the
``DESCRIPTOR_SET_REL`` / ``MIGRATION_QUEUE_REL`` / ``PAUSED_MECHANISMS_DIR_REL`` constants
duplicated across ``write_gate.py`` / ``capability_health.py`` / ``capability_identity.py`` /
``upgrade_reconcile.py``). This module's own writer adds ONE new field the pre-existing shape
never carried: ``canonical_id`` (Task B1's A4-fold requirement) -- so a later evidence-bound
clearing check can verify a marker names the exact capability it claims to gate, regardless of
which of the two writers (this module, or the build-side upgrade-reconcile auto-pause) produced
it. ``write_gate._load_paused_op_kinds`` reads ONLY the ``paused_op_kinds`` key from each marker
file and ignores every other key present -- an added ``canonical_id`` key is inert to it (see
that function's own docstring: "A missing paused_op_kinds KEY ... is NOT malformed"; the
converse -- an extra key present -- is equally harmless, confirmed by reading its body, which
never enumerates or rejects unrecognized keys).

Idempotent by construction
------------------------------------------------------------------------------
Every write here first computes the DESIRED on-disk shape and compares it against what already
exists; a write only happens when they differ. A second call against unchanged inputs therefore
performs zero writes -- ``ReconcileResult.changed`` is ``False``, and the pause-marker directory,
the descriptor set, and the migration queue are byte-identical to the first call's result. This
is also what makes ``reconcile_state`` safe to re-run after a crash: whichever of the two ensured
writes (marker, migration-close) did not complete before the crash is simply retried, and
whichever one DID complete is left untouched, not rewritten with a new timestamp.

Conformant-rebuild acceptance-hash staleness (Task B2b, Phase 3 Cut 1)
------------------------------------------------------------------------------
B2 (``upgrade_reconcile._reset_accepted_for_scanner_red_capability``) closes the F-62 trust gap
for a rebuilt capability the AST bypass scanner finds RED. It does not close the OTHER half: a
capability whose code changed since acceptance but KEPT its ``run_operation`` /
``run_enveloped_operation`` call shape stays scanner-clean forever, so it never enters that
scanner-driven reset path at all -- yet its descriptor can still carry a now-stale
``accepted: true``, because ``write_gate`` authorizes on ``accepted is True`` alone and never
re-checks ``implementation_hash``.

``acceptance_hash_is_stale`` is the detector: True iff a capability is currently accepted AND its
freshly recomputed ``proof_hash.compute_implementation_hash`` no longer matches the
``implementation_hash`` recorded in its own acceptance audit record (the durable JSONL log
``acceptance_ceremony`` appends to on every successful flip -- see that module's own
``ACCEPTANCE_RECORD_SCHEMA`` / ``DEFAULT_AUDIT_LOG_PATH``). ``revoke_stale_acceptance`` is the
revoker: when the detector reports stale it forces ``accepted`` back to ``False`` (atomic write,
same convention as ``upgrade_reconcile``'s own reset), queues a re-trial entry in the
pending-migration queue, and then calls ``reconcile_state`` (reused, not duplicated) so the pause
marker/migration-queue materialized views become coherent with the just-revoked SSOT. This is a
DELIBERATE, DISCLOSED exception to ``reconcile_state``'s own "never flips accepted" contract
above -- ``reconcile_state`` itself is UNCHANGED (it still never flips accepted); the flip lives
here, in a separate, explicitly-named function, exactly mirroring how ``upgrade_reconcile.py``'s
B2 reset is a separate step from its own call into (plain) ``reconcile_state``.

Fail-safe direction (never silently keep accepted:true): if the accepted hash cannot be read (no
matching acceptance record, an unreadable/malformed audit log, or a malformed record) OR the
current hash cannot be recomputed (``proof_hash.ProofHashError`` -- an unregistered op_kind or a
missing dependency file), the capability is treated as STALE and revoked. A capability that was
never accepted, or whose hashes still match, is left completely undisturbed (idempotent).

CEILING (disclosed, must stay honest in any operator-facing prose): detection runs at
reconcile/completion-check time -- once per upgrade-reconcile pass or per explicit
``revoke_stale_acceptance`` call -- NEVER per-write. A stale acceptance stays live (write_gate
would still authorize it) until the next such check runs. This is the SAME ceiling
``acceptance_ceremony`` and ``proof_hash`` already disclose (build-time + operator-as-approver,
not a runtime/OS guarantee), extended to this revocation path.

Stdlib only -- this module ships into the operator's own runtime, ``agents/lib/external_write/``.
"""

from __future__ import annotations

import ast
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

# sys.path bootstrap (mirrors operator_acceptance.py / capability_registration.py): make the
# package parent importable when run as a direct script from the project root, so the sibling
# ``external_write.*`` imports resolve.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

# The ONE durable file replacement. Imported at module scope rather than lazily: it is
# stdlib-only and imports no sibling, so it closes no cycle -- unlike the deferred sibling
# imports elsewhere in this module, whose comments say why they are deferred.
from external_write import durable_write

from external_write.capability_identity import (  # noqa: E402
    build_capability_index,
    CAPABILITIES_DIR_REL,
    CAPABILITY_FILE_SUFFIX,
    CapabilityIdentity,
    IdentityResolutionError,
)
from external_write.operator_acceptance import (  # noqa: E402
    close_pending_migration_if_matched,
)
# (Cut 1.5 / v0.19.0, Task A -- V15-3 keystone) the ONE canonical open-bespoke-writer-bypass
# predicate; Task B added the state-mutating auto-reap to the same module. _ext_write_state's only
# intra-package import is ``external_write.scan`` (Task B, for the reap's real bypass verdict), and
# scan imports only ``external_write.zones`` + stdlib -- neither imports _ext_write_state or
# lifecycle_state, so this top-level import introduces no import cycle. check_completion consumes
# the predicate to make the gate go non-done PROJECT-WIDE on any open bespoke-writer entry, and
# reconcile_state calls the reap fail-safe -- see their uses below.
from external_write import _ext_write_state  # noqa: E402
# The project-scoped lock covering the four stores a lifecycle change touches. Reconciliation
# reads ``descriptor.accepted`` and the queue and then acts on what it read, so without this a
# concurrent revocation's hold is destroyed by a stale accepted branch -- reproduced end-to-end in
# real processes, not inferred. Module scope is safe: that module imports only stdlib.
from external_write import lifecycle_lock  # noqa: E402
# The ONE renderer of every operator-facing instruction about leaving a writer or
# trial-unit state. The completion message's per-file next step comes from here so
# there is exactly one author of that guidance in the package; a build-time gate
# refuses a second one. No cycle: the registry reaches neither this module nor
# capability_health (verified over the real sources by the writer-state cluster's
# own layering assertion, which requires the registry's closure to stay clear of
# this module's).
from external_write import state_actions  # noqa: E402
# THE canonical, gate-owned authorization-posture decision. Imported rather than
# re-derived: this module must never re-implement the risk-class routing or inspect
# `requires_accepted_phase` on its own, because a second implementation of an
# authorization decision IS the defect this family keeps re-finding. Module scope is safe
# and was measured in both directions: `write_gate`'s transitive module-scope set is
# {contracts, operations} and does not reach this module.
from external_write.write_gate import posture_permits_marker_release  # noqa: E402
# The ONE spelling of the session-start health invocation, which the re-trial entry's own
# next-step text names. It is declared in the manifest rather than in ``capability_health``
# because that module imports THIS one at module scope; the manifest imports nothing from the
# package at all, so it is the only safe home for a name both sides need.
from external_write.command_manifest import HEALTH_OVERALL_COMMAND  # noqa: E402
from external_write.proof_hash import (  # noqa: E402
    compute_implementation_hash,
    ProofHashError,
)
# (Task B3) The ceremony is the SOLE writer of accepted:true -- complete_migration drives it
# directly (never operator_acceptance.record_operator_acceptance, which mints a FRESH receipt
# from raw operator-confirmation text; complete_migration's caller already has a minted receipt
# ref). See this module's own "sanctioned resume/complete-migration tool" docstring section above.
# (Task B5) ``reduce_acceptance_log`` is reused (not reimplemented) for the completion gate's
# audit conjunct -- see the "Task B5" section near the end of this module -- and for this
# module's own ``_read_latest_acceptance_record``. It is the ONE function that answers "is this
# capability's acceptance current"; nothing here scans the log itself. The repudiation
# builder/appender come from the same module because that is where the log's event vocabulary is
# declared; the state TRANSITION those events drive lives here, in ``repudiate_acceptance``.
from external_write.acceptance_ceremony import (  # noqa: E402
    accept_capability_for_live_use,
    AcceptanceResult,
    ACCEPTANCE_STATUS_ACTIVE,
    ACCEPTANCE_STATUS_REPUDIATED,
    ACCEPTANCE_STATUS_UNREADABLE,
    append_repudiation_record,
    build_repudiation_record,
    reduce_acceptance_log,
)

# ---------------------------------------------------------------------------
# Project-root-relative locations this module reads/writes. Duplicated-by-value
# (never imported cross-module -- see module docstring) from the same-named
# constants in capability_health.py / capability_identity.py / write_gate.py /
# upgrade_reconcile.py.
# ---------------------------------------------------------------------------

DESCRIPTOR_SET_REL = "security/capability_descriptors.json"
MIGRATION_QUEUE_REL = "agents/handoffs/pending_migrations.json"
# (Task B2b) Duplicated-by-value from acceptance_ceremony.DEFAULT_AUDIT_LOG_PATH -- this module
# does not import acceptance_ceremony (no need to; it only ever READS this append-only log, never
# writes to it -- the ceremony remains the sole writer of an acceptance record).
ACCEPTANCE_LOG_REL = "security/capability_acceptance_log.jsonl"
# (Task B2b) Duplicated-by-value from acceptance_ceremony.PHASE_ID_KEY -- same "read-only,
# no import needed" rationale as ACCEPTANCE_LOG_REL above.
PHASE_ID_KEY = "phase_id"
PAUSED_MECHANISMS_DIR_REL = ".wizard/paused-mechanisms"
#: THIS PATH'S OWN DECLARED REASON FOR PAUSING, and it is now an AUTHORIZATION INPUT rather
#: than prose. `hold_classification.classify_marker_provenance` reads it as the CONSENT arm's
#: positive signature: a marker carrying no integrity provenance and carrying this exact reason
#: is a consent hold, which is the one class a supervised trial may be admitted through.
#:
#: PROMOTED TO A CONSTANT BECAUSE IT WAS SPELLED TWICE, in `_fresh_marker_state` and in
#: `_merge_marker_state`, and two agreeing copies of a string drift only when someone edits one
#: -- at which point two readers disagree about what a hold IS while every test still passes.
#: That is the "two paths that must agree" shape, and it becomes a safety shape the moment this
#: string decides a class. Both sites now reference this name.
#:
#: THE INTEGRITY SIDE IS DELIBERATELY *NOT* A CONSTANT HERE. Its reason is written by
#: `upgrade_reconcile`, which is TOOLKIT-side and cannot be imported from this emitted package,
#: so a constant here would be a second spelling of it rather than a single source. The
#: integrity arm therefore keys on that writer's four STRUCTURAL provenance fields instead
#: (`hold_classification.MARKER_INTEGRITY_PROVENANCE_FIELDS`), which are plain dict keys and
#: need no import to name. Measured across both integrity writers --
#: `_write_paused_live_write_state` and `_safe_pause_entrypoint` -- and both carry all four.
CONSENT_PAUSE_REASON = (
    "capability descriptor not accepted; migration pending (reconcile_state)")


class ReconcileStateError(Exception):
    """Raised by ``reconcile_state`` when the descriptor set or the pending-migration queue
    EXISTS but could not be read/parsed -- fail-closed: reconciling over a state file that
    might be hiding the true picture (an entry the corrupt file happens to be masking) risks
    clearing a marker that should stay, or leaving one missing that should exist. Plain-language
    ``.operator_message``, no traceback text -- this is read by whatever orchestrates the
    sanctioned resume/complete tool, never surfaced as a raw Python exception."""

    def __init__(self, operator_message: str) -> None:
        self.operator_message = operator_message
        super().__init__(operator_message)


@dataclass(frozen=True)
class ReconcileResult:
    """Outcome of one ``reconcile_state`` call.

    canonical_id:     the resolved canonical capability id this call reconciled.
    accepted:         the SSOT value read from the descriptor's ``accepted`` field for this
                       capability (``False`` when no descriptor entry exists at all).
    marker_present:   True iff a pause marker exists for this capability AFTER this call.
    migration_open:   True iff the pending-migration queue still carries an entry for this
                       capability AFTER this call.
    changed:          True iff this call actually wrote/removed anything on disk. A second,
                       back-to-back call against unchanged inputs always yields ``False`` here
                       (see module docstring's "Idempotent by construction").
    """
    canonical_id: str
    accepted: bool
    marker_present: bool
    migration_open: bool
    changed: bool


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path: Path, text: str) -> None:
    """This module's name for the ONE durable replacement. See ``durable_write``.

    ★ THE PARENT-DIRECTORY FSYNC WAS ONCE MISSING HERE, and the repair is why the hold ledger's
    own sentence about "the part the project's other atomic writers omit" had gone stale -- this
    function was one of the writers it described, and it stopped being one. Both docstrings now
    point at the shared core instead of each describing a sequence neither spells any more.
    Without that fsync the RENAME itself is not guaranteed durable, so a committed write can
    vanish across a crash while its temporary file is already gone -- for a pause record, that
    is a refusal that was reported as written and is not on disk.
    """
    durable_write.durable_replace(path, text, tmp_prefix=".lifecycle_state.")


def _load_descriptor_set(root: Path) -> List[Dict[str, Any]]:
    """Fail-safe loader for the FULL descriptor entry list (mirrors
    ``write_gate.load_descriptor_set`` / ``upgrade_reconcile._load_capability_descriptor_set``'s
    own fail-safe convention: absent/unreadable/malformed/non-array all resolve to ``[]``).
    Only reached after the caller has already confirmed (via
    ``CapabilityIndex.state_read_error``) that this same file is not present-but-broken, so a
    further exception here is unexpected -- kept anyway as defense in depth, never a raise."""
    path = root / DESCRIPTOR_SET_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _load_migration_queue(root: Path) -> List[Dict[str, Any]]:
    """Fail-safe loader for the pending-migration queue's full entry list -- same convention
    and same "already confirmed not present-but-broken" precondition as ``_load_descriptor_set``
    above."""
    path = root / MIGRATION_QUEUE_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _find_descriptor_entry(descriptor_set: List[Dict[str, Any]],
                            aliases: FrozenSet[str]) -> Optional[Dict[str, Any]]:
    """The descriptor entry (if any) whose ``id`` is one of this capability's known aliases.
    ``aliases`` is the authoritative membership set from ``CapabilityIdentity`` -- never just
    the bare canonical id (see that dataclass's own docstring on why ``descriptor_id`` alone is
    not exhaustive)."""
    for entry in descriptor_set:
        if isinstance(entry, dict) and entry.get("id") in aliases:
            return entry
    return None


def _migration_open(migration_queue: List[Dict[str, Any]], aliases: FrozenSet[str]) -> bool:
    """True iff the pending-migration queue carries at least one entry whose ``mechanism_id``
    is one of this capability's known aliases."""
    return any(
        isinstance(e, dict) and e.get("mechanism_id") in aliases for e in migration_queue
    )


def _extract_op_kind_literal(source_text: str) -> List[str]:
    """Statically extract a module-level ``OP_KIND = "<literal>"`` string assignment from a
    capability module's own source -- AST parse only, NEVER imported/executed. Duplicated-by-value
    from ``upgrade_reconcile._extract_op_kind_literal`` (see module docstring's "Reuse, not
    duplication" section on why the WRITE shape is duplicated rather than imported across the
    build/runtime boundary). Module-level only (``tree.body``, not ``ast.walk``) -- matches the
    real emitted form (``capability_code_scaffold.py``'s ``render_capability_module`` always
    writes ``OP_KIND = "..."`` at module scope). Returns ``[]`` when the source does not parse,
    the file cannot be read, or no such literal assignment is present -- fail-closed/empty-safe,
    never guesses."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        if isinstance(target, ast.Name) and target.id == "OP_KIND":
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return [value.value]
    return []


def _resolve_op_kinds(root: Path, canonical_id: str) -> List[str]:
    """The ``paused_op_kinds`` to record for ``canonical_id`` -- read from the capability's own
    module source at its canonical, module-derived path
    (``agents/capabilities/<canonical_id>_capability.py`` -- guaranteed to exist here, since
    resolving ``canonical_id`` via the module_stem namespace already requires that exact file to
    be on disk). Empty-safe: an unreadable/unparsable file or a module carrying no ``OP_KIND``
    literal yields ``[]``, never a fabricated value."""
    path = root / CAPABILITIES_DIR_REL / f"{canonical_id}{CAPABILITY_FILE_SUFFIX}"
    try:
        source_text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return _extract_op_kind_literal(source_text)


def _pause_marker_path(root: Path, canonical_id: str) -> Path:
    return root / PAUSED_MECHANISMS_DIR_REL / f"{canonical_id}.pause"


def _pause_state_path(root: Path, canonical_id: str) -> Path:
    return root / PAUSED_MECHANISMS_DIR_REL / f"{canonical_id}.json"


def _read_existing_marker_state(root: Path, canonical_id: str) -> Optional[Dict[str, Any]]:
    path = _pause_state_path(root, canonical_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _fresh_marker_state(canonical_id: str, desired_op_kinds: List[str]) -> Dict[str, Any]:
    """The full marker shape written when NO prior marker exists at all for ``canonical_id``."""
    return {
        "mechanism_id": canonical_id,
        "canonical_id": canonical_id,
        "writer_relpath": f"{CAPABILITIES_DIR_REL}/{canonical_id}{CAPABILITY_FILE_SUFFIX}",
        "entrypoint_relpath": None,
        "state": "paused_live_write",
        "paused_op_kinds": desired_op_kinds,
        "paused_at": _utcnow_iso(),
        "reason": CONSENT_PAUSE_REASON,
        "credentials_preserved": True,
        "migration_status": "pending",
    }


def _merge_marker_state(existing: Dict[str, Any], canonical_id: str,
                         desired_op_kinds: List[str]) -> Dict[str, Any]:
    """(Coordinator review, must-fix #1) MERGE onto an existing marker -- never replace it
    wholesale. The COMMON case this exists for: a marker written by
    ``upgrade_reconcile._write_paused_live_write_state`` at upgrade time carries diagnostic
    fields this module knows nothing about (``from_version``, ``to_version``, ``violations``,
    a specific upgrade-time ``reason``) and, being written before this task, carries NO
    ``canonical_id``. A full-rewrite would silently destroy which-upgrade-introduced-the-
    violation context the first time ``reconcile_state`` ever touched that marker.

    Every existing key is preserved untouched EXCEPT ``mechanism_id``/``canonical_id`` (set to
    the resolved canonical id -- back-filling ``canonical_id`` onto a pre-B1 marker is exactly
    the point) and ``paused_op_kinds`` (refreshed if the capability's own ``OP_KIND`` changed
    since the marker was written). ``setdefault`` fills in any of this module's own baseline
    keys a hand-seeded or unusually minimal existing marker happens to be missing -- it never
    overwrites a key already present."""
    merged = dict(existing)
    merged["mechanism_id"] = canonical_id
    merged["canonical_id"] = canonical_id
    merged["paused_op_kinds"] = desired_op_kinds
    merged.setdefault("writer_relpath", f"{CAPABILITIES_DIR_REL}/{canonical_id}{CAPABILITY_FILE_SUFFIX}")
    merged.setdefault("entrypoint_relpath", None)
    merged.setdefault("state", "paused_live_write")
    merged.setdefault("paused_at", _utcnow_iso())
    #: ``setdefault`` AND NOT AN ASSIGNMENT, and that is now load-bearing for classification as
    #: well as for diagnostics: an upgrade-time integrity marker keeps its OWN reason here, so a
    #: merged marker still classifies ``integrity`` rather than being restamped as consent.
    merged.setdefault("reason", CONSENT_PAUSE_REASON)
    merged.setdefault("credentials_preserved", True)
    merged.setdefault("migration_status", "pending")
    return merged


def _project_root_of(root) -> str:
    """The project root as a string, for the modules that take one."""
    return str(root)


def bootstrap_hold_ledger(root, migration_queue) -> Dict[str, Any]:
    """Give a project that has only MARKERS a hold ledger derived from them. Returns a report.

    WHY THIS EXISTS: without it the ledger only ever describes holds observed after it shipped, so
    every project that already has a paused capability would have an authority that says nothing
    about the thing actually holding it.

    ★ IT REFUSES RATHER THAN UNDERSTATING. Three conditions abort it, and each is the fail-closed
    direction:

      * **a ledger already exists** in any state -- this creates, it never merges, and merging
        into a log whose head it did not read is the lost-update it is locked against;
      * **any marker is malformed** -- the marker loader answers ``None`` for the whole directory
        when one file is unreadable, and a ledger built from a partial read would UNDERSTATE what
        is held. Understating a hold set is fail-OPEN at a write-authorizing surface;
      * **any marker cannot be attributed** -- an unattributed marker holds every capability
        project-wide, and a hold record needs a capability to name. There is no faithful way to
        write that as one hold, so nothing is written at all.

    Nothing is lost by refusing: the gate unions the ledger WITH the markers, so a project with no
    ledger is refused exactly as it is today. The ledger is an addition, not a replacement, which
    is precisely what makes aborting safe.

    ★ AND THE DERIVATION IS ONE TRANSACTION, so a failure partway through writes NOTHING and the
    bootstrap can simply be run again. An earlier form appended once per capability and, on a
    mid-way failure, left the holds it had already written -- recorded here because that outcome
    was PERMANENT rather than merely untidy: an understating ledger is fail-open, and the first
    refusal above means this function can never afterwards complete a log it partly wrote.

    THE MARKER PARSER IS NOT RE-IMPLEMENTED. It reuses the gate's own loader, so there is one
    answer to what a marker directory says -- including its corroborated-only rule, where a marker
    whose declared id disagrees with its filename is corrupt and refuses everything.

    A marker whose capability has NO queue entry becomes an ``unknown``-class hold, deliberately:
    the pause is real and its cause cannot be established, and ``unknown`` is the class that
    refuses and that no consent trial can release. Guessing ``consent`` there would invent a
    releasable state out of missing evidence.
    """
    report: Dict[str, Any] = {"created": False, "holds": 0, "reason": ""}
    try:
        from external_write import hold_classification as _hc
        from external_write import hold_ledger as _hl
        from external_write import write_gate as _wg
    except Exception as exc:  # pragma: no cover - import-shape guard
        report["reason"] = f"the modules this needs are not importable: {exc!r}"
        return report

    view = _hl.active_holds(str(root))
    if view.status != _hl.STATUS_ABSENT:
        report["reason"] = (
            f"a hold ledger already exists (status {view.status!r}); this creates one and never "
            "merges into one")
        return report

    holds = _wg._load_capability_holds(str(root / PAUSED_MECHANISMS_DIR_REL))
    if holds is None:
        report["reason"] = (
            "the pause markers could not be read as a whole, so a ledger built from them would "
            "understate what is held. Nothing was written")
        return report
    if holds.unattributed:
        report["reason"] = (
            "at least one pause marker declares no capability it belongs to. Such a marker holds "
            "every capability, and a hold record has to name one, so there is no faithful way to "
            "write it. Nothing was written")
        return report
    if not holds.scoped:
        report["reason"] = "no pause markers to derive holds from"
        return report

    transitions = []
    for capability_id in sorted(holds.scoped):
        op_kinds = sorted(holds.scoped[capability_id])
        if not op_kinds:
            continue
        facts = _hc.capability_hold_facts(migration_queue, capability_id)
        #: ★ THE CLASS COMES FROM THE MARKER, THE EVIDENCE STILL COMES FROM THE QUEUE, and the
        #: split is the whole repair. This used to read ``facts.hold_class`` -- a queue lookup on
        #: the marker's declared OWNER -- which is the seam ``hold_ledger``'s own opening
        #: rationale forbids: "owner is not cause". The queue entries remain genuine EVIDENCE of
        #: a queued cause and are still recorded as such; what they may not do is DECIDE the
        #: class, because a resolved integrity entry is invisible to the queue classifier while
        #: the marker still carries the integrity provenance.
        #:
        #: ONE CLASSIFIER, CONSUMED BY BOTH WRITERS. ``_record_hold_in_ledger`` calls the same
        #: function over the same marker, which is what stops the previous repair's measured
        #: INERTNESS: ``derive_hold_id`` hashes the class, so two writers disagreeing about it
        #: move the id, and the recorder then reads the move as "the cause MOVED", resolves the
        #: protected hold and opens a dischargeable ``consent`` one in its place.
        hold_class = _hc.resolve_hold_class(holds.marker_state.get(capability_id), facts)
        evidence = list(facts.evidence) if facts.evidence else [
            {"derived_from": "pause_marker", "capability_id": capability_id,
             "op_kinds": op_kinds}]
        cycle_id = _hl.derive_cycle_id(evidence)
        transitions.append({
            "kind": _hl.EVENT_HOLD_OPENED,
            "hold_id": _hl.derive_hold_id(capability_id, cycle_id, hold_class, op_kinds),
            "capability_id": capability_id, "hold_class": hold_class,
            "op_kinds": op_kinds, "cycle_id": cycle_id, "cause_evidence": evidence})
    if not transitions:
        report["reason"] = (
            "the pause markers name no operation kind, so there is no hold to derive")
        return report
    try:
        # ESTABLISH, never append. Appending against an absent ledger used to CREATE one, so this
        # derivation and a single per-capability record were the same operation as far as the log
        # was concerned -- which is how a bootstrap that aborted to avoid understating could be
        # followed, one statement later, by a log that understated.
        _hl.establish_ledger(str(root), initial_holds=transitions)
    except Exception as exc:
        report["reason"] = (
            f"deriving the holds failed: {exc!r}. NOTHING was written -- the whole derivation is "
            "ONE transaction, so this bootstrap can simply be run again")
        return report
    report["created"] = True
    report["holds"] = len(transitions)
    return report


def _record_hold_in_ledger(root, canonical_id: str, migration_queue, paused_op_kinds) -> None:
    """PROJECT the pause into the hold ledger, which is becoming the one authority for it.

    Best-effort and NEVER raising into reconcile: today the ledger is ADDITIVE at the gate (a
    hold recorded in either the ledger or a marker holds), so a ledger this cannot write is a
    ledger that contributes nothing -- exactly the marker behaviour that already exists. Raising
    here would make a brand-new store able to break a reconcile that has always worked, which is
    the check-that-bricks-everything trap.

    That posture is a STAGE, not a permanent one, and it inverts when the ledger becomes
    authoritative: at that point a ledger that cannot be written must refuse, because the marker
    will no longer be a second source to fall back on.

    IDEMPOTENT BY DERIVATION, not by a flag: the hold's id is a digest of its capability and its
    cause, so a reconcile that runs on every status read recomputes the SAME id and recognises it
    as already open. A random id here would append a hold per read and the reducer would then
    refuse the log for opening one hold twice -- a self-inflicted brick.
    """
    try:
        from external_write import hold_classification as _hc
        from external_write import hold_ledger as _hl
        from external_write import write_gate as _wg
        facts = _hc.capability_hold_facts(migration_queue, canonical_id)
        if facts.hold_class is None:
            # NOTHING QUEUED ABOUT THIS CAPABILITY -- unchanged, and deliberately still keyed on
            # the QUEUE. This is not a class decision; it is "is there anything to record", and
            # the only caller reaches this line inside its `migration_open` branch, so an entry
            # exists there by construction. Widening it to record from a marker alone would
            # change WHICH capabilities get a hold, which is a different decision from what
            # class their hold has, and it is not this repair's.
            return
        view = _hl.active_holds(_project_root_of(root))
        if view.status in (_hl.STATUS_UNREADABLE, _hl.STATUS_MALFORMED):
            return
        # ★ THE CLASS COMES FROM THE MARKER, THROUGH THE ONE LOADER. Owner is not cause: a queue
        # entry for this capability proves it has a queued cause, never that its MARKER was
        # written by that cause. Read through `_load_capability_holds` rather than
        # `_read_existing_marker_state` on purpose -- the loader carries the corroborated-only
        # rule (a declared id disagreeing with its filename is CORRUPT) and the fail-closed
        # refusals, and a direct single-marker read has neither, so a mis-stamped marker could
        # supply provenance for a capability it was not written about.
        #
        # `None` FROM THE LOADER IS FAIL-CLOSED, NOT AN ERROR: it means the marker directory as a
        # whole could not be read, and the classifier answers `unknown` for a missing mapping.
        # That is not a new brick -- one unreadable marker ALREADY refuses every write at the
        # gate -- it is the same refusal expressed in the log. What it must never become is an
        # owner-derived `consent`, which is the one class a trial can discharge.
        _holds = _wg._load_capability_holds(
            str(Path(_project_root_of(root)) / PAUSED_MECHANISMS_DIR_REL))
        hold_class = _hc.resolve_hold_class(
            _holds.marker_state.get(canonical_id) if _holds is not None else None, facts)
        # The CYCLE still derives from the queue evidence, exactly as the migration's does, so
        # the two writers agree on the id and the recorder recognises the migration's own hold
        # instead of reading it as a moved cause.
        cycle_id = _hl.derive_cycle_id(list(facts.evidence))
        hold_id = _hl.derive_hold_id(canonical_id, cycle_id, hold_class,
                                     list(paused_op_kinds))
        if any(h.hold_id == hold_id for h in view.holds):
            return
        existing_holds = _hl.active_holds_for(view, canonical_id)
        # ★★ THE DOWNGRADE BAN, AND WITHOUT IT EVERYTHING ABOVE IS INERT. `derive_hold_id` hashes
        # the class, so the moment an existing hold's class differs from this one the id moves and
        # the loop below reads it as "the cause MOVED" -- resolving the protected hold and opening
        # the replacement. That is right for a genuine cause move and catastrophic for a
        # downgrade, and it is precisely how the previous attempt at this repair was measured
        # inert: migration writes `unknown`, recorder replaces it with `consent`, one statement
        # later, suite green.
        #
        # ABORT THE WHOLE RECORDING rather than open the new hold beside the protected one. Two
        # holds can legitimately coexist -- the reducer keys by id -- but adding a dischargeable
        # `consent` hold next to an unresolved `integrity` one is the widening this exists to
        # prevent. The protected hold stands and the log is untouched.
        if any(not _hc.may_supersede(existing.hold_class, hold_class)
               for existing in existing_holds):
            return
        transitions = []
        for existing in existing_holds:
            # The cause MOVED: a fresh revocation or a new violation produces a new cycle, so the
            # prior hold is resolved and a new one opened rather than the old one edited. An
            # append-only log records the transition; it does not rewrite the past.
            #
            # ONE TRANSACTION, NOT TWO. Committed separately, a crash or a competing writer
            # between the resolve and the open leaves the prior hold resolved and the replacement
            # never opened -- so the ledger reports NO active hold for a capability that is still
            # held. The marker union masks that today; it is a fail-open the moment this log is
            # the authority. The window is BETWEEN the two commits, so no care at this call site
            # can close it: they have to be one commit.
            transitions.append({"kind": _hl.EVENT_HOLD_RESOLVED, "hold_id": existing.hold_id})
        transitions.append({
            "kind": _hl.EVENT_HOLD_OPENED, "hold_id": hold_id,
            # THE MARKER'S CLASS, and the SAME value the id above was derived from. Reading
            # `facts.hold_class` here while deriving the id from the marker's class would write a
            # hold whose recorded class disagrees with its own identity -- the "two paths that
            # must agree" shape inside one dict literal.
            "capability_id": canonical_id, "hold_class": hold_class,
            "op_kinds": list(paused_op_kinds), "cycle_id": cycle_id,
            "cause_evidence": list(facts.evidence)})
        _hl.append_events(_project_root_of(root), transitions=transitions,
                          expected_head_event_id=view.head_event_id)
    except Exception:
        return


def _resolve_hold_in_ledger(root, canonical_id: str) -> None:
    """Resolve this capability's active ledger hold, if it has one. Same best-effort posture and
    the same reason as the recorder above."""
    try:
        from external_write import hold_ledger as _hl
        view = _hl.active_holds(_project_root_of(root))
        if view.status != _hl.STATUS_OK:
            return
        existing_holds = _hl.active_holds_for(view, canonical_id)
        if not existing_holds:
            return
        # EVERY hold this capability has, in ONE transaction. Resolving only the first left the
        # rest open while the marker was cleared -- the log holding a capability with no marker
        # left to explain it.
        _hl.append_events(
            _project_root_of(root),
            transitions=[{"kind": _hl.EVENT_HOLD_RESOLVED, "hold_id": h.hold_id}
                         for h in existing_holds],
            expected_head_event_id=view.head_event_id)
    except Exception:
        return


def _ensure_paused_marker(root: Path, canonical_id: str, paused_op_kinds: List[str]) -> bool:
    """Ensure a pause marker exists for ``canonical_id`` with the given ``paused_op_kinds`` AND
    the resolved ``canonical_id`` recorded alongside it (Task B1's A4-fold requirement).

    MERGES onto an existing marker rather than replacing it wholesale (see
    ``_merge_marker_state``'s own docstring) -- a marker this module did not itself write (the
    common case: one written by the build-side upgrade-reconcile auto-pause at upgrade time)
    carries diagnostic fields this function must never discard.

    Idempotent: computes the desired ``.json`` state and only rewrites when the existing one
    (if any) does not already match -- a second call against the same inputs performs no write
    (see module docstring). The ``.pause`` touch-file sentinel is created once and never
    rewritten (it carries no content to compare). Returns True iff anything was written this
    call."""
    changed = False
    marker_dir = root / PAUSED_MECHANISMS_DIR_REL
    pause_path = _pause_marker_path(root, canonical_id)

    # ★ CANONICAL ORDER, so the caller's order cannot decide whether a rewrite happens. The
    # comparison below is a list equality, and this function runs on EVERY status read via
    # reconcile -- so with the caller's raw order, the same op_kinds arriving as ["b","a"] instead
    # of ["a","b"] rewrote the marker and reported `changed` on a read path, indefinitely.
    # Sorting the DESIRED value (rather than loosening the comparison to a set) also makes an
    # existing non-canonical marker converge: it is rewritten once, and then matches forever.
    # Operation kinds are a set semantically; nothing downstream reads their order.
    desired_op_kinds = sorted(set(paused_op_kinds))
    existing = _read_existing_marker_state(root, canonical_id)

    if existing is None:
        state = _fresh_marker_state(canonical_id, desired_op_kinds)
    else:
        already_correct = (
            existing.get("canonical_id") == canonical_id
            and existing.get("mechanism_id") == canonical_id
            and existing.get("paused_op_kinds") == desired_op_kinds
        )
        if already_correct:
            # The state record is right. The SENTINEL may still be missing -- either because a
            # crash landed between the two writes below, or because something removed it -- and
            # the entrypoint guard reads that file alone, so a missing one silently un-gates the
            # wrapper while everything else still reports paused. Restore it here rather than
            # waiting for the state record to change, which it may never do.
            if not pause_path.exists():
                marker_dir.mkdir(parents=True, exist_ok=True)
                pause_path.write_text("", encoding="utf-8")
                changed = True
            return changed
        state = _merge_marker_state(existing, canonical_id, desired_op_kinds)

    # ★ THE ENFORCING ARTIFACT IS WRITTEN FIRST, AND THE SENTINEL SECOND. The order used to be
    # the other way round, and the two artifacts are read by DIFFERENT consumers: the write gate
    # reads the ``.json`` pause-state record ONLY (it contains no reference to the sentinel at
    # all), while the health surface answers "paused" on EITHER file and the inserted entrypoint
    # guard's own existence test reads the SENTINEL alone.
    #
    # So a crash between the two used to be able to leave the sentinel with no state record --
    # and for a capability shape that has no entrypoint wrapper to gate, that is the worst
    # available combination: the status surface REPORTS the capability as switched off while the
    # write gate refuses nothing. A claim with no enforcement behind it.
    #
    # Written in this order, a crash leaves either nothing at all, or the enforcing record with
    # no sentinel -- refused at the write gate rather than merely described as paused. The
    # sentinel is then restored by the next reconcile, which runs on every status read.
    _atomic_write(
        _pause_state_path(root, canonical_id),
        json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )
    if not pause_path.exists():
        marker_dir.mkdir(parents=True, exist_ok=True)
        pause_path.write_text("", encoding="utf-8")
    return True


def _clear_paused_marker(root: Path, canonical_id: str) -> bool:
    """Remove both marker files for ``canonical_id`` if present. Idempotent: a second call
    against an already-clear marker directory performs no filesystem write and returns False.
    "Un-pausing is a side effect of reconciling accepted:true" -- mirrors
    ``upgrade_reconcile.py``'s own documented convention that clearing a marker is exactly
    deleting it, never editing it in place."""
    changed = False
    for path in (_pause_marker_path(root, canonical_id), _pause_state_path(root, canonical_id)):
        if path.exists():
            path.unlink()
            changed = True
    return changed


#: Sentinel for "this marker does not carry the key at all", so an ABSENT key can be told apart
#: from a recorded ``null``. A plain ``dict.get`` collapses them, and for a key whose whole job
#: is to say whether a wrapper was gated, "nobody said" must refuse where "there is none" passes.
#: An object() can never equal a value decoded from JSON, which a string sentinel could.
_MARKER_KEY_ABSENT = object()


def _pause_release_is_proven(root: Path, canonical_id: str) -> bool:
    """May this capability's pause marker be released -- WITHOUT an acceptance -- on the
    strength of the causes the marker itself records?

    THE STATE THIS EXISTS FOR. An upgrade that finds a capability's own module scanner-red
    writes a marker recording the violations it found and the file's pause-time content hash,
    and queues a repair ticket. The operator repairs the file; the stateless self-heal at the
    top of ``reconcile_state`` settles the ticket. Nothing removed the MARKER -- and the marker
    is what ``write_gate`` reads, so every write path for that op_kind stays refused, including
    the trial that re-approval requires. The repair is done and the capability cannot leave the
    pause. This is the exit.

    THE MARKER IS THE AUTHORITY for what must be re-evaluated, and the answer must be POSITIVE
    for every cause it records. Silence refuses:

    * **the pending-migrations queue FILE is not present -> refuse.** See "AN ABSENT QUEUE"
      below; this is a precondition on the evidence, not on the marker.
    * no marker state file (or it cannot be read, or it is not an object) -> refuse.
    * ``violations`` absent, not a list, or EMPTY -> refuse. An empty authoritative cause set
      is not "there was nothing wrong"; it is "this marker records no build-time cause", which
      is exactly what a pause resting on the operator's own decision looks like, and exactly
      what a delete-then-rebuild of ANY marker produces. Reading "no cause recorded" as "no
      cause exists" would release both.
    * any recorded cause that is not an object, or carries no usable ``path`` -> refuse.
    * ``entrypoint_relpath`` recorded as anything other than an explicit ``null`` -- INCLUDING
      not recorded at all -> refuse. A marker naming a wrapper belongs to the entrypoint-gating
      pause, whose guard this release never examined and must not lift; and an ABSENT key is
      not the claim "there is no wrapper", it is nobody having said. ``dict.get`` collapses
      those two into ``None``, which made this the one shape check in the function written
      fail-OPEN, so it reads through a sentinel instead. No producer in this package writes
      such a marker -- all four write the key explicitly -- so this is about a hand-authored or
      foreign one, and it matters because ``_ensure_paused_marker`` leaves an already-correct
      marker alone, so the shape persists once it exists.
    * any recorded cause path whose repair is not PROVEN -> refuse.

    "Proven" is not this function's own judgement: it is ``_ext_write_state.file_repair_is_
    proven``, the same rule -- and the same single implementation of it -- that decides whether
    the self-heal may settle a repair ticket. **Read that function for the ORDER of its
    conjuncts, because the order is load-bearing here:** a cause path whose file no longer
    EXISTS is proven on that alone, before any baseline is consulted -- the flagged code is
    gone, which is proof enough and is the same answer the self-heal gives. Only a cause path
    whose file is still present needs the pause-time baseline, and the marker binds its one
    recorded baseline to one file (``writer_relpath``), so a still-present cause path naming
    any other file has none and refuses: nothing proves it CHANGED, and "it scans clean now"
    alone is the generic check this must never degenerate into. It is a presence-of-unresolved-
    violation test throughout, never an attribution one -- a repair that fixes the recorded
    violation and introduces a different one does not pass.

    AN ABSENT QUEUE IS NOT AN EMPTY QUEUE, and this is the only decision in the module that has
    to care. The release's whole premise is that this capability's repair ticket was SETTLED --
    read off the queue by the caller. ``_load_migration_queue`` resolves an absent file to
    ``[]``, and so does every other reader in this package; for a block-PRESERVING decision
    that is harmless, and it must stay that way (a fresh project has no queue file at all, and
    refusing to reconcile one would strand every project that never queued anything). But for
    this, the one block-REMOVING decision here, "the file is gone" is an absence of EVIDENCE,
    not evidence of absence -- and the file is the only durable record of a withdrawn approval.
    Deleting it must not un-block what that withdrawal was holding. So the release requires a
    queue file it actually read. Settling the last ticket rewrites that file to ``[]`` and
    never removes it, so the ordinary repaired capability is unaffected; a missing file means
    something outside this package took it. Absent and unreadable are deliberately NOT
    distinguished here (unlike ``write_gate._load_paused_op_kinds``, which must, because its
    two cases have opposite outcomes) -- here both refuse, so conflating them is safe.

    THE BOUND that buys, stated rather than left to be discovered: a capability whose marker
    records repaired causes, whose queue file has been removed, now stays paused until that
    file is back. Nothing in this package removes it, so reaching that state takes a deletion
    from outside; ``accepted`` is ``False`` throughout, so every gated operation is refused by
    acceptance anyway; and it clears the moment the queue file exists again -- restored by
    hand, or re-created by any later upgrade or revocation, both of which write it if it is
    missing.

    WHAT A TRUE ANSWER DOES NOT DO. It does not accept anything. The descriptor's ``accepted``
    flag is untouched by this whole path, so the capability lands unpaused and UNACCEPTED, and
    ``accepted`` remains the sole release for an ordinary live write. Closing a build-time
    repair record is a fact this side is entitled to verify; an operator's approval is not, and
    a machine writing one would be forging it.

    WHERE IT IS CALLED FROM, and why that is the only safe place: ``reconcile_state``'s third
    branch, reached only when NOTHING is queued for this capability. It is what keeps the
    release convergent -- clearing a marker while its entry is still open would simply have the
    branch above re-create it, cause-free, and a cause-free marker is one no later repair can
    ever release.

    TWO INDEPENDENT THINGS keep a consent-class pause shut, and they cover different ground, so
    neither is spare. The branch condition covers all of it while the entry is open, and no
    path in this package removes a re-trial entry except an acceptance (which takes the FIRST
    branch, not this one). The cause-set refusal above covers what is left if such an entry
    ever leaves the queue some other way -- a hand-edit -- because the marker a re-trial
    produces is written from nothing and records no cause. Where they differ: a marker that
    recorded gate-violation causes and was LATER held open by a withdrawn approval is covered
    by the branch condition alone. Both are asserted, separately, in the tests."""
    if not (root / MIGRATION_QUEUE_REL).exists():
        # No queue to have read -> nothing establishes this capability's ticket was SETTLED
        # rather than deleted. `.exists()` swallows a permission error into False, which here
        # is the same refusal, so the two need not be told apart.
        return False

    marker = _read_existing_marker_state(root, canonical_id)
    if marker is None:
        return False  # absent, unreadable, malformed, or not an object -> nothing proven.

    if marker.get("entrypoint_relpath", _MARKER_KEY_ABSENT) is not None:
        # Set -> a gated wrapper's marker, not this release's to lift. ABSENT -> the sentinel,
        # which is also not None -> refuse. Only an explicitly recorded null passes.
        return False

    recorded_causes = marker.get("violations")
    if not isinstance(recorded_causes, list) or not recorded_causes:
        return False  # no recorded cause -> refuse (never read as "no cause exists").

    baseline_relpath = marker.get("writer_relpath")
    baseline_hash = marker.get("paused_content_sha256")

    cause_relpaths: List[str] = []
    for cause in recorded_causes:
        if not isinstance(cause, dict):
            return False
        cause_path = cause.get("path")
        if not isinstance(cause_path, str) or not cause_path:
            return False
        if cause_path not in cause_relpaths:
            cause_relpaths.append(cause_path)

    for cause_path in cause_relpaths:
        recorded_hash = baseline_hash if cause_path == baseline_relpath else None
        if not _ext_write_state.file_repair_is_proven(str(root), cause_path, recorded_hash):
            return False
    return True


# ★ ``_consent_release_is_authorized`` WAS DELETED HERE (2026-08-21), with its caller.
#
# It decided whether an operator's REQUEST to earn approval back authorized clearing the pause
# marker. It does not, and the mechanism is refuted: a request is not a trial, and the marker is
# what the trial removes. It also read only the reapproval store, never the keep-disabled store,
# so both operator decisions could bind at once and each surface answered from its own half.
#
# Deleted rather than left unreachable. Dead code implementing a rejected authorization is a
# re-wiring hazard, and both independent reviewers said remove rather than gate.
#
# THE TWO SYMBOLS THIS ORPHANS ARE RECORDED RATHER THAN HIDDEN, because a mechanism nothing calls
# is a defect by this project's own rules and pretending otherwise is how one gets believed:
#   * ``write_gate.posture_permits_marker_release`` -- its ONLY production caller was in here.
#     Retained: its question (does every affected ordinary-live op require acceptance?) is
#     exactly what the bounded-sample work needs, and it is mutation-proven. It enforces NOTHING
#     today.
#   * ``capability_reapproval.reapproval_requests`` -- its only production reader was in here, so
#     the operator's request record is now WRITE-ONLY until the trial-permit work consumes it.
#     That is the intended interim state: the record survives, the release mechanism does not.


def reconcile_state(project_root: str, canonical_id: str) -> ReconcileResult:
    """Reconcile one capability's materialized views against the SSOT, HOLDING THE PROJECT
    LIFECYCLE LOCK across the whole read-decide-act sequence.

    See ``_reconcile_state_unlocked`` below for what the reconciliation itself does; this wrapper
    exists only to hold the lock, and it is deliberately a separate function so that the locked
    boundary is visible at the call site rather than buried in a 150-line body.

    WHY THE LOCK IS TAKEN UNCONDITIONALLY RATHER THAN ONLY ON THE MUTATING BRANCHES. The cheap
    version -- a read-only probe deciding whether a mutation is needed, then locking only if so --
    requires a SECOND implementation of the decision this function already makes, and "two paths
    that must agree" is the shape of this family's worst defects. The legitimate form is one
    decision function evaluated twice against two snapshots, which is a real restructuring of the
    body below and is deliberately NOT attempted here: this change must not alter what
    reconciliation decides, only who may be deciding it at the same time.

    The cost that buys is that a reconcile serializes against other reconciles. It is paid down at
    the place it actually accumulates -- see ``reconcile_project``, which holds the lock ONCE for a
    whole project instead of once per capability, so the common read path takes strictly FEWER
    locks than the per-capability loop it replaces.

    Raises ``lifecycle_lock.LifecycleBusy`` when another process holds the lock, and
    ``lifecycle_lock.LifecycleIndeterminate`` when locking is unavailable. Both are FAIL-CLOSED:
    nothing was written. A caller on a status path should catch them and report WITHOUT
    reconciling -- ``reconcile_project`` does exactly that -- because a status read that refuses to
    report is worse than one that says it could not self-heal this time.
    """
    with lifecycle_lock.exclusive(project_root):
        return _reconcile_state_unlocked(project_root, canonical_id)


#: The typed result of a whole-project reconciliation. ``status`` is the whole answer to whether
#: reconciliation actually happened: a caller that reads ``results`` without checking it would
#: treat "nobody could reconcile" as "nothing needed reconciling", which is the inversion this
#: type exists to make hard to write by accident.
PROJECT_RECONCILE_OK = "ok"
PROJECT_RECONCILE_BUSY = "busy"
PROJECT_RECONCILE_INDETERMINATE = "indeterminate"


@dataclass(frozen=True)
class ProjectReconcileResult:
    """What one whole-project reconciliation pass did, and whether it ran at all."""
    status: str
    results: Tuple[ReconcileResult, ...]
    #: capability_id -> the plain-language reason its own reconcile did not complete. Present
    #: even on an ``ok`` pass: one capability failing to resolve must not silence the rest.
    skipped: Dict[str, str]
    #: Why the whole pass did not run, when ``status`` is not ``ok``. Empty otherwise.
    reason: str

    @property
    def ran(self) -> bool:
        return self.status == PROJECT_RECONCILE_OK


def reconcile_project(
    project_root: str, capability_ids, *,
    timeout_s: float = 2.0,
) -> ProjectReconcileResult:
    """Reconcile EVERY named capability under ONE held lock and one pass.

    Replaces the per-capability loop the read path used to run, and the difference is not
    cosmetic. That loop called the reconciler once per capability, so each iteration performed its
    own reap, its own index build, its own descriptor-set read and its own whole-file queue
    read-modify-write: N independent read-modify-writes of the same two PROJECT-WIDE files, none
    of them serialized against any other, including against the other iterations of its own loop.
    One held region makes the whole pass atomic with respect to any other lock-aware process.

    ``capability_ids`` IS SUPPLIED BY THE CALLER AND IS NOT DERIVED HERE, on purpose. The
    enumeration of "which capabilities exist" already has exactly one owner; deriving it a second
    time in this module would be a second answer to a question already answered, and would import
    a module that imports this one. The population is therefore explicit at the call site.

    THE SHORT DEFAULT TIMEOUT IS THE POINT. This runs on status reads, where the honest behaviour
    when another process is mid-change is to stop trying and report what is on disk -- so the wait
    is brief and the refusal is TYPED, never an exception the caller has to guess at and never a
    hang. Reconciliation here has always been best-effort; this makes "it did not run" a fact the
    caller can read rather than one it has to infer from an absence.

    Never raises. A per-capability failure is recorded in ``skipped`` and the pass continues --
    one capability whose module no longer resolves must not stop every other capability from
    converging.
    """
    ids = [c for c in capability_ids]
    try:
        with lifecycle_lock.exclusive(project_root, timeout_s=timeout_s):
            results: List[ReconcileResult] = []
            skipped: Dict[str, str] = {}
            for cap_id in ids:
                try:
                    # The nested acquisition inside this call is re-entrant and takes no second
                    # lock -- see lifecycle_lock's own re-entrancy note. Calling the PUBLIC
                    # reconciler rather than the unlocked body is deliberate: it keeps exactly one
                    # reconciliation entry point, so this coordinator cannot drift from what a
                    # single-capability caller gets.
                    results.append(reconcile_state(project_root, cap_id))
                except Exception as exc:  # noqa: BLE001 - one capability must not stop the pass
                    skipped[cap_id] = f"{type(exc).__name__}: {exc}"
            return ProjectReconcileResult(
                status=PROJECT_RECONCILE_OK, results=tuple(results), skipped=skipped, reason="")
    except lifecycle_lock.LifecycleBusy as exc:
        return ProjectReconcileResult(
            status=PROJECT_RECONCILE_BUSY, results=(), skipped={}, reason=str(exc))
    except lifecycle_lock.LifecycleIndeterminate as exc:
        return ProjectReconcileResult(
            status=PROJECT_RECONCILE_INDETERMINATE, results=(), skipped={}, reason=str(exc))


def _reconcile_state_unlocked(project_root: str, canonical_id: str) -> ReconcileResult:
    """THE reconciliation itself. Callers use ``reconcile_state``, which holds the lock.

    NOT PUBLIC, and the name says why: every source record this reads is read INSIDE the caller's
    held region, so the decision it computes cannot have been invalidated between the read and the
    act. Calling this directly reintroduces exactly the defect the lock exists to close -- a
    destructive branch acting on a snapshot another process has already replaced.

    Read the SSOT (``descriptor.accepted`` for ``canonical_id``, resolved via
    ``capability_identity``) and make the materialized views (the pause marker, the
    pending-migration queue) MATCH it:

      * **not accepted** AND a migration is pending for this capability -> ensure the pause
        marker exists, keyed by ``canonical_id`` with the correct ``paused_op_kinds`` (and the
        new ``canonical_id`` field). The migration entry is left as-is (it is already queued --
        this branch never fabricates a queue entry from nothing; see module docstring).
      * **accepted** -> ensure the pause marker is cleared AND any matching pending-migration
        entry is closed (via ``operator_acceptance.close_pending_migration_if_matched``),
        regardless of whether a migration happened to still be queued.
      * **not accepted** AND no migration is queued -> no marker is written (a capability that
        has simply never been accepted yet is not "paused"). If a pause marker IS still on
        disk here, its repair ticket has already been settled and the marker is the only thing
        left holding the capability off -- so it is RELEASED, but only on positive proof
        re-derived from the causes the marker itself records, and only for the causes a
        build-time repair can discharge. See ``_pause_release_is_proven``: it refuses anything
        it cannot prove, including a marker that records no cause at all, and it accepts
        nothing (the capability lands unpaused and UNACCEPTED).

    Never flips ``accepted`` itself -- see module docstring. Fully idempotent: a second call
    with unchanged inputs yields ``changed=False`` and touches nothing on disk.

    Raises ``external_write.capability_identity.IdentityResolutionError`` if ``canonical_id``
    does not resolve to a real capability module on disk (already plain-language, no traceback --
    see that exception's own ``.operator_message``). Raises ``ReconcileStateError`` (plain
    language, no traceback) if the descriptor set or the pending-migration queue exists but
    could not be read/parsed -- reconciling over an unverifiable picture is refused rather than
    guessed (see module docstring's "Fail-closed on broken state").
    """
    root = Path(project_root).resolve()

    # (Cut 1.5 / v0.19.0, Task B) Fail-safe self-heal on read: reap any bespoke-writer migration
    # entry whose writer is demonstrably resolved (file gone, or content changed since pause-time
    # AND now scan-clean) BEFORE the reconcile reads state below -- so a genuinely fixed project
    # stops being held non-green project-wide by the Task-A keystone. Best-effort by design: a
    # transient reap failure (or an unreadable queue) is swallowed here so it can never turn a
    # reconcile INTO a failure it would not otherwise have had -- the state_read_error check
    # immediately below still fail-closes a genuinely broken descriptor set / migration queue into
    # a blocking ReconcileStateError, exactly as before. Reaping nothing leaves the queue untouched
    # (idempotent), so calling this on every reconcile_state is safe.
    try:
        _ext_write_state.reap_resolved_writer_migrations(str(root))
    except Exception:
        pass

    index = build_capability_index(str(root))
    if index.state_read_error:
        raise ReconcileStateError(
            "Could not safely check this capability's paused/migration state because the "
            "capability descriptor list (security/capability_descriptors.json) or the "
            "pending-migrations queue (agents/handoffs/pending_migrations.json) exists but "
            "could not be read or is corrupted. This is NOT confirmation that nothing is "
            "wrong -- repair or restore that file, then try again."
        )

    identity: CapabilityIdentity = index.resolve(canonical_id, "module_stem")
    aliases = identity.aliases

    descriptor_set = _load_descriptor_set(root)
    entry = _find_descriptor_entry(descriptor_set, aliases)
    accepted = bool(entry.get("accepted")) if entry else False

    migration_queue = _load_migration_queue(root)
    migration_open_before = _migration_open(migration_queue, aliases)

    if accepted:
        marker_changed = _clear_paused_marker(root, identity.canonical_id)
        _resolve_hold_in_ledger(root, identity.canonical_id)
        migration_queue_path = str(root / MIGRATION_QUEUE_REL)
        close_result = close_pending_migration_if_matched(
            identity.canonical_id, migration_queue_path, project_root=str(root),
        )
        changed = marker_changed or close_result.closed
        # Re-check after the close attempt rather than assuming success -- an ambiguous
        # identity-resolution note leaves the entry in place, and that must be reported
        # honestly, never fabricated as closed.
        migration_open_after = _migration_open(_load_migration_queue(root), aliases)
        return ReconcileResult(
            canonical_id=identity.canonical_id, accepted=True,
            marker_present=False, migration_open=migration_open_after, changed=changed,
        )

    if migration_open_before:
        paused_op_kinds = _resolve_op_kinds(root, identity.canonical_id)
        # ★ WORK BEING OPEN AND A PAUSE BEING REQUIRED ARE NOW TWO FACTS, NOT ONE.
        # This branch used to re-assert the marker unconditionally, which made
        # `migration_open` imply `pause_required` -- and because this runs on every status
        # read (the reconcile-on-read self-heal), it also meant a marker cleared anywhere
        # else was put straight back on the next read. A release that a subsequent read
        # undoes is not a release, so the re-assertion consults the same composed decision
        # the release does.
        #
        # THE RESTORE REQUIREMENT IS SATISFIED BY THIS SHAPE RATHER THAN BY A WATCHER: the
        # decision is recomputed on every pass, so a contract change, a descriptor edit or a
        # fresh revocation voids it and the marker is re-asserted on the very next read.
        # Nothing has to notice; the fall-through IS the restore.
        # ★ THE REAPPROVAL-DRIVEN MARKER RELEASE IS REMOVED (2026-08-21), and the reason is
        # recorded here because the branch that stood here read as the exit and was not one.
        #
        # It cleared the pause marker on the strength of the operator having REQUESTED
        # re-approval. Recording a request is not a release: the supervised trial the request
        # asks for had not run, so the capability was un-paused BEFORE the thing that earns
        # the pause's removal. It also consulted only the reapproval store and never the
        # keep-disabled store, so both decisions could bind at once and each surface answered
        # from its own half -- the machine reported a capability switched off and the project
        # running normally, in one breath, with both deny markers gone.
        #
        # Two independent reviewers said remove it rather than gate it: putting a coherent
        # reader in front of a mechanism that should not exist would authorize the mechanism.
        # The marker now stands until a trial succeeds and acceptance clears it, which is what
        # the marker is for.
        #
        # Pinned by the reconcile x decision cross-product -- the test set whose absence let
        # this ship, since each decision module tested only its own record in isolation.
        marker_changed = _ensure_paused_marker(root, identity.canonical_id,
                                               paused_op_kinds)
        # A project that predates the ledger gets one derived from its markers FIRST, so the
        # authority describes the hold that is actually in force rather than only holds seen
        # after this shipped. It aborts rather than understating (see its own docstring), and it
        # is safe to attempt on every pass because it refuses outright once a ledger exists.
        try:
            bootstrap_hold_ledger(root, migration_queue)
        except Exception:
            pass
        _record_hold_in_ledger(root, identity.canonical_id, migration_queue,
                               paused_op_kinds)
        return ReconcileResult(
            canonical_id=identity.canonical_id, accepted=False,
            marker_present=True, migration_open=True, changed=marker_changed,
        )

    # Not accepted, nothing queued. Two very different states share this branch, and until
    # now they shared its outcome too: a capability that has simply never been accepted (no
    # marker, nothing to reconcile -- unchanged), and a capability whose repair ticket has
    # already been settled while its pause MARKER is still on disk. The second one is a
    # capability the operator has already repaired and cannot get back: the marker denies
    # every write path for its op_kind, including the trial that re-approval requires.
    #
    # So the marker is released HERE, and only on positive proof re-derived from the causes
    # the marker itself records -- see _pause_release_is_proven, which refuses on anything it
    # cannot prove, including (deliberately) a marker that records no cause at all. Nothing is
    # accepted by this: the capability lands unpaused and UNACCEPTED.
    #
    # This is the one branch it can safely happen in. A marker whose entry is still open goes
    # to the branch above, which ensures the marker instead -- so a consent-class pause, whose
    # entry stays open until the operator acts, is never reached from here at all, and the
    # release cannot oscillate against a re-creating branch.
    released = False
    if _pause_release_is_proven(root, identity.canonical_id):
        released = _clear_paused_marker(root, identity.canonical_id)
        _resolve_hold_in_ledger(root, identity.canonical_id)

    marker_present = _pause_marker_path(root, identity.canonical_id).exists() or (
        _pause_state_path(root, identity.canonical_id).exists()
    )
    return ReconcileResult(
        canonical_id=identity.canonical_id, accepted=False,
        marker_present=marker_present, migration_open=False, changed=released,
    )


# ---------------------------------------------------------------------------
# Task B2b: conformant-rebuild acceptance-hash staleness detection + revocation.
# See the module docstring's "Conformant-rebuild acceptance-hash staleness" section for the
# full rationale. ``reconcile_state`` above is left completely UNCHANGED (still never flips
# ``accepted``) -- the flip lives in ``revoke_stale_acceptance`` below, a separate, explicitly
# fail-safe function.
# ---------------------------------------------------------------------------

# The plain-language note surfaced to the operator on a revocation -- no jargon, no internal
# identifiers, no traceback text. Deliberately the SAME wording whether the capability's code was
# CONFIRMED changed or its acceptance simply could not be VERIFIED current (fail-safe direction,
# see module docstring) -- the operator does not need to distinguish the two; both mean "off until
# you re-trial and re-approve it."
STALE_ACCEPTANCE_NOTE = (
    "This capability's code changed since you approved it, so its approval has been switched "
    "back off. It will not run live again until you try it again and approve it again."
)


def _read_latest_acceptance_record(
    root: Path, aliases: FrozenSet[str], phase_id: Optional[str],
    audit_log_path: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """The most recent acceptance-audit record (``acceptance_ceremony``'s append-only JSONL log,
    ``ACCEPTANCE_LOG_REL`` by default) for a capability known by any of ``aliases`` -- "the CURRENT
    accepted record for a capability's accepted phase" (this task's brief).

    (xvendor R-2 fix) When ``phase_id`` is given, ONLY a record whose own ``phase_id`` matches it
    counts -- there is deliberately NO cross-phase fallback to "the latest record for the
    capability regardless of phase." A capability accepted in phase-2 with no phase-2 acceptance
    record on file (e.g. only a stale phase-1 record survives) must report "no current record"
    (``None``), not silently borrow a DIFFERENT phase's record whose hashes might happen to
    match -- ``acceptance_hash_is_stale`` already treats a ``None`` record as stale (fail-safe),
    so this correctly forces a re-trial instead of reading a phase-mismatched record as if it
    were current. Only when NO ``phase_id`` is given at all (the descriptor carries none) does
    the latest record for the capability, regardless of phase, apply.

    (Cut 1.9 / B2') A REPUDIATED acceptance returns ``(None, False)`` -- the same shape as "no
    record", and for the same reason it produces the same downstream outcome. The record is still
    on disk and still well-formed, but the operator took that approval back, so the hashes it
    carries must never be handed to ``acceptance_hash_is_stale`` as evidence that the current
    approval is fresh. Handing them over is exactly how a repudiation would end up recording the
    operator's decision and changing nothing.

    Returns ``(record_or_None, read_error)``. ``read_error`` is True ONLY when the log file EXISTS
    but could not be opened at all (a present-but-unreadable file) -- distinct from a normal,
    non-error ABSENT file (``FileNotFoundError`` -> ``(None, False)``, mirroring every other
    fail-safe loader in this module). A malformed INDIVIDUAL line is skipped, not treated as a
    whole-file read error -- an append-only log surviving a partial write on one line must not lose
    every other, otherwise-good, line's evidence.

    This function does NOT scan the log itself: ``acceptance_ceremony.reduce_acceptance_log`` is
    the ONE reader of that file's event order, and this is a thin adapter onto the
    ``(record, read_error)`` shape this module's own callers already take. A second scan here
    would be a second answer to the same question.

    Never raises."""
    path = Path(audit_log_path) if audit_log_path else (root / ACCEPTANCE_LOG_REL)
    reduced = reduce_acceptance_log(str(path), aliases, phase_id)
    if reduced.status == ACCEPTANCE_STATUS_ACTIVE:
        return reduced.record, False
    # UNREADABLE is the only read_error; ABSENT and REPUDIATED are both "no current record",
    # which every caller already treats fail-safe (stale -> revoke).
    return None, reduced.status == ACCEPTANCE_STATUS_UNREADABLE


def acceptance_hash_is_stale(
    project_root: str, canonical_id: str, *,
    lib_dir: Optional[Path] = None, audit_log_path: Optional[str] = None,
) -> bool:
    """True iff ``canonical_id`` is currently ``accepted`` AND EITHER of two independent
    signals shows its code changed since acceptance:

      1. its freshly recomputed ``implementation_hash`` (``proof_hash.compute_implementation_
         hash``, reused verbatim -- never reinvented) no longer matches the
         ``implementation_hash`` recorded in its own acceptance audit record; OR
      2. (Task B2b-fix, Critical 1) its capability-module SOURCE FILE
         (``agents/capabilities/<canonical_id>_capability.py`` -- the capability's OWN
         ``propose_operations`` / ``plan`` logic) no longer hashes to the ``capability_module_
         hash`` recorded in that same record.

    Signal 2 exists because signal 1 STRUCTURALLY CANNOT see a capability-zone-only rebuild:
    ``implementation_hash`` covers only the contract's declared ``dependency_set`` plus the
    op_kind's registered ADAPTER module (``effects_manifest.resolve_dependency_files``) -- never
    the capability's own module file. A rewrite of the capability's own guard/logic (e.g. a
    ``propose_operations`` age-guard edited from ">30 days" to ">7 days", with the adapter and
    call shape left completely intact) moves NEITHER the contract's dependency files NOR any
    registered adapter, so signal 1 alone would report "not stale" even though the capability's
    actual behavior changed. Signal 2 closes that gap by hashing the one file signal 1 never
    reaches.

    False for a capability that is not accepted at all (nothing to be stale about) or whose
    hashes ALL still match (a clean, undisturbed acceptance).

    Fail-safe (never silently keeps ``accepted:true`` unverified as not-stale): reports True
    (stale) when the accepted hash cannot be read at all -- no matching acceptance record, an
    unreadable/malformed audit log, or a record missing/mistyping its own ``implementation_hash``
    / ``op_kind`` -- OR when the current hash cannot be recomputed
    (``proof_hash.ProofHashError``, e.g. an unregistered op_kind or a missing dependency file) --
    OR when the record carries NO ``capability_module_hash`` at all (a pre-existing/legacy record
    predating this fix -- deliberately protective: this forces exactly one re-trial for an
    already-accepted capability, an acceptable one-time cost) -- OR when the capability's current
    module file cannot be read (deleted, moved, unreadable).

    Resolves ``canonical_id`` through A1's canonical-id resolver
    (``capability_identity.build_capability_index``); raises
    ``external_write.capability_identity.IdentityResolutionError`` if it does not resolve, and
    ``ReconcileStateError`` (mirroring ``reconcile_state``'s own fail-closed convention) if the
    descriptor set or migration queue exists but could not be read/parsed -- the SAME fail-closed
    discipline ``reconcile_state`` already applies, reused rather than duplicated with different
    wording.

    CEILING: a single point-in-time check, meant to be called at reconcile/completion-check/
    run-start time (see module docstring) -- never a per-write guarantee.
    """
    root = Path(project_root).resolve()
    index = build_capability_index(str(root))
    if index.state_read_error:
        raise ReconcileStateError(
            "Could not safely check whether this capability's approval is still current "
            "because the capability descriptor list (security/capability_descriptors.json) or "
            "the pending-migrations queue (agents/handoffs/pending_migrations.json) exists but "
            "could not be read or is corrupted. This is NOT confirmation that nothing is wrong "
            "-- repair or restore that file, then try again."
        )

    identity: CapabilityIdentity = index.resolve(canonical_id, "module_stem")
    descriptor_set = _load_descriptor_set(root)
    entry = _find_descriptor_entry(descriptor_set, identity.aliases)
    if not entry or entry.get("accepted") is not True:
        return False

    phase_id = entry.get(PHASE_ID_KEY)
    if not isinstance(phase_id, str):
        phase_id = None

    record, read_error = _read_latest_acceptance_record(
        root, identity.aliases, phase_id, audit_log_path)
    if read_error or record is None:
        return True

    accepted_hash = record.get("implementation_hash")
    op_kind = record.get("op_kind")
    if not (isinstance(accepted_hash, str) and accepted_hash
            and isinstance(op_kind, str) and op_kind):
        return True

    try:
        current_hash = compute_implementation_hash(op_kind, lib_dir=lib_dir)
    except ProofHashError:
        return True

    if current_hash != accepted_hash:
        return True

    # (Task B2b-fix, Critical 1) Signal 2: the capability-module source file itself. Fail-safe
    # on a legacy record with no recorded hash at all -- see docstring above.
    recorded_module_hash = record.get("capability_module_hash")
    if not (isinstance(recorded_module_hash, str) and recorded_module_hash):
        return True

    module_path = root / CAPABILITIES_DIR_REL / f"{identity.canonical_id}{CAPABILITY_FILE_SUFFIX}"
    try:
        current_module_hash = hashlib.sha256(module_path.read_bytes()).hexdigest()
    except OSError:
        return True

    return current_module_hash != recorded_module_hash


def _revoke_accepted_entries(
    root: Path, descriptor_set: List[Dict[str, Any]], aliases: FrozenSet[str],
) -> bool:
    """Force ``accepted`` back to ``False`` for every descriptor entry whose ``id`` is one of
    ``aliases`` and currently ``True``. Mutates ``descriptor_set`` in place and, if anything
    changed, atomically writes it back -- SAME formatting convention (``indent=2,
    ensure_ascii=False``, no key sorting) as ``upgrade_reconcile._reset_accepted_for_scanner_red_
    capability``'s own descriptor-set writer, so the two revocation paths (scanner-red,
    hash-stale) leave byte-identical shapes behind. Returns whether anything changed."""
    changed = False
    for entry in descriptor_set:
        if (isinstance(entry, dict) and entry.get("id") in aliases
                and entry.get("accepted") is True):
            entry["accepted"] = False
            changed = True
    if changed:
        _atomic_write(
            root / DESCRIPTOR_SET_REL,
            json.dumps(descriptor_set, indent=2, ensure_ascii=False) + "\n",
        )
    return changed


# ---------------------------------------------------------------------------
# What a re-trial queue entry DECLARES itself to be.
#
# The rebuild flow dispatches on an entry's ``kind``. Before these existed, a re-trial entry
# carried none, so it landed in that flow's "no kind field" branch -- a decision made from a
# field's ABSENCE, which is inferring identity from incidental structure in the one place whose
# output is a code rewrite of the operator's own file. A capability whose entry recorded nothing
# but the operator's own withdrawal would have been routed to rewrite its writer.
#
# The writer declares what it wrote; the reader joins on the declared value. Two kinds, because
# the two causes are genuinely different facts and a reader that cannot tell them apart is back
# to guessing: one means the code moved under a live approval; the other means the operator
# withdrew the approval, which establishes nothing either way about the code. Neither is in any
# set ``upgrade_reconcile`` reaps by kind, so its own families leave these alone -- and, unlike
# an un-kinded entry, they are no longer swept by that module's gate-violation recorder, whose
# replace clause matches ``kind in (its own kind, None)`` on the same ``mechanism_id``. That is
# the mirror-image direction only, and naming it alone would read as though the whole class were
# handled: the direction that mattered more -- THIS writer's replace clause destroying somebody
# else's live SAFETY entry for the same capability -- is closed separately, in
# `_queue_retrial_migration`, by scoping its replace to these two kinds.
#
# The entry's WORDS are derived from its declared kind, not handed in beside it. They used to be
# a third and fourth parameter, which made the sentence and the cause two things that must agree
# -- and they stopped agreeing: the withdrawal cause's words ended in a hardcoded clause
# asserting the capability's code had not changed, which this path never checks and cannot know.
# A withdrawal can land on an acceptance that was ALREADY stale, so the clause was false exactly
# when it mattered, and the entry that recorded the staleness correctly is the one that write
# replaced. Derived from the kind, the words cannot outrun the cause.
# ---------------------------------------------------------------------------

#: The capability's implementation changed after it was approved for live use.
RETRIAL_KIND_STALE = "acceptance_stale"
#: The operator took their approval back. This declares nothing about the capability's code, in
#: either direction -- a withdrawal can land on an acceptance that was already stale.
RETRIAL_KIND_REPUDIATED = "acceptance_repudiated"

#: The re-trial entry's own words for the STALENESS cause (the code moved under an approval).
STALENESS_RETRIAL_REASON = (
    "this capability's implementation changed since it was approved for live use; "
    "acceptance was automatically switched off pending a fresh trial"
)
#: The ONE next-step sentence both re-trial causes carry, and it is deliberately the SAME
#: sentence for both: the two causes are different FACTS (each has its own ``reason``) but the
#: same ACTION is available from either, so a per-cause action sentence would be two spellings
#: of one thing with nothing keeping them honest.
#:
#: ★ WHAT IT NO LONGER SAYS, AND WHY THAT IS THE CORRECTION. Both sentences used to name the
#: re-trial route -- "re-run the copy-run trial and approve it again" / "run its trial again
#: (trial_executor.py) and then approve it again". Those files exist, and a test asserted they
#: exist, so the claim read as verified. It was not: ``write_gate``'s paused-op_kind deny
#: branch sits BEFORE target resolution and before any trial branch, so it refuses a TRIAL
#: write exactly as it refuses a live one -- and a re-trial entry never exists without a pause
#: marker, because ``reconcile_state``'s open-entry branch ensures one. So the route back was
#: named, real, enrolled, on disk, and refused. Naming a command that exists is not the same
#: property as naming a repair that works, and only the second one is worth anything to an
#: operator. The route back is a real gap in this version (the pause has to lift while
#: ``accepted`` is still false, which is not safe yet), so this sentence says so and routes
#: that half to a person rather than printing an instruction that cannot succeed.
#:
#: ★ AND WHAT IT NOW DELIVERS. The withdrawal sentence already ended "If you do not want it
#: back, leave it as it is -- it stays off", offering an outcome the mechanism did not have:
#: leaving it as it is kept the queue entry open, the project non-green and the decision
#: pending forever. The staleness sentence offered no such option at all. Both now name the
#: command that reaches the real terminal decision, and the capability stays off.
#:
#: The health command is IMPORTED from the manifest, never typed here: a named repair spelled
#: twice is how a refusal comes to name a command that no longer exists.
#: ★ THE SECOND CLAUSE IS NOT UNIVERSAL, AND SAYING IT WAS WAS ITSELF A FALSE CLAIM. The first
#: version of this sentence ended "which nothing in this version can do for you". That is true
#: for the ordinary case and false for at least one real shape: ``_resolve_op_kinds`` reads a
#: capability's ``OP_KIND`` STATICALLY, and a module carrying no such module-level literal
#: yields ``[]``, so the marker records an empty ``paused_op_kinds`` and the gate's paused
#: branch -- a membership test against that set -- refuses nothing. Measured: the union
#: ``write_gate._load_paused_op_kinds`` computes over such a marker is empty. So "nothing can
#: lift it" was a universal asserted from a single measured case, which is the same mistake as
#: the trial-route claim this sentence exists to correct. It now says what is true of the
#: sentence's own knowledge and routes the rest to a person.
RETRIAL_NEXT_STEP = (
    f"Run {HEALTH_OVERALL_COMMAND} from your project's top folder. It prints the exact "
    "command that records your decision to leave this capability switched off -- run that "
    "and this is settled, and the capability stays off. Having it work again is a separate "
    "thing: it has to be switched back on first, and that is not something this step can do "
    "for you. Ask your assistant to look at it with you if that is what you want."
)

#: Kept as its own name because released bundles, tests and operator-facing surfaces refer to
#: the staleness cause's next step by this name. It is the same object as ``RETRIAL_NEXT_STEP``
#: -- one sentence, two names, never two spellings.
STALENESS_RETRIAL_NEXT_STEP = RETRIAL_NEXT_STEP

#: The re-trial entry's own words for the REPUDIATION cause. It names the operator's withdrawal
#: and stops there, because that is the whole of what this cause establishes. It deliberately
#: does NOT add that the capability's code is unchanged: that would be a second claim, from a
#: path that reads no hash, and false on any withdrawal that lands on an already-stale
#: acceptance. The staleness cause has its own kind and its own words, directly above; note that
#: a withdrawal REPLACES a staleness entry for the same capability (one exit, not two competing
#: ones), so the staleness sentence does not survive alongside this one -- which is the second
#: reason this one must not contradict it. The re-trial both entries ask for is what settles the
#: code's actual state.
REPUDIATION_RETRIAL_REASON = (
    "you took your approval for this capability back, so it was switched off pending a fresh "
    "trial"
)
#: The withdrawal cause's next step -- the SAME sentence the staleness cause carries; see
#: ``RETRIAL_NEXT_STEP`` above for what changed and why.
REPUDIATION_RETRIAL_NEXT_STEP = RETRIAL_NEXT_STEP

#: The ONE mapping from a declared re-trial kind to the words that kind reads as. It is also the
#: only membership test for "is this a kind this module may queue" -- ``_revoke_and_queue_retrial``
#: gates on this dict rather than on a second tuple of the same names, so the declared set and
#: the worded set cannot drift apart.
RETRIAL_TEXT: Dict[str, Tuple[str, str]] = {
    RETRIAL_KIND_STALE: (STALENESS_RETRIAL_REASON, STALENESS_RETRIAL_NEXT_STEP),
    RETRIAL_KIND_REPUDIATED: (REPUDIATION_RETRIAL_REASON, REPUDIATION_RETRIAL_NEXT_STEP),
}


def is_retrial_family_entry(entry: Any, canonical_id: str) -> bool:
    """Is this queue entry one THIS module's re-trial writer wrote for THIS capability?

    Two shapes count, and the second is not optional. Nine released bundles (v0.14.0 through
    v0.22.0) ship this function's predecessor, which wrote a re-trial entry with NO ``kind``
    at all -- so an operator project upgrading with a live staleness re-trial queued holds a
    kindless entry of this family. Matching only the declared kinds would leave it in place
    beside the new one, and a kindless entry is exactly what the rebuild flow reads as a
    direct-write violation needing a code rewrite. Replacing only the modern shape would
    therefore hand back the mis-dispatch the kind was added to prevent.

    Telling a legacy entry of OUR family apart from a legacy entry of somebody else's: the
    pre-kind entries that are not ours are gate-violation records, and they carry a
    ``writer_relpath``. That is not a guess about shape -- it is the same declared field this
    package's canonical bespoke-writer predicate joins on, and whose own contract states that
    a canonical-capability migration entry (which is what this module writes) has
    ``writer_relpath is None`` and is deliberately NOT a bespoke writer. This module has
    never written that key in any released version, so a kindless entry without one is ours
    and a kindless entry with one is not.

    NEVER THE ``reason`` TEXT, in either direction, and that is measured rather than
    cautious: the operator estate's live withdrawal entry carries a reason tail this
    module's own constant has since dropped, so text-matching would miss a real entry of
    this family -- and an entry of somebody else's family is free to quote our wording.
    The join is on declared values only.

    Deliberately conservative in the direction that matters: anything carrying a kind we do
    not own, or any writer_relpath at all, is not ours. Destroying (or settling) somebody
    else's live safety record is the failure worth avoiding here.

    THE ONE IMPLEMENTATION of this classification. ``_queue_retrial_migration``'s replace
    clause calls it, and so does the operator's keep-disabled exit
    (``capability_keep_disabled``), which must settle exactly the entries this writer owns
    and no others. It lived inside the queue writer's own closure until that second consumer
    existed; a second copy of it would be the defect, not the reuse.
    """
    if not isinstance(entry, dict) or entry.get("mechanism_id") != canonical_id:
        return False
    kind_value = entry.get("kind")
    # `in tuple(...)`, NOT `in RETRIAL_TEXT`, and the difference is load-bearing. This value
    # came off disk, so it can be any JSON type; a membership test against a MAPPING hashes
    # its left operand and raises `TypeError` on a list or an object, where a test against a
    # TUPLE only compares and returns False. Every caller is written for malformed input, and
    # the queue writer's caller runs AFTER the descriptor flip, so raising there would revoke
    # authorization, queue no exit and record no withdrawal. Same single source either way:
    # the tuple is built from `RETRIAL_TEXT`, never re-listed.
    if kind_value in tuple(RETRIAL_TEXT):
        return True
    if kind_value is not None:
        return False
    return entry.get("writer_relpath") in (None, "")


def _queue_retrial_migration(root: Path, canonical_id: str, *, kind: str) -> None:
    """Land (or refresh) a durable, disk-first re-trial request in the pending-migration queue --
    the SAME queue ``wizard/skills/add-capability.md`` checks at its Step A, and the SAME
    idempotent replace-by-``mechanism_id`` convention ``upgrade_reconcile._append_migration_
    request`` uses (re-running a check for the same capability replaces its existing entry rather
    than duplicating it).

    ``kind`` is the caller's -- each cause owns its own -- and the entry's ``reason`` /
    ``suggested_next_step`` are DERIVED from it here, through ``RETRIAL_TEXT``, never handed in
    beside it. The two revocation causes are not the same fact (staleness means the code moved
    under an approval; repudiation means the operator withdrew the approval, which says nothing
    about the code), so one sentence covering both would be false for one of them -- but a
    caller free to supply its own sentence can put any words next to any cause, and that is how
    the withdrawal cause came to assert, in durable state, that a capability's code had not
    changed on an estate where it demonstrably had. The words are a property of the declared
    cause, so they are read from the cause.

    More than cosmetically, the rebuild flow DISPATCHES on ``kind``, so an entry that declared
    none was read there as a direct-write violation needing a code rewrite. The QUEUE WRITE
    itself stays a single implementation: exactly one function puts a re-trial on the queue, and
    both causes go through it.

    Assumes ``kind`` is one this module declares. Its one production caller,
    ``_revoke_and_queue_retrial``, refuses an undeclared kind BEFORE anything irreversible
    happens; a ``KeyError`` raised here would mean that refusal was bypassed, and it must stay a
    hard error rather than a default sentence, because a defaulted one is how an entry acquires
    words nobody chose. The refusal deliberately does NOT live here: this function runs AFTER the
    descriptor flip, so refusing at this point strands the capability."""
    path = root / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    # Replace only THIS writer's OWN family. Dropping every entry sharing the mechanism_id also
    # drops a live safety record somebody else wrote for the same capability -- an open
    # gate-violation or missing-predicate entry -- and that direction destroys evidence rather
    # than a duplicate. Scoped by kind, it stays idempotent for the entries this function owns
    # (a capability that went stale and was then repudiated gets one exit, not two competing
    # ones) and inert for everyone else's, which is the same single-authority discipline
    # `upgrade_reconcile`'s own reapers already apply to their kinds. The set of kinds that are
    # "ours" is read from `RETRIAL_TEXT` rather than re-listed here: this module's declared kinds,
    # the kinds it has words for, and the kinds its replace clause owns are one set, spelled once.
    # Deliberately conservative in the direction that matters: anything this predicate does
    # not own survives untouched. Destroying somebody else's live safety record is the failure
    # worth avoiding here; leaving one duplicate behind is not.
    reason, suggested_next_step = RETRIAL_TEXT[kind]
    existing = [e for e in existing if not is_retrial_family_entry(e, canonical_id)]
    existing.append({
        "mechanism_id": canonical_id,
        "requested_at": _utcnow_iso(),
        "kind": kind,
        "reason": reason,
        "suggested_next_step": suggested_next_step,
        "status": "pending",
    })
    _atomic_write(
        path, json.dumps(existing, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def _revoke_and_queue_retrial(
    root: Path, aliases: FrozenSet[str], canonical_id: str, *, kind: str,
) -> bool:
    """THE sanctioned acceptance-revocation transition: force ``accepted`` back to ``False`` for
    this capability's descriptor entries and put a named re-trial on the pending-migration queue,
    in that order.

    Every cause that revokes an acceptance goes through this one function -- staleness
    (``revoke_stale_acceptance``) and operator repudiation (``repudiate_acceptance``) -- so there
    is exactly ONE implementation of the transition on the flag that authorizes live writes. A
    second copy of "flip it and queue a re-trial" is the shape this package's worst defects have
    taken.

    Two things it deliberately does NOT do. It does not decide WHETHER to revoke -- each caller
    owns its own cause and has already decided by the time it gets here. And it does not call
    ``reconcile_state``: both callers do that themselves, unconditionally, because they must
    reconcile the materialized views (pause marker / migration queue) even on the call where no
    revocation happened.

    Returns whether any descriptor entry was actually flipped from True to False by this call.
    False means nothing was accepted to begin with -- NOT that the revocation failed; the
    descriptor writer raises on a write failure rather than reporting one quietly."""
    # BEFORE the irreversible half, deliberately. This guard used to live in the queue writer,
    # which runs AFTER the descriptor has already been written -- so a caller with an undeclared
    # kind would have had authorization revoked, no exit queued, and nothing naming a way back:
    # exactly the stranded state this package exists to prevent, manufactured by a guard added to
    # prevent one. A refusal here changes nothing at all. Gated on `RETRIAL_TEXT` rather than on
    # a re-listed tuple of the same names, so "a kind this module declares" and "a kind this
    # module has words for" are one question -- a kind that passed a second list and had no
    # entry in the mapping would strand the caller in the queue writer instead, past the flip.
    # Tested against a tuple rather than the mapping for the same reason as the queue writer's
    # own predicate: an unhashable `kind` must reach the ValueError below, whose message names
    # what was wrong and says nothing changed, rather than raise a bare TypeError that says
    # neither.
    if kind not in tuple(RETRIAL_TEXT):
        raise ValueError(
            f"a re-trial entry must declare one of this module's own kinds; got {kind!r}. "
            "Nothing was changed.")
    descriptor_set = _load_descriptor_set(root)
    changed = _revoke_accepted_entries(root, descriptor_set, aliases)
    _queue_retrial_migration(root, canonical_id, kind=kind)
    return changed


@dataclass(frozen=True)
class RevocationResult:
    """Outcome of one ``revoke_stale_acceptance`` call.

    canonical_id: the resolved canonical capability id this call checked.
    stale:        the ``acceptance_hash_is_stale`` verdict (True iff a revocation was warranted).
    revoked:      True iff this call actually forced ``accepted`` back to False this call (always
                  equal to ``stale`` today -- kept as its own field so a future caller never has to
                  assume the two can never diverge).
    note:         the plain-language operator note (``STALE_ACCEPTANCE_NOTE``) when ``revoked`` is
                  True, else None.
    reconcile:    the ``ReconcileResult`` from the ``reconcile_state`` call this function always
                  makes afterward (reused, not duplicated) -- so the pause marker and
                  pending-migration queue are coherent with the (possibly just-revoked) SSOT
                  regardless of whether a revocation happened this call.
    """
    canonical_id: str
    stale: bool
    revoked: bool
    note: Optional[str]
    reconcile: ReconcileResult


def revoke_stale_acceptance(
    project_root: str, canonical_id: str, *,
    lib_dir: Optional[Path] = None, audit_log_path: Optional[str] = None,
) -> RevocationResult:
    """The operate-time entry point for the F-62 conformant-rebuild trust gap (Task B2b): checks
    ``acceptance_hash_is_stale`` for ``canonical_id`` and, if stale, forces its descriptor back to
    ``accepted: false`` (atomic), queues a re-trial migration entry, and always finishes by calling
    ``reconcile_state`` (reused) so the pause marker / pending-migration queue stay coherent with
    the SSOT -- whether or not a revocation happened this call.

    This is the operate-time mirror of ``upgrade_reconcile.py``'s own B2 wiring
    (``_reset_accepted_for_scanner_red_capability`` + ``_reconcile_lifecycle_state_best_effort``):
    intended to be called wherever a capability's acceptance is checked/completion-verified
    OUTSIDE an upgrade (a rebuild the operator made directly, with no upgrade in between) -- "the
    next reconcile/completion check" per this task's brief. Idempotent and safe to call on every
    such check: a capability that is not accepted, or whose hashes still match, is left completely
    undisturbed (``stale=False``, ``revoked=False``) and this call still returns a coherent
    ``reconcile`` view.

    CEILING (disclosed): a point-in-time check -- NOT a per-write runtime guarantee. See module
    docstring.

    Raises the same errors ``acceptance_hash_is_stale`` / ``reconcile_state`` raise
    (``IdentityResolutionError``, ``ReconcileStateError``) -- never guessed over an unverifiable
    state.
    """
    root = Path(project_root).resolve()
    # THE STALENESS CHECK, THE FLIP AND THE RECONCILE ARE ONE HELD REGION, and the reason is
    # that a lock only serializes the writers that take it. This function's flip used to land
    # OUTSIDE any lock, so a reconcile in another process could hold the lock, read
    # ``accepted: true``, watch this flip happen underneath it, and then act on its stale read --
    # clearing the marker, resolving the ledger hold and closing the very queue entry this flip
    # just created. Locking only the reconcile below would have closed nothing.
    #
    # The staleness verdict is INSIDE the region as well, deliberately: it is read-then-act on the
    # same descriptor the flip writes, so computing it outside would reintroduce a smaller copy of
    # the same stale-snapshot defect. The nested ``reconcile_state`` re-enters and takes no second
    # lock.
    with lifecycle_lock.exclusive(str(root)):
        stale = acceptance_hash_is_stale(
            str(root), canonical_id, lib_dir=lib_dir, audit_log_path=audit_log_path)

        note: Optional[str] = None
        if stale:
            index = build_capability_index(str(root))
            identity: CapabilityIdentity = index.resolve(canonical_id, "module_stem")
            _revoke_and_queue_retrial(
                root, identity.aliases, identity.canonical_id, kind=RETRIAL_KIND_STALE)
            note = STALE_ACCEPTANCE_NOTE

        reconcile = reconcile_state(str(root), canonical_id)
        return RevocationResult(
            canonical_id=reconcile.canonical_id, stale=stale, revoked=stale,
            note=note, reconcile=reconcile,
        )


# ---------------------------------------------------------------------------
# Operator repudiation: taking an approval back.
#
# Until this existed an operator could approve a capability for live use and had no way to
# un-approve it. That gap is worse than it sounds: it also meant a record of consent the operator
# does NOT recognise -- one whose receipt is gone, or that they never gave -- had no sanctioned
# way to be marked as such, so it read as genuine to every future consumer of the log.
#
# The rule this section exists to satisfy: REPUDIATING AN ACTIVE ACCEPTANCE MUST REVOKE
# ``accepted: true`` AND QUEUE A RE-TRIAL. A repudiation that appended a row while live
# authorization stayed standing would be worse than none -- a control that produces a record and
# no effect, at the boundary that authorizes real external writes. So the event and the
# transition are one operation here, and the transition is the SAME one staleness revocation
# uses (``_revoke_and_queue_retrial``), never a second copy of it.
# ---------------------------------------------------------------------------

#: The plain-language note surfaced to the operator on a successful repudiation. Deliberately
#: NOT the staleness note: that one asserts the capability's code changed, and a withdrawal
#: establishes no such thing -- telling them their code moved would send them looking for an edit
#: nobody made. Note what this note therefore also does not say: that the code is UNCHANGED. A
#: withdrawal can land on an acceptance that was already stale, so that would be the same
#: unfounded claim pointed the other way, and the re-trial this queues is what settles it.
REPUDIATION_NOTE = (
    "Your approval for this capability is now on record as taken back, and it is switched off. "
    "It will not run live again until you try it again and approve it again."
)

#: The note when the flag did NOT end up off. Only reachable if the descriptor was re-accepted
#: between the revocation and the re-read, or the flip did not land -- but the note must never
#: claim an off state the mechanism did not reach, so there is a sentence for that case rather
#: than one sentence that is true most of the time.
REPUDIATION_NOTE_STILL_ON = (
    "Your decision to take this approval back is on record. This capability is STILL marked "
    "approved for live use, which should not happen -- treat it as not approved and ask your "
    "assistant to look at security/capability_descriptors.json with you."
)

# This cause's re-trial entry words (``REPUDIATION_RETRIAL_REASON`` /
# ``REPUDIATION_RETRIAL_NEXT_STEP``) live beside the staleness cause's, above ``RETRIAL_TEXT``,
# because that mapping is what the queue writer derives an entry's words from and all of it has
# to be readable in one place.


@dataclass(frozen=True)
class RepudiationResult:
    """Outcome of one ``repudiate_acceptance`` call.

    canonical_id: the resolved canonical capability id this call acted on -- EXCEPT on the
                  blank-confirmation refusal, which returns the id exactly AS GIVEN, because that
                  refusal happens before identity resolution runs. Deliberate ordering: a caller
                  who supplied no operator words should get that plain refusal, not an
                  identity-resolution error about a name they may have typed correctly.
    repudiated:   True IFF this call appended a typed repudiation event to the acceptance log.
                  False on every refusal, and a refusal writes nothing at all.
    revoked:      True IFF this call flipped at least one descriptor entry's ``accepted`` from
                  True to False. It is False both when the capability was already not accepted
                  and when this call refused -- so it is NOT a statement that live authorization
                  is now off. For the post-state read ``reconcile.accepted``.
    reason:       plain-language refusal text; None when ``repudiated`` is True.
    note:         the operator-facing note; None on refusal.
    record:       the repudiation event that was appended; None on refusal.
    reconcile:    the ``ReconcileResult`` from the ``reconcile_state`` call made after the
                  transition, so the pause marker and pending-migration queue are coherent with
                  the just-revoked SSOT. None on refusal (nothing changed, nothing to reconcile).
    """

    canonical_id: str
    repudiated: bool
    revoked: bool
    reason: Optional[str] = None
    note: Optional[str] = None
    record: Optional[Dict[str, Any]] = None
    reconcile: Optional[ReconcileResult] = None


def repudiate_acceptance(
    project_root: str, canonical_id: str, *,
    operator_confirmation: Optional[str],
    audit_log_path: Optional[str] = None,
) -> RepudiationResult:
    """Take an approval back, HOLDING THE PROJECT LIFECYCLE LOCK across the whole sequence.

    See ``_repudiate_acceptance_unlocked`` for what it does. This wrapper exists only to hold the
    lock, and it is a wrapper rather than an indented body so that the change adds a boundary
    without touching a single line of the logic underneath it -- a re-indentation of a
    hundred-line safety-critical function is a large edit dressed as a small one.

    The region spans the read, the revocation, the appended event AND the reconcile, because a
    lock that covered only the last of those would serialize nothing that matters: another
    process's reconcile could still read ``accepted: true``, watch the revocation land, and then
    act on its stale read.

    Raises ``lifecycle_lock.LifecycleBusy`` / ``LifecycleIndeterminate``, both FAIL-CLOSED with
    nothing written -- deliberately propagated rather than swallowed, because a withdrawal that
    silently did not happen is the worst outcome available here.
    """
    with lifecycle_lock.exclusive(project_root):
        return _repudiate_acceptance_unlocked(
            project_root, canonical_id,
            operator_confirmation=operator_confirmation,
            audit_log_path=audit_log_path,
        )


def _repudiate_acceptance_unlocked(
    project_root: str, canonical_id: str, *,
    operator_confirmation: Optional[str],
    audit_log_path: Optional[str] = None,
) -> RepudiationResult:
    """The operator takes an approval back: append a typed repudiation event to the acceptance
    log AND revoke ``accepted: true`` AND queue a re-trial, as one operation.

    ``operator_confirmation`` is the operator's own words and has NO DEFAULT. A blank, whitespace
    -only, or absent value refuses: a repudiation is the operator's act, so silence must mean no
    repudiation, never "repudiated". Nothing in this package synthesizes this value, and a value
    a machine invented would record a decision nobody made -- the same class as a machine-written
    acceptance.

    WHAT IT REFUSES, and why each one is a refusal rather than a no-op:
      * no operator words (above);
      * the log's reduced answer for this capability is not ACTIVE -- there is no live approval
        on record to take back. Repudiating nothing would append consent about a state that is
        not there, and would re-queue a re-trial for a capability the operator already took back.
        This is the guard that makes "repudiation applies to an ACTIVE acceptance" true;
      * the active record carries no usable ``phase_id`` -- the event has to name the same
        (capability_id, phase_id) pair the record does, or the reducer's join will not find it
        and the repudiation would land as a line nothing reads.
    A refusal writes NOTHING: no event, no flag change, no queue entry.

    ORDER MATTERS, and it is: revoke first, append second. The failure this rule exists to
    prevent is a recorded repudiation sitting next to live authorization. If the append fails
    after a successful revocation, the capability is off with the withdrawal unrecorded -- the
    safe direction, and a re-run finds the log still ACTIVE and simply retries the append.

    Repudiating a capability whose descriptor is ALREADY ``accepted: false`` is allowed and is
    the field case this was built for: a record that reads as genuine consent with no live
    authorization behind it. There is nothing to switch off, so ``revoked`` is False, and the
    event is still recorded.

    Resolves ``canonical_id`` through the canonical-id resolver, so it raises
    ``IdentityResolutionError`` for an id that names no capability on disk and
    ``ReconcileStateError`` when the descriptor set / migration queue exists but cannot be read
    -- the same fail-closed convention as ``revoke_stale_acceptance``, reused rather than
    re-worded.

    CEILING (disclosed): build-time + operator-as-approver, like everything else in this package.
    Recording a withdrawal and clearing the flag is the sanctioned path; it is not a claim that
    nothing can set that flag again by hand.
    """
    root = Path(project_root).resolve()

    if not (isinstance(operator_confirmation, str) and operator_confirmation.strip()):
        return RepudiationResult(
            canonical_id=canonical_id, repudiated=False, revoked=False,
            reason=("nothing was recorded -- taking an approval back needs your own words, and "
                    "none were given. Nothing was changed and this capability's approval is "
                    "exactly as it was."))

    index = build_capability_index(str(root))
    if index.state_read_error:
        raise ReconcileStateError(
            "Could not safely take this capability's approval back because the capability "
            "descriptor list (security/capability_descriptors.json) or the pending-migrations "
            "queue (agents/handoffs/pending_migrations.json) exists but could not be read or is "
            "corrupted. Nothing was changed. This is NOT confirmation that nothing is wrong -- "
            "repair or restore that file, then try again."
        )

    identity: CapabilityIdentity = index.resolve(canonical_id, "module_stem")
    descriptor_set = _load_descriptor_set(root)
    entry = _find_descriptor_entry(descriptor_set, identity.aliases)

    descriptor_phase = entry.get(PHASE_ID_KEY) if entry else None
    if not isinstance(descriptor_phase, str):
        descriptor_phase = None

    log_path = audit_log_path if audit_log_path else str(root / ACCEPTANCE_LOG_REL)
    reduced = reduce_acceptance_log(log_path, identity.aliases, descriptor_phase)
    if reduced.status != ACCEPTANCE_STATUS_ACTIVE:
        return RepudiationResult(
            canonical_id=identity.canonical_id, repudiated=False, revoked=False,
            reason=_no_active_acceptance_reason(identity.canonical_id, reduced.status))

    # The event must name the pair the RECORD declares, not the spelling this call was invoked
    # with -- that is what makes the reducer's join find it.
    record_capability_id = reduced.record.get("capability_id")
    record_phase_id = reduced.record.get("phase_id")
    if not (isinstance(record_phase_id, str) and record_phase_id.strip()):
        return RepudiationResult(
            canonical_id=identity.canonical_id, repudiated=False, revoked=False,
            reason=("nothing was recorded -- this capability's approval record does not say "
                    "which phase it belongs to, so a withdrawal could not be tied to it. "
                    "Nothing was changed. Ask your assistant to look at "
                    f"{ACCEPTANCE_LOG_REL} with you."))

    # Revoke FIRST: never leave live authorization standing behind a recorded withdrawal.
    revoked = _revoke_and_queue_retrial(
        root, identity.aliases, identity.canonical_id, kind=RETRIAL_KIND_REPUDIATED)

    event = build_repudiation_record(
        record_capability_id, record_phase_id, operator_confirmation,
        repudiated_at=_utcnow_iso(),
        repudiated_implementation_hash=reduced.record.get("implementation_hash"),
    )
    append_repudiation_record(log_path, event)

    reconcile = reconcile_state(str(root), identity.canonical_id)
    return RepudiationResult(
        canonical_id=reconcile.canonical_id, repudiated=True, revoked=revoked,
        note=(REPUDIATION_NOTE_STILL_ON if reconcile.accepted else REPUDIATION_NOTE),
        record=event, reconcile=reconcile,
    )


def _no_active_acceptance_reason(canonical_id: str, status: str) -> str:
    """The refusal text for "there is no live approval on record to take back", worded to the
    SPECIFIC thing the log said. One sentence for all three would be wrong for two of them:
    "nothing was ever approved", "you already took this back", and "the approval log could not
    be read" call for three different next moves."""
    if status == ACCEPTANCE_STATUS_REPUDIATED:
        return ("nothing was recorded -- you have already taken this capability's approval "
                "back, so there is nothing live to take back again. It stays off until you "
                "trial it and approve it again.")
    if status == ACCEPTANCE_STATUS_UNREADABLE:
        return (f"nothing was recorded -- the approval log ({ACCEPTANCE_LOG_REL}) is there but "
                "could not be read, so it is not possible to tell what this capability's "
                "approval currently is. Nothing was changed. Ask your assistant to look at that "
                "file with you, then try again.")
    return ("nothing was recorded -- there is no approval on file for this capability to take "
            "back. Nothing was changed.")


# ---------------------------------------------------------------------------
# Task B3 (F-63 fix): the ONE sanctioned resume/complete-migration tool. See the module
# docstring's "The sanctioned resume/complete-migration tool" + "A4-FOLD" sections above for the
# full rationale; this section is the implementation.
# ---------------------------------------------------------------------------

def _load_receipt_for_routing(operator_receipt_ref: str) -> Optional[Dict[str, Any]]:
    """Fail-safe JSON load of the operator-acceptance receipt, used ONLY to ROUTE this call (pull
    out ``capability_id``/``phase_id`` to pass to the ceremony, which then re-validates the
    receipt itself from scratch and trusts nothing read here). Returns ``None`` on a missing /
    unreadable / malformed / non-dict file -- never raises."""
    try:
        data = json.loads(Path(operator_receipt_ref).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _extract_proof_op_kind(copy_run_proof_ref: str) -> Optional[str]:
    """Fail-safe JSON load of the copy_run_proof, used ONLY to read its own ``op_kind`` for the
    A4-fold marker/op_kind cross-check below (the ceremony has already independently validated
    this same proof by the time this is called). Returns ``None`` on a missing / unreadable /
    malformed / non-dict file, or a file carrying no string ``op_kind`` -- never raises."""
    try:
        data = json.loads(Path(copy_run_proof_ref).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    op_kind = data.get("op_kind")
    return op_kind if isinstance(op_kind, str) and op_kind else None


def _evidence_bound_marker_check(
    root: Path, canonical_id: str, proof_op_kind: Optional[str],
) -> Tuple[bool, Optional[str]]:
    """The A4-fold gate: may the pause marker for ``canonical_id`` be handed to
    ``reconcile_state`` for clearing? Returns ``(True, None)`` when it is safe to proceed
    (no marker present at all; only the uninformative ``.pause`` touch-file sentinel is present
    with no ``.json`` state to check; or a ``.json`` state IS present and carries nothing that
    contradicts the capability just accepted). Returns ``(False, reason)`` -- fail-closed, never
    clear -- when a ``.json`` state file is present but unreadable/malformed (it could be hiding a
    pause for a different capability), or when it IS readable but its own recorded
    ``canonical_id`` names a DIFFERENT capability, or its recorded ``paused_op_kinds`` is a
    non-empty list that does NOT include ``proof_op_kind``.

    Deliberately does NOT treat an ABSENT ``canonical_id`` field (a legacy, pre-B1 marker) as
    contradicting -- there is no evidence to contradict, and refusing every legacy marker forever
    would defeat this function's entire purpose (replacing the hand-``rm``). Only an ACTUAL
    mismatch -- a value present and different -- refuses. Same convention for
    ``paused_op_kinds``: an absent/empty list is not evidence of anything; only a non-empty list
    that excludes the accepted operation refuses.

    (xvendor R-5 fix) A non-empty ``paused_op_kinds`` list is evidence there IS a paused
    operation to cross-check against, so it also refuses when ``proof_op_kind is None`` (the
    copy-run proof's own ``op_kind`` could not be determined) -- clearing the marker in that case
    would skip the cross-check entirely rather than confirm the accepted operation is the paused
    one. An absent/empty ``paused_op_kinds`` list has nothing to cross-check, so a ``None``
    ``proof_op_kind`` still clears in that case (no over-refusal)."""
    state_path = _pause_state_path(root, canonical_id)
    pause_path = _pause_marker_path(root, canonical_id)
    if not state_path.exists() and not pause_path.exists():
        return True, None

    if not state_path.exists():
        # Only the bare touch-file sentinel is present -- no informative json state carries any
        # identity claim to contradict.
        return True, None

    try:
        raw = state_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return False, (
            "this capability was accepted, but its pause marker's own state file "
            f"({PAUSED_MECHANISMS_DIR_REL}/{canonical_id}.json) exists and could not be read or "
            "parsed. That file could be hiding a pause for a different capability, so it was NOT "
            "cleared automatically (the capability stays off until this is resolved). Inspect "
            "that file by hand, repair or remove it once you have confirmed it is safe, then try "
            "completing this migration again."
        )
    if not isinstance(data, dict):
        return False, (
            "this capability was accepted, but its pause marker's own state file "
            f"({PAUSED_MECHANISMS_DIR_REL}/{canonical_id}.json) does not hold the expected "
            "structure, so it was NOT cleared automatically (the capability stays off until this "
            "is resolved). Inspect that file by hand, then try completing this migration again."
        )

    stored_canonical = data.get("canonical_id")
    if (isinstance(stored_canonical, str) and stored_canonical
            and stored_canonical != canonical_id):
        return False, (
            "this capability was accepted, but its pause marker "
            f"({PAUSED_MECHANISMS_DIR_REL}/{canonical_id}.json) is stamped for a DIFFERENT "
            f"capability ({stored_canonical!r}), not this one ({canonical_id!r}). It was NOT "
            "cleared automatically -- clearing it would risk turning the wrong capability's write "
            "path back on. Inspect that file by hand, then try completing this migration again."
        )

    stored_op_kinds = data.get("paused_op_kinds")
    stored_op_kinds_valid = (
        isinstance(stored_op_kinds, list) and stored_op_kinds
        and all(isinstance(k, str) for k in stored_op_kinds))

    # (xvendor R-5 fix) There IS a paused operation on record to cross-check against, but the
    # operation just accepted could not be determined from its own proof -- refuse fail-closed
    # rather than silently skip the cross-check and clear anyway.
    if stored_op_kinds_valid and proof_op_kind is None:
        return False, (
            "this capability was accepted, but its pause marker "
            f"({PAUSED_MECHANISMS_DIR_REL}/{canonical_id}.json) lists paused operation(s) "
            f"{sorted(stored_op_kinds)!r}, and the operation just accepted could not be "
            "determined from its own proof. It was NOT cleared automatically -- inspect that "
            "file by hand, then try completing this migration again."
        )

    if stored_op_kinds_valid and proof_op_kind not in stored_op_kinds:
        return False, (
            "this capability was accepted, but its pause marker "
            f"({PAUSED_MECHANISMS_DIR_REL}/{canonical_id}.json) lists paused operation(s) "
            f"{sorted(stored_op_kinds)!r}, which does not include the operation just accepted "
            f"({proof_op_kind!r}). It was NOT cleared automatically. Inspect that file by hand, "
            "then try completing this migration again."
        )
    return True, None


@dataclass(frozen=True)
class CompleteResult:
    """Outcome of one ``complete_migration`` call -- the sanctioned resume/complete-migration
    tool (Task B3, F-63 fix). This REPLACES the operator/agent hand-``rm`` of a pause marker: the
    only sanctioned way a capability resumes live writes after a migration/rebuild is through this
    function (or, mid-recovery after a crash between its own steps 2 and 3, a bare
    ``reconcile_state`` re-run against the same already-accepted capability).

    canonical_id: the resolved canonical capability id this call completed/attempted.
    completed:    True iff the WHOLE migration is now coherent -- the descriptor is accepted AND
                  the pause marker is confirmed cleared (``write_gate`` will permit a live write).
                  False on any refusal: the receipt could not be routed, it named a different
                  capability, the ceremony itself refused (invalid proof/receipt/phase/hash), or
                  -- the A4-fold case -- the pause marker's own recorded identity contradicted the
                  capability just accepted, so this call deliberately left it in place.
    accepted:     the descriptor's ``accepted`` value for ``canonical_id`` at the end of this
                  call. Can be True while ``completed`` is False (the A4-fold refusal case): the
                  capability IS accepted, but its marker is still present, so write_gate still
                  denies it live -- the deliberate fail-safe state, not a bug.
    reason:       plain-language reason when not fully completed; None on full success.
    acceptance:   the underlying ``AcceptanceResult`` from the ceremony (None if this call refused
                  before ever reaching it -- e.g. an unreadable/misrouted receipt).
    reconcile:    the ``ReconcileResult`` from the ``reconcile_state`` call this function makes
                  once acceptance holds AND the A4-fold marker check clears (None if acceptance
                  was refused, or if the A4-fold check itself refused first).
    """
    canonical_id: str
    completed: bool
    accepted: bool
    reason: Optional[str] = None
    acceptance: Optional[AcceptanceResult] = None
    reconcile: Optional[ReconcileResult] = None


def complete_migration(
    project_root: str,
    canonical_id: str,
    copy_run_proof_ref: str,
    operator_receipt_ref: str,
    *,
    descriptor_set_path: Optional[str] = None,
    lib_dir: Optional[Path] = None,
    audit_log_path: Optional[str] = None,
    capability_module_path: Optional[str] = None,
) -> CompleteResult:
    """Accept a capability for live use and make its views coherent, HOLDING THE PROJECT
    LIFECYCLE LOCK across the whole sequence.

    See ``_complete_migration_unlocked`` for what it does. A wrapper rather than an indented body
    for the same reason as the two above: it adds a boundary without editing a line of the logic.

    This is the direction that matters most of the three. It moves a capability INTO live
    authorization, so a concurrent revocation landing between its evidence check and its flip
    would leave the flip standing on a verdict that is no longer true -- authorization granted
    against state that had already been withdrawn.

    Raises ``lifecycle_lock.LifecycleBusy`` / ``LifecycleIndeterminate``, both FAIL-CLOSED with
    nothing written. Refusing to grant is the safe direction, so these propagate.
    """
    with lifecycle_lock.exclusive(project_root):
        return _complete_migration_unlocked(
            project_root, canonical_id, copy_run_proof_ref, operator_receipt_ref,
            descriptor_set_path=descriptor_set_path,
            lib_dir=lib_dir,
            audit_log_path=audit_log_path,
            capability_module_path=capability_module_path,
        )


def _complete_migration_unlocked(
    project_root: str,
    canonical_id: str,
    copy_run_proof_ref: str,
    operator_receipt_ref: str,
    *,
    descriptor_set_path: Optional[str] = None,
    lib_dir: Optional[Path] = None,
    audit_log_path: Optional[str] = None,
    capability_module_path: Optional[str] = None,
) -> CompleteResult:
    """The sanctioned resume/complete-migration tool (Task B3, F-63 fix): accept a capability for
    live use AND make its lifecycle views coherent, in ONE fail-safe-ordered call. Replaces the
    operator/agent hand-``rm`` of ``.wizard/paused-mechanisms/<canonical_id>.{pause,json}`` --
    after this function exists, a security marker is never deleted by hand.

    Ordering (fail-safe; see module docstring for the full rationale):
      1. Read ``operator_receipt_ref`` to route ``capability_id``/``phase_id`` to the ceremony,
         and confirm it names the SAME canonical capability as ``canonical_id`` (never let a
         receipt for a different capability drive this call).
      2. Drive ``acceptance_ceremony.accept_capability_for_live_use`` directly -- the SOLE writer
         of ``accepted: true``, re-verifying every invariant itself and appending the durable
         acceptance-audit record as part of that same write. THE liveness-ENABLING write.
      3. Only once acceptance holds: run the A4-fold evidence-bound marker check, then (only if it
         clears) call ``reconcile_state`` -- clears the pause marker + closes the migration entry.
         This is the LAST liveness-enabling step; a crash between 2 and 3 leaves ``accepted: true``
         with the marker still present (write_gate denies -- fail-safe OFF), and a re-run (of this
         function, or of a bare ``reconcile_state`` call) converges idempotently.

    Raises ``external_write.capability_identity.IdentityResolutionError`` if ``canonical_id`` does
    not resolve to a real capability module on disk, and ``ReconcileStateError`` if the descriptor
    set or migration queue exists but could not be read/parsed -- the same fail-closed convention
    ``reconcile_state`` / ``acceptance_hash_is_stale`` already apply, reused here rather than
    duplicated with different wording.
    """
    root = Path(project_root).resolve()
    index = build_capability_index(str(root))
    if index.state_read_error:
        raise ReconcileStateError(
            "Could not safely complete this migration because the capability descriptor list "
            "(security/capability_descriptors.json) or the pending-migrations queue "
            "(agents/handoffs/pending_migrations.json) exists but could not be read or is "
            "corrupted. This is NOT confirmation that nothing is wrong -- repair or restore that "
            "file, then try again."
        )
    identity: CapabilityIdentity = index.resolve(canonical_id, "module_stem")

    # --- Step 1: route from the receipt; reuse the ceremony's own validation, never hand-roll a
    # second hash/shape check here.
    receipt = _load_receipt_for_routing(operator_receipt_ref)
    if receipt is None:
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=(
                f"could not read the operator-acceptance receipt at {operator_receipt_ref!r} as "
                "JSON -- nothing was accepted, nothing was cleared."))

    receipt_capability_id = receipt.get("capability_id")
    receipt_phase_id = receipt.get("phase_id")
    if not (isinstance(receipt_capability_id, str) and receipt_capability_id):
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=(
                "the operator-acceptance receipt carries no capability_id -- nothing was "
                "accepted, nothing was cleared."))
    if not (isinstance(receipt_phase_id, str) and receipt_phase_id):
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=(
                "the operator-acceptance receipt carries no phase_id -- nothing was accepted, "
                "nothing was cleared."))

    try:
        receipt_identity = index.resolve(receipt_capability_id, "unknown")
    except IdentityResolutionError as e:
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=e.operator_message)
    if receipt_identity.canonical_id != identity.canonical_id:
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=(
                f"the operator-acceptance receipt names capability {receipt_capability_id!r}, "
                f"which resolves to a different capability ({receipt_identity.canonical_id!r}) "
                f"than the one this call was asked to complete ({identity.canonical_id!r}). "
                "Refusing -- nothing was accepted, nothing was cleared."))

    # --- Step 2: the ceremony -- sole writer of accepted:true, re-verifies everything itself.
    # (Task B3 correctness note) acceptance_ceremony's OWN descriptor_set_path/audit_log_path
    # defaults are CWD-relative (it is normally invoked with cwd == project root, per this
    # package's "agents run from project root" convention) -- but complete_migration explicitly
    # takes a project_root argument that may legitimately differ from cwd (every test in this
    # suite does), so a caller-omitted path here is resolved against `root`, never silently left
    # to fall through to the ceremony's own cwd-relative default.
    resolved_descriptor_set_path = (
        descriptor_set_path if descriptor_set_path is not None
        else str(root / DESCRIPTOR_SET_REL)
    )
    resolved_audit_log_path = (
        audit_log_path if audit_log_path is not None
        else str(root / ACCEPTANCE_LOG_REL)
    )
    # (Coordinator review fix) capability_module_path's own default inside the ceremony is ALSO
    # CWD-relative (<cwd>/agents/capabilities/<capability_id>_capability.py) -- same convention,
    # same bug class, as the two paths above. Left unresolved, a caller whose process cwd differs
    # from `root` silently gets capability_module_hash: null recorded in the acceptance record,
    # and acceptance_hash_is_stale treats a null value as ALWAYS stale -- so a capability just
    # resumed through this function would be immediately, wrongly, re-flagged stale with no code
    # changed. Resolve against `root` (using the CANONICAL id, mirroring the same path
    # construction already used by _resolve_op_kinds / acceptance_hash_is_stale above) exactly
    # like descriptor_set_path / audit_log_path already are.
    resolved_capability_module_path = (
        capability_module_path if capability_module_path is not None
        else str(root / CAPABILITIES_DIR_REL / f"{identity.canonical_id}{CAPABILITY_FILE_SUFFIX}")
    )
    acceptance = accept_capability_for_live_use(
        receipt_capability_id, receipt_phase_id, copy_run_proof_ref, operator_receipt_ref,
        descriptor_set_path=resolved_descriptor_set_path, lib_dir=lib_dir,
        audit_log_path=resolved_audit_log_path,
        capability_module_path=resolved_capability_module_path,
    )
    if not acceptance.accepted:
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=False,
            reason=acceptance.reason, acceptance=acceptance)

    # --- Step 3: A4-fold evidence-bound marker check, THEN (only if it clears) reconcile_state.
    proof_op_kind = _extract_proof_op_kind(copy_run_proof_ref)
    marker_ok, marker_refusal = _evidence_bound_marker_check(
        root, identity.canonical_id, proof_op_kind)
    if not marker_ok:
        return CompleteResult(
            canonical_id=identity.canonical_id, completed=False, accepted=True,
            reason=marker_refusal, acceptance=acceptance)

    reconcile = reconcile_state(str(root), identity.canonical_id)
    completed = not reconcile.marker_present
    return CompleteResult(
        canonical_id=reconcile.canonical_id, completed=completed, accepted=True,
        reason=None if completed else (
            "this capability was accepted, but its pause marker is still present after "
            "reconciling. This should not happen -- inspect "
            f"{PAUSED_MECHANISMS_DIR_REL}/{reconcile.canonical_id}.* by hand."),
        acceptance=acceptance, reconcile=reconcile,
    )


# ---------------------------------------------------------------------------
# Task B5 (F-59 class, Phase 3 Cut 1 capstone): the layered completion self-check gate.
# ---------------------------------------------------------------------------
#
# Why this exists
# ------------------------------------------------------------------------------
# Every mechanism above this point (B1 reconcile, B2b staleness, B3 complete_migration, B4 audit
# idempotency) makes ONE piece of the lifecycle state trustworthy. Nothing until now answers the
# single question an operator/agent actually asks after a migration or resume finishes: "is this
# capability ACTUALLY, SAFELY done?" Answering that wrong in the optimistic direction is the F-59
# failure class this task closes -- an agent telling the operator "done" when a core invariant
# (never accepted, code changed since approval, no audit trail, a still-open migration) does not
# hold. ``check_completion`` is the ONE function that question routes through.
#
# THE GATE IS LAYERED (cross-vendor design-consult finding, authoritative, binding)
# ------------------------------------------------------------------------------
# Three tiers, never flattened into one boolean:
#
#   1. CORE-SAFETY (``core_ok`` -- gates ``done``): SSOT-accepted (the descriptor's own
#      ``accepted`` field) AND importable AND scanner_clean AND a verified re-acceptance/audit
#      event exists for this capability's accepted phase (an actual JSONL record, not merely
#      ``accepted: true`` with nothing behind it -- the exact B4/F-59 defect) AND
#      acceptance-not-stale (B2b: the code has not changed since that record was written).
#
#   2. PROJECTION-CONSISTENCY (``projection_ok`` -- ALSO gates ``done``, but tracked separately):
#      no leftover pause marker, no still-open pending-migration entry, AND no marker/migration
#      state that exists but could not be positively read (fail-closed on the unverifiable case,
#      not just the confirmed-bad one) -- the same coherence ``reconcile_state`` exists to
#      establish (see this module's own docstring), reused here as a DEFINITION, not re-invoked as
#      a WRITE (see "no mutation" below).
#
#   3. OPERATOR-SIGNAL (``operator_signal_ok`` -- REPORTED, NEVER a gate): ``capability_health``'s
#      composite ``health == "green"`` verdict. This is DELIBERATELY excluded from ``done``/
#      ``core_ok``/``projection_ok``. ``capability_health`` reads the SAME descriptor/marker/
#      migration-queue stores this gate reads, AND depends on the same identity-resolution layer
#      -- folding it into the gate would make "done" circular on itself (an F-61-class
#      identity-resolution hiccup, or a health-side false-RED from an overly conservative
#      marker-shape read, would DEADLOCK acceptance of a capability that is otherwise genuinely
#      safe and complete). A health RED is surfaced to the operator (``operator_signal_ok=False``
#      in the result, folded into the printed block) but NEVER withholds ``DONE``.
#
# Reuse, not re-derivation, of capability_health's own per-capability signals
# ------------------------------------------------------------------------------
# ``importable``, ``scanner_clean``, and ``acceptance_stale`` are read DIRECTLY off the matching
# record from ``capability_health.check_capabilities`` -- never re-run (this module does not
# re-execute the AST bypass scanner or the isolated-subprocess import attempt a second time; that
# module already owns that safety-ordered, fail-closed machinery). ``paused``, ``pending_
# migration``, AND ``state_read_error`` (also read from that SAME record) are what THIS gate's
# projection-consistency layer is built from: ``paused``/``pending_migration`` are a genuine
# confirmed-not-coherent signal (``"projection-coherent"``); ``state_read_error`` is a SEPARATE,
# equally fail-closed signal (``"projection-unverifiable"``) for a marker/migration-queue file
# that EXISTS but could not be positively read/parsed (e.g. a ``.json`` pause-state path created
# as a directory) -- genuinely UNVERIFIED, never silently folded into "not paused, not pending".
# (CRITICAL fix, post-review: an earlier revision of this gate read only ``paused``/
# ``pending_migration`` and ignored ``state_read_error`` entirely, which fail-OPENED exactly this
# case -- ``done=True`` for a capability whose marker state literally could not be verified. That
# contradicted this module's own fail-closed doctrine elsewhere and ``capability_health``'s own
# documented "existing-but-unreadable must fail-closed to RED, never a silent guess"; the fix
# folds ``state_read_error`` into ``projection_ok`` so an unverifiable marker/queue state blocks
# ``done`` exactly like every other unverifiable input in this module does.)
#
# Imported LOCALLY (function-scope), not at module import time: ``capability_health`` imports
# ``acceptance_hash_is_stale`` / ``ReconcileStateError`` FROM this module at ITS OWN top level, so
# a module-level import here would be a real import cycle (``lifecycle_state`` ->
# ``capability_health`` -> ``lifecycle_state``). A local import at call time is safe (both modules
# are already fully loaded by then) and is the established way this codebase breaks this exact
# class of cycle.
#
# No mutation -- a "check" that changes what it is checking is not a check
# ------------------------------------------------------------------------------
# ``check_completion`` NEVER writes to disk. Projection-consistency reuses ``reconcile_state``'s
# own DEFINITION of coherence (no marker present, no migration entry open) via
# ``capability_health``'s already-computed, read-only ``paused``/``pending_migration`` booleans --
# it does NOT call ``reconcile_state`` itself, which is a converging WRITER (it clears markers /
# closes migration entries when it finds ``accepted: true``). Calling a writer from inside a
# gate whose own binding constraint is "no state change" on any exit would blur exactly the line
# this task exists to keep bright: the CLI below is a hard, side-effect-free, deterministic
# report -- never a repair action bundled into a status check.
#
# Fail-closed on unverifiable state
# ------------------------------------------------------------------------------
# A capability descriptor set or pending-migration queue that EXISTS but could not be read/parsed
# (``build_capability_index(...).state_read_error``), or a ``canonical_id`` that does not resolve
# to a real capability (``IdentityResolutionError``), makes the WHOLE picture unverifiable --
# ``check_completion`` refuses to guess "done" over that and returns ``done=False`` with a
# plain-language, no-traceback message and a concrete next step (repair the file / confirm the
# capability id), exactly the same fail-closed direction as every other function in this module.
#
# Stdlib only -- this module ships into the operator's own runtime, ``agents/lib/external_write/``.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CompletionResult:
    """Outcome of one ``check_completion`` call -- the layered completion self-check gate.

    done:               ``core_ok AND projection_ok`` -- NEVER includes ``operator_signal_ok``
                         (health is reported, not gating; see module section docstring above).
    core_ok:             True iff EVERY core-safety conjunct held: SSOT-accepted, importable,
                         scanner_clean, a verified acceptance/audit record exists for this
                         capability's currently accepted phase, and acceptance-not-stale (B2b).
    projection_ok:       True iff the pause-marker / pending-migration views are coherent (no
                         leftover marker, no still-open migration entry) for this capability.
    operator_signal_ok:  ``capability_health``'s composite ``health == "green"`` verdict for this
                         capability -- REPORTED ONLY, never a factor in ``done``/``core_ok``/
                         ``projection_ok``.
    failed_conjuncts:    Machine-stable short keys naming every core-safety or
                         projection-consistency conjunct that did NOT hold this call (empty when
                         ``done`` is True). Never includes an operator-signal/health entry --
                         health never fails this gate, so it is never listed as a reason ``done``
                         is False.
    operator_message:    The plain-language, no-traceback block a caller relays VERBATIM to the
                         operator (this is also exactly what the CLI ``__main__`` below prints).
    """
    done: bool
    core_ok: bool
    projection_ok: bool
    operator_signal_ok: bool
    failed_conjuncts: List[str]
    operator_message: str


# Plain-language (detail, next-step) pairs for every conjunct key this gate can report as failed.
# Keyed by the SAME short strings ``check_completion`` appends to ``failed_conjuncts`` -- an
# unrecognized key (should never happen; defensive only) falls back to a generic pair rather than
# raising or omitting the line.
_CONJUNCT_EXPLANATIONS: Dict[str, Tuple[str, str]] = {
    "project-state-unreadable": (
        "this project's capability descriptor list or pending-migrations queue exists but could "
        "not be read or is corrupted, so nothing here can be safely confirmed.",
        "Repair or restore security/capability_descriptors.json and/or "
        "agents/handoffs/pending_migrations.json, then run this check again.",
    ),
    "capability-unresolved": (
        "this capability's name could not be matched to a known capability in this project.",
        "Confirm the exact capability id/name, then run this check again.",
    ),
    "accepted": (
        "it has not been approved for live use yet (its descriptor is not marked accepted).",
        "Complete its acceptance/approval step (the copy-run trial plus operator confirmation), "
        "then run this check again.",
    ),
    "importable": (
        "its code could not be loaded (a broken import).",
        "Fix the import error reported by this capability's health check "
        "(python3 agents/lib/external_write/capability_health.py), then run this check again.",
    ),
    "scanner-clean": (
        "its code failed the automated safety scan.",
        "Fix the flagged code pattern(s) reported by this capability's health check "
        "(python3 agents/lib/external_write/capability_health.py), then run this check again.",
    ),
    "audit-appended": (
        "no durable audit record could be verified for its approval (the acceptance log carries "
        "no entry matching its currently accepted phase).",
        "Re-run its acceptance/approval step so a fresh audit record is recorded, then run this "
        "check again.",
    ),
    "acceptance-not-stale": (
        "its code changed since it was approved, so that approval is no longer current.",
        "Re-run its copy-run trial and approve it again, then run this check again.",
    ),
    # Also distinct from "audit-appended", and for the mirror-image reason: nothing here
    # established that a record is absent -- the file could not be read at all. Saying "carries
    # no entry" would be a claim from evidence nobody has, with a repair attached (re-run the
    # approval) that does not address a file the project cannot open.
    "audit-log-readable": (
        "its approval log is there but could not be read, so whether its approval was recorded "
        "could not be determined. This is not confirmation that anything is missing.",
        # ACCEPTANCE_LOG_REL, not a fourth literal spelling of it: the three deliberate,
        # test-pinned copies of this path are pinned to each other, and a fourth with nothing
        # forcing agreement would be the defect that idiom exists to avoid.
        f"Repair or restore {ACCEPTANCE_LOG_REL} so it can be read, then run this check again.",
    ),
    # Distinct from "audit-appended" on purpose. The record IS on file here -- what changed is
    # that the operator took it back. Reporting that as a missing record would be untrue, and
    # would point them at repairing an audit trail that is intact.
    "acceptance-not-repudiated": (
        "you took your approval for this capability back, so it is not approved for live use "
        "-- even though it is still marked approved here.",
        "Re-run its trial and approve it again if you want it back, then run this check again. "
        "If you do not want it back, leave it off.",
    ),
    "projection-coherent": (
        "its internal state is not fully settled yet (a leftover pause marker or an open "
        "pending-migration entry remains for it).",
        "Run the migration-completion step again (the sanctioned complete_migration tool), then "
        "run this check again.",
    ),
    "projection-unverifiable": (
        "its pause-marker and/or pending-migration state could not be positively read (a file "
        "exists in an unexpected or unreadable shape), so it could not be confirmed settled -- "
        "safe state is: not done.",
        "Inspect .wizard/paused-mechanisms/<capability id>.* and "
        "agents/handoffs/pending_migrations.json by hand, repair or remove anything malformed or "
        "wrongly shaped, then run this check again.",
    ),
    "capability-not-found-in-health-check": (
        "this capability could not be found by the health checker, so its status could not be "
        "verified.",
        "Confirm the capability's source file is present at "
        "agents/capabilities/<capability_id>_capability.py, then run this check again.",
    ),
    # (Cut 1.5 / v0.19.0, Task A -- V15-3 keystone) A PROJECT-WIDE, attribution-free block: this
    # project carries an OPEN "bespoke writer" external-write bypass (a hand-rolled write path that
    # skips the sanctioned, gated write surface), so nothing here can be called done -- INDEPENDENT
    # of whether the bypass resolves to THIS capability. The actual file(s) to fix are named on
    # their own line(s) by _completion_not_done_message (a static detail cannot carry them).
    #
    # THE NEXT STEP IS NOT WRITTEN HERE, AND THAT IS THE CORRECTION. This entry used to say
    # "rebuild the flagged file(s) ... through the sanctioned write path" -- one static repair for
    # every flagged file, authored at this surface, blind to what the safety check actually found.
    # For a file no rebuild of ours can rewrite that is a dead end presented as a next step, and it
    # was a third independently-worded copy of guidance the state->action registry already owns.
    # A project-wide conjunct cannot carry a per-file repair, so it no longer claims to: the step
    # for each file is rendered per relpath from the registry by _completion_not_done_message,
    # keyed on the state that writer is really in.
    "open_external_write_bypass": (
        "this project has an open, hand-rolled file that writes to your external world by a path "
        "that bypasses the sanctioned, safety-gated write surface -- so it is not safe to call "
        "anything here done until that is rebuilt, regardless of this capability's own state.",
        "What to do depends on what the safety check found for each file, so the step for each one "
        "is named on its own line below. Once they are all settled, run this check again.",
    ),
}

_GENERIC_CONJUNCT_EXPLANATION: Tuple[str, str] = (
    "an internal check did not pass.",
    "Investigate, then run this check again.",
)


def _completion_not_done_message(
    canonical_id: str,
    failed_conjuncts: List[str],
    bypass_writer_relpaths: Optional[List[str]] = None,
    bypass_read_error: bool = False,
    bypass_owning_capability_by_relpath: Optional[Dict[str, str]] = None,
    bypass_next_step_by_relpath: Optional[Dict[str, str]] = None,
) -> str:
    """``bypass_next_step_by_relpath`` carries the registry-rendered step for each
    flagged file, keyed on the state that writer is actually in. It is passed in
    rather than derived here so this function stays a pure renderer, and so the one
    place that classifies a writer stays the one place that classifies a writer."""
    lines = [
        f"NOT FINISHED -- {canonical_id!r} is not yet confirmed safe/complete for live use.",
        "Safe state: treat this capability as NOT authorized for additional live writes based "
        "on this check alone.",
    ]
    for key in failed_conjuncts:
        detail, next_step = _CONJUNCT_EXPLANATIONS.get(key, _GENERIC_CONJUNCT_EXPLANATION)
        lines.append(f"- Why: {detail}")
        lines.append(f"  Next: {next_step}")
        # (Cut 1.5 / v0.19.0, Task A) name the actual bespoke-writer file(s) to fix -- a static
        # explanation cannot carry them, and the operator needs the concrete path(s).
        if key == "open_external_write_bypass":
            if bypass_read_error:
                lines.append(
                    "  Affected: the pending-migrations queue "
                    "(agents/handoffs/pending_migrations.json) exists but could not be read, so "
                    "any bespoke external-write bypass must be treated as unresolved (safe "
                    "state). Repair or restore that file, then run this check again.")
            for relpath in (bypass_writer_relpaths or []):
                # (Cut 1.5 / v0.19.0, Task E -- ADVISORY ONLY) When the owning capability is
                # resolved with strong evidence, name it too -- purely a message enrichment.
                # An ambiguous/unresolved owner (the common case) leaves this line exactly as
                # Task A wrote it: the file is still named, just without the "(part of X)"
                # clause. This dict is NEVER consulted above to decide `failed_conjuncts` itself
                # -- see derive_owning_capability's own docstring on why ownership can never
                # gate safety.
                owner = (bypass_owning_capability_by_relpath or {}).get(relpath)
                if owner:
                    lines.append(f"  Fix this file: {relpath} (part of `{owner}`)")
                else:
                    lines.append(f"  Fix this file: {relpath}")
                # The step for THIS file, rendered from the state->action registry by
                # whoever classified it -- never composed here. It differs per file:
                # one that our own remediator covers is rebuilt, one it cannot is a
                # decision only the operator can make, and one nobody could classify
                # goes to a person. Absent (an older caller, or a relpath nothing
                # classified) leaves the line off rather than inventing a step.
                step = (bypass_next_step_by_relpath or {}).get(relpath)
                if step:
                    lines.append(f"    Next for this file: {step}")
    return "\n".join(lines)


def _completion_done_message(canonical_id: str, operator_signal_ok: bool) -> str:
    lines = [f"DONE -- {canonical_id!r} is fully migrated and confirmed safe for live use."]
    if not operator_signal_ok:
        lines.append(
            "Note: this capability's automated health check currently reports a problem "
            "(run python3 agents/lib/external_write/capability_health.py for details). This "
            "does NOT block completion, but you may want to look into it."
        )
    return "\n".join(lines)


def check_completion(project_root: str, canonical_id: str) -> CompletionResult:
    """The layered completion self-check gate (Task B5, F-59 class): the ONE function an agent
    calls after a migration/resume completes to decide whether it is safe to tell the operator
    "done". See this section's own module-level docstring above for the full layered-predicate
    rationale (core-safety gates ``done``; projection-consistency also gates ``done``, tracked
    separately; the operator-signal/health verdict is reported but NEVER gates ``done``).

    Read-only: never writes to disk, never flips ``accepted``, never clears a marker or closes a
    migration entry -- see the "No mutation" section of the module docstring above. Fail-closed:
    an unresolvable ``canonical_id`` or an unreadable/corrupted project-state file makes ``done``
    False with a plain-language, no-traceback ``operator_message`` and a concrete next step,
    exactly like every other function in this module.
    """
    root = Path(project_root).resolve()

    index = build_capability_index(str(root))
    if index.state_read_error:
        failed = ["project-state-unreadable"]
        return CompletionResult(
            done=False, core_ok=False, projection_ok=False, operator_signal_ok=False,
            failed_conjuncts=failed,
            operator_message=_completion_not_done_message(canonical_id, failed),
        )

    try:
        identity: CapabilityIdentity = index.resolve(canonical_id, "unknown")
    except IdentityResolutionError:
        failed = ["capability-unresolved"]
        return CompletionResult(
            done=False, core_ok=False, projection_ok=False, operator_signal_ok=False,
            failed_conjuncts=failed,
            operator_message=_completion_not_done_message(canonical_id, failed),
        )

    cid = identity.canonical_id

    core_failed: List[str] = []
    projection_failed: List[str] = []

    descriptor_set = _load_descriptor_set(root)
    entry = _find_descriptor_entry(descriptor_set, identity.aliases)
    accepted = bool(entry.get("accepted")) if entry else False
    if not accepted:
        core_failed.append("accepted")

    # Local import -- breaks the lifecycle_state <-> capability_health import cycle (see module
    # section docstring's "Reuse, not re-derivation" note). Reused, never re-implemented: the AST
    # bypass scan and the isolated-subprocess import attempt already live in capability_health.
    from external_write import capability_health

    records = capability_health.check_capabilities(str(root))
    record = next((r for r in records if r.get("capability_id") == cid), None)

    if record is None:
        # Fail-closed: a canonical id this gate itself resolved should always be enumerable by
        # capability_health too (same union-of-descriptor-set-and-source-files universe) -- if it
        # is not, that is itself unverifiable, never a silent pass. Nothing was positively
        # verified on EITHER axis, so both core_ok and projection_ok must fail here -- leaving
        # projection_ok=True (as an earlier revision did) was itself a fail-open: "not found" is
        # not the same as "confirmed coherent".
        core_failed.append("capability-not-found-in-health-check")
        projection_failed.append("projection-coherent")
        importable = False
        scanner_clean = False
        acceptance_stale = True
        paused = True
        pending_migration = True
        state_read_error = True
        health_green = False
    else:
        importable = bool(record.get("importable"))
        scanner_clean = bool(record.get("scanner_clean"))
        acceptance_stale = bool(record.get("acceptance_stale"))
        paused = bool(record.get("paused"))
        pending_migration = bool(record.get("pending_migration"))
        state_read_error = bool(record.get("state_read_error"))
        health_green = record.get("health") == "green"

        if not importable:
            core_failed.append("importable")
        if not scanner_clean:
            core_failed.append("scanner-clean")
        if acceptance_stale:
            core_failed.append("acceptance-not-stale")
        if paused or pending_migration:
            projection_failed.append("projection-coherent")
        if state_read_error:
            # (CRITICAL fix, post-review) An existing-but-unreadable/wrong-shaped marker or
            # migration-queue file (capability_health._is_paused / _is_pending_migration's own
            # read_error signal) is genuinely UNVERIFIED, not confirmed clean -- it must NOT be
            # silently folded into "not paused, not pending" the way a plain boolean read would.
            # This mirrors the SAME fail-closed direction as the project-state-unreadable /
            # capability-unresolved early returns above, and capability_health's own documented
            # doctrine ("existing-but-unreadable must fail-closed to RED, never a silent guess").
            projection_failed.append("projection-unverifiable")

    phase_id = entry.get(PHASE_ID_KEY) if entry else None
    raw_capability_id = (
        entry.get("id") if entry and isinstance(entry.get("id"), str) else cid
    )
    audit_log_path = str(root / ACCEPTANCE_LOG_REL)
    # (Cut 1.9 / B2') Read the log's CURRENT answer, not merely whether a matching line exists:
    # an acceptance the operator has since taken back is still a well-formed line, and counting
    # it would let a repudiated approval satisfy this gate. Two distinct conjuncts come out of
    # the one read, because "no record was ever written" and "you took that approval back" need
    # different sentences -- telling an operator no record was found when their own withdrawal is
    # sitting in the log would be a false claim with a wrong next step attached.
    audit_status = (
        reduce_acceptance_log(audit_log_path, (raw_capability_id,), phase_id).status
        if (accepted and isinstance(phase_id, str) and bool(phase_id)) else None
    )
    audit_ok = audit_status == ACCEPTANCE_STATUS_ACTIVE
    if not audit_ok:
        if audit_status == ACCEPTANCE_STATUS_REPUDIATED:
            core_failed.append("acceptance-not-repudiated")
        elif audit_status == ACCEPTANCE_STATUS_UNREADABLE:
            # A log that exists and cannot be read is not evidence that no entry exists, and
            # "re-run your acceptance step" is the wrong repair for a permissions/IO problem.
            core_failed.append("audit-log-readable")
        else:
            core_failed.append("audit-appended")

    # (Cut 1.5 / v0.19.0, Task A -- V15-3 keystone) PROJECT-WIDE, attribution-free fail-closed
    # block: ANY open bespoke-writer external-write bypass in this project (a hand-rolled write
    # path keyed on a relpath-derived mechanism_id, structurally invisible to the id-keyed
    # pending-migration view above) makes the gate non-done, INDEPENDENT of whether the bypass
    # resolves to `cid`. Fail-closed on an unreadable queue: a read failure is treated as blocking
    # (never a silent "no bypass" false green). This is a distinct projection-consistency
    # conjunct -- the project's external-write views are not coherent while a sanctioned-path
    # bypass remains open.
    # (Cut 1.5 / v0.19.0, Task A reads full entries -- not just relpaths -- so Task E's advisory
    # ownership enrichment below can be derived from the SAME read, with no second queue read and
    # no change whatsoever to the safety-decision inputs: `bypass_writer_relpaths` is derived
    # from these same entries and is byte-for-value identical to what
    # `open_bespoke_writer_relpaths` itself would have returned.)
    # (Cut 1.6 / Task 2) The DECISION keys on the BLOCKING SUBSET, not on every open entry.
    # The presence-of-violation principle is unchanged -- what changed is WHICH entries
    # are admitted to the blocking set (see _ext_write_state's Task 1 section): a non-live test
    # module or an operator-acknowledged unrepairable writer is still OPEN and still reported by
    # `capability_health --overall`, but it no longer holds this capability's completion hostage.
    # Without this, one unrepairable writer bricked completion project-wide, permanently
    # (F-VAL19-1/F-VAL19-5). Fail-closed is untouched: a read error still blocks.
    bypass_entries: List[Dict[str, Any]] = []
    bypass_read_error = False
    try:
        bypass_entries = _ext_write_state.blocking_bespoke_writer_migrations(str(root))
    except _ext_write_state.ExternalWriteStateReadError:
        bypass_read_error = True
    bypass_writer_relpaths: List[str] = sorted({
        str(e.get("writer_relpath")) for e in bypass_entries
    })
    if bypass_read_error or bypass_writer_relpaths:
        projection_failed.append("open_external_write_bypass")

    # (Cut 1.5 / v0.19.0, Task E -- ADVISORY ONLY, message enrichment) Best-effort, per-relpath
    # owning-capability lookup for the message below -- NEVER consulted by the block decision
    # above (already made, entirely from `bypass_entries`/`bypass_read_error`). A lookup failure
    # for any one entry is skipped (that file is simply named without attribution), never
    # allowed to affect `projection_failed`/`done` or crash this read-only gate.
    bypass_owning_capability_by_relpath: Dict[str, str] = {}
    for _relpath in bypass_writer_relpaths:
        _entry = next(
            (e for e in bypass_entries if str(e.get("writer_relpath")) == _relpath), None)
        if _entry is None:
            continue
        try:
            _derived = _ext_write_state.derive_owning_capability(str(root), _entry)
        except Exception:
            continue
        if _derived.get("ownership_status") == "resolved" and _derived.get("owning_capability_id"):
            bypass_owning_capability_by_relpath[_relpath] = _derived["owning_capability_id"]

    # The per-file NEXT STEP, rendered from the state->action registry rather than
    # written here. The project-wide conjunct explanation cannot carry it: whether a
    # rebuild is even possible depends on what the safety check recorded for that
    # file, and the static sentence that used to stand in for all of them told a file
    # no rebuild of ours can rewrite to rebuild itself.
    #
    # MESSAGE ENRICHMENT ONLY -- exactly like the ownership lookup above. The block
    # decision is already made, entirely from `bypass_entries`/`bypass_read_error`,
    # and nothing below may touch it. A classifier failure for one entry therefore
    # routes THAT FILE to a person instead of asserting a repair nothing established
    # applies to; it never changes `projection_failed`, and it never crashes this
    # read-only gate.
    bypass_next_step_by_relpath: Dict[str, str] = {}
    for _relpath in bypass_writer_relpaths:
        _entry = next(
            (e for e in bypass_entries if str(e.get("writer_relpath")) == _relpath), None)
        if _entry is None:
            continue
        try:
            # KIND FIRST, THEN STATE -- and the order is the whole correction.
            #
            # This queue is shared by every remediation this package records, not only
            # bespoke writers. `is_bypass_writer_entry`'s own docstring states the rule:
            # it is "what every caller must consult BEFORE asking the registry for a way
            # out -- the registry answers for a writer's STATE, and an entry that is not a
            # writer at all has no writer state to answer for." This loop asked the
            # registry first, so an entry recording that the upgrade safety check itself
            # could not finish -- whose `writer_relpath` deliberately points at the queue
            # FILE, to trip the blocking predicate -- was handed the bypass rebuild route:
            # rebuild `agents/handoffs/pending_migrations.json` "so it routes through the
            # sanctioned bulk path", and scan it. Meaningless, and addressed to the queue
            # rather than to a writer.
            #
            # A non-writer entry gets its OWN recorded next step, authored where the entry
            # is written, which is the one thing the registry cannot know. This is the
            # SAME branch the health surface's `descriptions` view already takes, reached
            # through the same two shared predicates -- not a second copy of the rule.
            #
            # BLOCKING IS UNTOUCHED. `bypass_writer_relpaths` and `bypass_read_error` are
            # already fixed above and nothing here may reach them, so what an entry blocks
            # is still decided without consulting its kind. Only what the operator READS
            # is chosen here -- precision about kind is a presentation affordance, never a
            # safety input.
            if _ext_write_state.is_bypass_writer_entry(_entry):
                _state = _ext_write_state.classify_bespoke_writer_entry(str(root), _entry)
                bypass_next_step_by_relpath[_relpath] = state_actions.instruction_for_state(
                    state_actions.writer_state_key(_state), _relpath)
            else:
                bypass_next_step_by_relpath[_relpath] = \
                    _ext_write_state.describe_blocking_entry(_entry)
        except Exception:  # noqa: BLE001 -- fail-closed to a person, never a repair.
            bypass_next_step_by_relpath[_relpath] = \
                state_actions.route_for_unclassified_state(_relpath)

    core_ok = not core_failed
    projection_ok = not projection_failed
    done = core_ok and projection_ok
    operator_signal_ok = health_green

    failed_conjuncts = core_failed + projection_failed
    operator_message = (
        _completion_done_message(cid, operator_signal_ok) if done
        else _completion_not_done_message(
            cid, failed_conjuncts,
            bypass_writer_relpaths=bypass_writer_relpaths,
            bypass_read_error=bypass_read_error,
            bypass_owning_capability_by_relpath=bypass_owning_capability_by_relpath,
            bypass_next_step_by_relpath=bypass_next_step_by_relpath)
    )

    return CompletionResult(
        done=done, core_ok=core_ok, projection_ok=projection_ok,
        operator_signal_ok=operator_signal_ok, failed_conjuncts=failed_conjuncts,
        operator_message=operator_message,
    )


# ---------------------------------------------------------------------------
# CLI entrypoint -- the deterministic "bypass the LLM for critical I/O" mechanism this task's
# brief calls for: the STOP/DONE text an agent relays VERBATIM to the operator is produced here,
# by plain Python, never phrased by a model. Reserves the literal token ``DONE`` for a genuine
# full pass (``core_ok AND projection_ok`` -- i.e. ``CompletionResult.done``); any other outcome
# exits 1 with a plain-language "not finished" block and a concrete next step, never a traceback.
#
# Usage:
#   python3 agents/lib/external_write/lifecycle_state.py <project_root> <canonical_id>
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover
    import sys as _cli_sys

    if len(_cli_sys.argv) < 3:
        print(
            "NOT FINISHED -- usage: python3 lifecycle_state.py <project_root> <canonical_id>. "
            "No project_root/canonical_id was given, so nothing was checked."
        )
        _cli_sys.exit(1)

    _cli_result = check_completion(_cli_sys.argv[1], _cli_sys.argv[2])
    print(_cli_result.operator_message)
    _cli_sys.exit(0 if (_cli_result.core_ok and _cli_result.projection_ok) else 1)
