"""The acceptance ceremony: the SOLE deterministic writer of ``accepted: true`` in
``security/capability_descriptors.json``.

The runtime ``write_gate`` authorizes a LIVE external write only for a descriptor whose
``accepted`` is exactly ``True`` and which the gate's own join selects: the entry whose ``id``
equals the RUNNING capability's identity, supplied by the trusted caller, at the operation's
effective risk class — never the operation's surface, which the descriptor schema does not carry
as a field at all. That join is the GATE's, not this module's: the ceremony below finds its
target by ``id`` alone, then checks that target's ``risk_class`` against the authoritative one
its hash-bound contract supplies (invariant 2 below). A descriptor
is ALWAYS emitted ``accepted: false`` (``capability_descriptor_registry.build_descriptor_entries``
and ``base_declared_descriptors`` never emit ``true``; the add-capability cascade only ever ADDS
``accepted: false`` entries). This module is the ONE legitimate mechanism that flips a specific
descriptor from ``accepted: false`` to ``accepted: true`` — the point at which live external side
effects become authorized. It is therefore the most trust-critical unit of the substrate.

THE OVERRIDING PROPERTY is fail-safe: on ANY missing, ambiguous, or invalid input the ceremony
REFUSES — it does not write, it leaves ``accepted: false``, and it returns a clear failure. It
never guesses a bypass. Every validation branch below defaults to refuse.

Enforcement ceiling (deliberate, disclosed): this is a BUILD-TIME + OPERATOR-AS-APPROVER gate,
NOT a runtime or OS-level guarantee. A post-build hand edit of the descriptor file can still flip
the field; the ceremony is the sole LEGITIMATE path to acceptance and makes NO claim of
tamper-proofness. It removes the accidental / model-authored acceptance, not the deliberate
operator edit.

The deterministic algorithm (no LLM, no clock or randomness in the decision)
-----------------------------------------------------------------------------
Given a target ``capability_id`` (== descriptor id), an accepted ``phase_id``, a reference to the
capability's validated ``copy_run_proof`` artifact, and an operator-acceptance receipt, the
ceremony flips exactly that descriptor's ``accepted`` to ``true`` IFF every invariant below holds:

  1. The descriptor set loads (readable, valid JSON, a list) and the target descriptor exists,
     is a well-formed dict with an in-vocabulary ``risk_class``, and is NOT a reserved base
     ``__builtin__:`` placeholder. Else refuse.
  2. NO RISK DOWNGRADE — verified against the hash-bound canon (``proof_hash``), NOT by trusting
     the mutable descriptor field: the proof declares an ``op_kind`` whose registered contract
     supplies the authoritative risk class; the descriptor's ``risk_class`` must equal it, AND
     the proof's declared ``contract_hash`` / ``implementation_hash`` must equal the freshly
     recomputed canon (any post-proof change to a hash-bound risk field — most importantly a
     ``risk_class`` downgrade — breaks the recomputed hash). Else refuse.
  3. BLAST-RADIUS CAP PRESENT — a gated descriptor must carry a positive-integer
     ``blast_radius_cap`` on the descriptor itself. Else refuse.
  4. VALIDATED COPY_RUN_PROOF — a ``copy_run_proof-v1`` artifact (the copy-run-proof contract)
     whose verdict is success (apply AND undo AND verify-restored, per
     ``validate_copy_run_proof``). Absent, failed, or unverifiable → refuse. (delete_record and
     every gated class have a success representation via the copy machinery — the ceremony
     invents no irreversible bypass.)
  4b. PROOF BOUND TO THIS CAPABILITY — the proof's ``capability_id`` must be present and equal
     the target descriptor's id (== ``capability_id``). Without this the proof↔capability join
     sits at RISK-CLASS altitude: a valid proof for a DIFFERENT same-op-kind / same-risk
     capability would cross-authorize. Absent / non-string / mismatched → refuse.
  5. OPERATOR-ACCEPTANCE RECEIPT PRESENT + BOUND — the receipt the next-phase acceptance step produces,
     bound to this exact acceptance (its ``capability_id`` / ``phase_id`` / ``copy_run_proof_ref``
     match the ceremony inputs and it carries a non-empty verbatim operator confirmation). Else
     refuse.
  6. PHASE MATCH — the descriptor's owning ``phase_id`` equals the accepted ``phase_id``. Else
     refuse.
  7. WRITE PATH IS GATED (wire-verification) — the ``copy_run_proof`` must declare
     ``capability_module_paths``: the capability's OWN write-affecting module files (its
     capability/proposal/read code — never the trusted adapter module itself). Each named path
     must exist as a real file, and the FULL set must scan CLEAN under the SAME deterministic
     AST bypass scanner the build-time gate uses (``scan.scan_paths``'s zone-aware
     scanner), reused verbatim, not reimplemented (DRY; no parallel call-graph check). A clean
     scan is the structural proof that this capability's own code can neither reach an external
     surface directly (bypassing ``run_operation``) nor construct/obtain a write-capable
     credential — i.e., that its write path is actually gated, not merely asserted to be.
     Absent, empty, non-existent-file, or non-clean (any violation kind at all) → refuse.
  8. NO SEAL GAP — ``effects_manifest._adapter_module_file`` can fail
     to resolve a registered adapter's defining module, in which case
     ``resolve_dependency_files`` / ``compute_implementation_hash`` silently EXCLUDE that
     adapter from the hashed dependency set. Because the ceremony's own Invariant-2
     recomputation would then AGREE with an equally-blind proof hash, hash equality ALONE
     cannot detect this — both hashes were never covering the real writer. This invariant asks
     ``effects_manifest.unresolvable_adapter_seal_gap(op_kind)`` explicitly and refuses if it
     reports a gap, so the ceremony never mints a seal it already knows is incomplete.
  9. DECLARED_TEST_TARGET IS THE VOCAB TOKEN, not prose — the target
     descriptor's ``declared_test_target`` must be exactly one of ``write_gate.TEST_TARGETS``
     (copy / bounded_sample / dry_run / native_undo). A prose description (e.g. "sample of 5
     real emails, manually reviewed") can never be programmatically matched by the write gate's
     LIVE_BOUNDED lookup (``write_gate._declared_entry`` does an exact string match), silently
     stranding the capability off the declarative test-target path forever. Else refuse.

Only a gated capability (an effective risk class in ``write_gate.GATED_RISK_CLASSES``) is in
scope — acceptance is meaningless for read-only / plain-reversible descriptors, so the ceremony
refuses those rather than flipping a field with no live-write semantics.

The write is ATOMIC (temp file in the same directory + ``os.replace``) so a crash can never
corrupt the trust file, and deterministic (``json.dumps(..., indent=2, ensure_ascii=False)`` +
trailing newline — the SAME formatting ``render_descriptor_registry_json`` emits, so re-emit /
parity stays reproducible). Exactly the target entry's ``accepted`` is set; every other entry and
every other key is left byte-identical.

Forward input contract (the producers below MUST conform — documented here because downstream
steps produce these inputs):

  * copy_run_proof ref  — a filesystem path to a JSON file holding one ``copy_run_proof-v1``
                          artifact (``copy_run_proof.COPY_RUN_PROOF_SCHEMA``); carries the
                          ``op_kind`` + ``implementation_hash`` + ``contract_hash`` this ceremony
                          re-verifies against the canon. The approved-design-artifact step /
                          the Step-6 acceptance step produce it. It MUST also carry
                          ``capability_module_paths`` — the real, on-disk paths of the
                          capability's own write-affecting modules (never the trusted adapter
                          module) — which this ceremony scans clean before minting acceptance
                          (Invariant 7). The producer of the copy-run proof (the supervised
                          copy-run flow) is responsible for enumerating the COMPLETE set for
                          this capability; the ceremony scans exactly what it is given.
  * operator receipt    — a filesystem path to a JSON file matching
                          ``OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA`` (see ``_REQUIRED_RECEIPT_FIELDS``):
                          {schema, capability_id, phase_id, copy_run_proof_ref,
                          operator_confirmation, accepted_at}. The next-phase Step-6 mints it from the
                          real operator confirmation and passes its path here.
  * phase binding       — the descriptor set today carries no phase field
                          (``capability_descriptor_registry.ENTRY_KEYS`` has none). This ceremony
                          defines a minimal additive ``phase_id`` string key on each descriptor
                          entry (ignored by write_gate / coverage_gate, which read only their own
                          keys). The approved-design step declares the owning phase; the emit /
                          add-capability cascade MUST populate ``phase_id`` on each emitted descriptor entry, or
                          no capability can ever be accepted (fail-safe).

The audit log is an EVENT log, and one function reduces it
-----------------------------------------------------------------------------
``DEFAULT_AUDIT_LOG_PATH`` is append-only and now carries TWO typed event shapes: the acceptance
record this ceremony writes (``ACCEPTANCE_RECORD_SCHEMA``), and a repudiation
(``REPUDIATION_RECORD_SCHEMA``) — the operator taking an approval back. A repudiation is
APPENDED; it never edits or removes the acceptance record it takes back, so the audit trail keeps
both the approval and the withdrawal.

Because a later event can change what an earlier one meant, "is this capability's acceptance
current?" is no longer answerable by looking for a matching line. ``reduce_acceptance_log`` is
the ONE function that answers it — LAST matching event wins — and every reader whose question is
that routes through it rather than scanning the file itself. Adding a repudiation without the
reducer would have produced a control that writes a row and changes nothing, which at a
write-authorizing boundary is worse than no control at all.

Reducing is NOT revoking. This module reports what the log says; flipping the descriptor's
``accepted`` back to ``false`` is a state transition on the live-write authorization flag, and it
belongs to the one function that already owns that transition
(``lifecycle_state``'s revocation path, which also queues the re-trial and reconciles the pause
marker / migration queue). Nothing here writes ``accepted``.

Emission: this module runs at OPERATOR-SIDE acceptance time (next-phase Step-6, in the operator's
project), so it must be emitted into operator systems. A later step must add it to
``_EXTERNAL_WRITE_LIB_FILES`` + the foundation bundle (NOT wired here — CANONICAL-ONLY).

Stdlib only — no third-party dependencies.
"""

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

# sys.path bootstrap (mirrors coverage_gate.py): when invoked as a direct script from the project
# root (e.g. python3 agents/lib/external_write/acceptance_ceremony.py ...), Python puts this
# file's OWN directory on sys.path, not the package parent, so the sibling
# ``from external_write...`` imports below would fail. Make the package parent (agents/lib)
# importable if it is not already (a no-op under the test harness, which sets the path itself).
# Anchored to __file__, not cwd. MUST run before the package imports below.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write.contracts import RISK_CLASSES, get_contract
from external_write.copy_run_proof import validate_copy_run_proof
from external_write.effects_manifest import unresolvable_adapter_seal_gap
from external_write.proof_hash import (
    compute_contract_hash,
    compute_implementation_hash,
    ProofHashError,
)
from external_write.scan import scan_paths
from external_write.write_gate import GATED_RISK_CLASSES, TEST_TARGETS


# The operator-acceptance receipt schema (produced by the next-phase Step-6).
OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA = "operator_acceptance_receipt-v1"

# The durable acceptance-record schema written to the audit log on a successful flip.
ACCEPTANCE_RECORD_SCHEMA = "capability_acceptance_record-v1"

# The durable REPUDIATION-event schema: the operator taking an approval back. Appended to the
# same append-only log the acceptance records live in, never written over one of them -- see the
# "The audit log is an EVENT log" section of the module docstring.
REPUDIATION_RECORD_SCHEMA = "capability_acceptance_repudiation-v1"

# The default append-only audit log for acceptance records (disk-first + audit convention).
DEFAULT_AUDIT_LOG_PATH = "security/capability_acceptance_log.jsonl"

# ---------------------------------------------------------------------------
# The reduced answer ``reduce_acceptance_log`` returns for one (capability, phase) pair.
# Four values, deliberately not a boolean: "no record was ever written", "the log could not be
# read", and "a record exists and the operator took it back" are three different facts, and a
# surface that renders them with one sentence tells the operator something untrue about two of
# them.
# ---------------------------------------------------------------------------

#: No event for this pair is on file (including: the log does not exist yet).
ACCEPTANCE_STATUS_ABSENT = "absent"
#: The latest event for this pair is a well-formed acceptance record.
ACCEPTANCE_STATUS_ACTIVE = "active"
#: The latest event for this pair is a well-formed repudiation -- the operator took it back.
ACCEPTANCE_STATUS_REPUDIATED = "repudiated"
#: The log file EXISTS but could not be opened at all, so no event could be read from it. Never
#: conflated with ABSENT: "nothing was recorded" and "we could not look" are opposite evidence.
ACCEPTANCE_STATUS_UNREADABLE = "unreadable"

ACCEPTANCE_STATUSES = frozenset({
    ACCEPTANCE_STATUS_ABSENT, ACCEPTANCE_STATUS_ACTIVE,
    ACCEPTANCE_STATUS_REPUDIATED, ACCEPTANCE_STATUS_UNREADABLE,
})

# ---------------------------------------------------------------------------
# The outcome vocabulary for ``resolve_operator_receipt_ref``. Read the function's docstring
# before consuming any of these: every one of them is a statement about a PATH, never about
# whether the receipt is genuine.
# ---------------------------------------------------------------------------

#: The ref names a path that exists and parses as a JSON object.
RECEIPT_STATUS_RESOLVED = "resolved"
#: The record carries no usable ref at all (absent key, non-string, or blank).
RECEIPT_STATUS_NO_REF = "no_ref"
#: The ref names a path that is not there (the dangling case).
RECEIPT_STATUS_ABSENT = "absent"
#: The path exists but could not be opened (a permissions or I/O error) -- distinct from absent.
RECEIPT_STATUS_UNREADABLE = "unreadable"
#: The path was read but is not valid JSON.
RECEIPT_STATUS_UNPARSABLE = "unparsable"
#: The path parsed as JSON but is not a JSON object, so it cannot be a receipt.
RECEIPT_STATUS_NOT_AN_OBJECT = "not_an_object"

RECEIPT_STATUSES = frozenset({
    RECEIPT_STATUS_RESOLVED, RECEIPT_STATUS_NO_REF, RECEIPT_STATUS_ABSENT,
    RECEIPT_STATUS_UNREADABLE, RECEIPT_STATUS_UNPARSABLE, RECEIPT_STATUS_NOT_AN_OBJECT,
})

# The additive per-entry phase-binding key this ceremony introduces (see module docstring).
PHASE_ID_KEY = "phase_id"

# Reserved base-descriptor id/name prefix — DUPLICATED from
# capability_descriptor_registry.BASE_DESCRIPTOR_ID_PREFIX (external_write cannot import the
# build-side tree) and pinned equal by
# test_external_write_acceptance_ceremony.test_base_prefix_matches_build_side, exactly as the
# write_gate vocabulary constants are pinned. A base entry is a placeholder describing that a
# built-in op EXISTS and is unaccepted; it is never a real acceptable capability, so the ceremony
# refuses it outright (defense-in-depth; the phase / receipt binding would refuse it anyway).
BASE_DESCRIPTOR_ID_PREFIX = "__builtin__:"

# (Task B2b-fix, Critical 1) Duplicated-by-value from capability_identity.CAPABILITIES_DIR_REL /
# CAPABILITY_FILE_SUFFIX (same package; duplicated rather than imported to keep this
# trust-critical module's own dependency surface minimal -- mirrors this module's existing
# by-value-duplication convention for BASE_DESCRIPTOR_ID_PREFIX above). Used ONLY to derive the
# DEFAULT capability-module path when the caller does not supply ``capability_module_path``
# explicitly (see ``accept_capability_for_live_use``'s own parameter docstring).
CAPABILITIES_DIR_REL = "agents/capabilities"
CAPABILITY_FILE_SUFFIX = "_capability.py"

# Required operator-receipt fields (fail-safe: any absent field refuses).
_REQUIRED_RECEIPT_FIELDS = (
    "schema", "capability_id", "phase_id", "copy_run_proof_ref",
    "operator_confirmation", "accepted_at",
)


@dataclass(frozen=True)
class AcceptanceResult:
    """Outcome of the acceptance ceremony.

    accepted:      True IFF every invariant held and the atomic flip succeeded.
    reason:        On refusal, a specific human-readable reason (never None when not accepted).
                   None on success.
    capability_id: The target capability id (echoed for the caller/audit).
    phase_id:      The accepted phase id.
    record_ref:    On success, the path of the audit log the acceptance record was appended to
                   (None if the record could not be written — see ``warning``).
    warning:       A non-fatal note (e.g. the audit-record append failed AFTER a successful,
                   authoritative flip). None otherwise.
    """
    accepted: bool
    reason: Optional[str] = None
    capability_id: Optional[str] = None
    phase_id: Optional[str] = None
    record_ref: Optional[str] = None
    warning: Optional[str] = None


def _refuse(reason: str, capability_id: Optional[str], phase_id: Optional[str]) -> AcceptanceResult:
    return AcceptanceResult(accepted=False, reason=reason,
                            capability_id=capability_id, phase_id=phase_id)


def _strict_load_descriptor_set(path: str) -> Any:
    """Read + parse the descriptor set STRICTLY (raises on unreadable / malformed / non-list).

    Distinct from ``write_gate.load_descriptor_set`` (which swallows errors to ``[]`` — correct
    for the read-side gate, which must fail SAFE to 'nothing accepted'). Here the ceremony must
    both distinguish 'unreadable/malformed set' as its own refusal AND obtain the exact parsed
    structure it will mutate + write back, so it parses strictly and the caller refuses on any
    exception."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("descriptor set is not a JSON array")
    return data


def _load_json_file(path: str) -> Any:
    """Fail-safe JSON load: returns None on a missing / unreadable / malformed file (the caller
    refuses on None). Never raises."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _atomic_write_json_list(path: str, data: List[Any]) -> None:
    """Write ``data`` to ``path`` atomically, matching render_descriptor_registry_json formatting.

    Writes to a temp file in the SAME directory (so ``os.replace`` is an atomic same-filesystem
    rename), flushes + fsyncs, then replaces. On ANY failure the temp file is removed and the
    original ``path`` is left untouched (``os.replace`` is atomic — a crash or exception before it
    leaves the original intact; one after it has already fully swapped in the new content)."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".capability_descriptors.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _compute_capability_module_hash(path: str) -> Optional[str]:
    """(Task B2b-fix, Critical 1) sha256 hex digest of the capability-module SOURCE FILE's
    bytes -- ``agents/capabilities/<canonical_id>_capability.py``, the capability's OWN
    ``propose_operations`` / ``plan`` logic. This closes a real gap: ``implementation_hash``
    (Invariant 2, recomputed via ``proof_hash.compute_implementation_hash``) covers only the
    contract's declared ``dependency_set`` plus the op_kind's registered ADAPTER module
    (``effects_manifest.resolve_dependency_files``) — it structurally NEVER covers the
    capability-zone module itself, so a rewrite of the capability's own guard/logic (the
    reviewer's motivating case: a ``propose_operations`` age guard edited from ">30 days" to
    ">7 days", with the adapter and call shape left completely intact) was invisible to the
    hash this acceptance already recomputes.

    Fail-safe: returns ``None`` (never raises) when the file cannot be read. The caller records
    that explicitly as a ``null`` field rather than omitting the key, and
    ``lifecycle_state.acceptance_hash_is_stale`` treats an absent-or-null value as STALE, never
    as "nothing to compare" — see that function's own docstring."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def _append_audit_log_record(audit_path: str, record: Dict[str, Any]) -> None:
    """Append ONE event to the append-only audit log as a single JSONL line.

    The one writer of a line in this file, used by both event shapes it carries (an acceptance
    record and a repudiation) so neither can drift into a different framing/newline/encoding
    convention from the other. It appends; it never rewrites or removes an existing line."""
    directory = os.path.dirname(os.path.abspath(audit_path))
    os.makedirs(directory, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _has_acceptance_record_shape(rec: Any) -> bool:
    """True IFF ``rec`` carries the load-bearing fields a real ceremony append always writes --
    a non-empty string ``implementation_hash`` and a non-empty string ``op_kind``.

    The IDENTITY join (``capability_id`` / ``phase_id``) is deliberately NOT checked here: this
    is the shape half only, so ``is_valid_acceptance_record`` (single id) and the reducer
    (a set of aliases, optional phase) can share exactly one definition of "looks like a real
    acceptance record" instead of spelling it twice."""
    if not isinstance(rec, dict):
        return False
    impl_hash = rec.get("implementation_hash")
    if not (isinstance(impl_hash, str) and impl_hash):
        return False
    op_kind = rec.get("op_kind")
    return isinstance(op_kind, str) and bool(op_kind)


def is_valid_acceptance_record(rec: Any, capability_id: str, phase_id: str) -> bool:
    """(Strictness fix, cross-vendor review) True IFF ``rec`` is a well-formed acceptance record
    for THIS EXACT ``(capability_id, phase_id)`` pair: matching ``capability_id`` / ``phase_id`` AND
    carrying the load-bearing fields a real ceremony append always writes -- a non-empty string
    ``implementation_hash`` and a non-empty string ``op_kind`` (see the ``record`` dict this
    module builds just above ``accept_capability_for_live_use``'s flip/backfill branches).

    WHERE IT IS ENFORCED. ``reduce_acceptance_log``'s ACTIVE branch calls this -- it is how a
    line becomes "the current acceptance" -- so every consumer of the reducer reaches the shape
    rules below through this one function. Those consumers, in full -- a list that enumerates is
    trusted to be complete, so this one is compared against the real call graph by test, in BOTH
    directions (a consumer missing from it fails, and a name in it that does not call the reducer
    fails too):

      * ``_acceptance_record_exists`` -- this module's own presence predicate;
      * ``_read_latest_acceptance_record`` -- ``lifecycle_state``'s staleness reader;
      * ``check_completion`` -- ``lifecycle_state``'s audit conjunct;
      * ``_repudiate_acceptance_unlocked`` -- ``lifecycle_state``'s is-there-anything-live-to-take-back
        guard;
      * ``check_capability_invariants`` -- the emitted self-QA battery's audit check;
      * ``authorization_snapshot`` -- ``capability_keep_disabled``'s record of the causal
        acceptance/withdrawal the operator is deciding against.

    The delegation itself is asserted structurally by test as well. Without it this predicate
    and the reducer would be two implementations of the same question with nothing forcing them
    to agree.

    Without this check, ANY dict with a merely-matching ``capability_id`` / ``phase_id`` -- e.g.
    a hand-crafted or partially-written junk line -- counted as "already recorded", which could
    (a) make the B4 idempotent-backfill path skip writing the real missing record, and (b) make
    ``check_completion``'s audit conjunct read OK against junk. This does not touch
    ``capability_module_hash`` (legitimately ``None`` on a real record when the module file could
    not be hashed -- see ``_compute_capability_module_hash``), only the two fields that are never
    legitimately absent from a real append.

    SHAPE PLUS THE PAIR, AND NOTHING MORE. This says the line is a well-formed acceptance record
    for this pair. It does NOT say that acceptance is still current -- a later repudiation for
    the same pair leaves this record exactly as well-formed as it was. "Is it current?" is
    ``reduce_acceptance_log``'s question, and that is the only function that answers it."""
    if not isinstance(rec, dict):
        return False
    if rec.get("capability_id") != capability_id or rec.get("phase_id") != phase_id:
        return False
    return _has_acceptance_record_shape(rec)


def is_valid_repudiation_record(rec: Any, capability_ids: Any, phase_id: Optional[str]) -> bool:
    """True IFF ``rec`` is a well-formed REPUDIATION event for a capability named by any id in
    ``capability_ids`` and (when ``phase_id`` is given) for that exact phase.

    Every clause is a POSITIVE declaration, because both directions of this predicate's error
    are costly: a false positive takes a live approval down, and a false negative leaves one
    standing that the operator has disowned. A row counts as a repudiation only if it declares
    ALL of:

      * ``schema`` exactly ``REPUDIATION_RECORD_SCHEMA`` -- never inferred from the mere absence
        of the acceptance fields;
      * ``capability_id`` among ``capability_ids`` -- the DECLARED id, joined on the same value
        every other reader of this log joins on, never a filename, stem, or line position;
      * ``phase_id`` equal to ``phase_id`` when one was given (see ``reduce_acceptance_log`` for
        what ``None`` means);
      * a non-blank string ``repudiated_at``;
      * a non-blank string ``operator_confirmation`` -- the operator's own words. A repudiation
        is the operator's act, so a row recording no words records no act: SILENCE MEANS NO
        REPUDIATION, never "repudiated". Nothing in this package writes this field from a
        default, and no machine-supplied value would make the row mean anything it does not.

    DISJOINT FROM AN ACCEPTANCE RECORD -- and here is exactly what enforces that, because the
    clauses below are NOT what does it. This predicate does not forbid ``implementation_hash`` /
    ``op_kind``, so a hand-built hybrid row carrying both a repudiation ``schema`` and those two
    fields would satisfy this AND ``is_valid_acceptance_record``. Three things keep that from
    mattering, in order of what they actually cover:

      * ``build_repudiation_record`` never emits those keys;
      * ``append_repudiation_record`` REFUSES a record carrying BOTH a non-empty
        ``implementation_hash`` AND a non-empty ``op_kind`` -- i.e. exactly the rows that would
        also satisfy ``is_valid_acceptance_record``. A row carrying only ONE of the two is
        appended, deliberately: it is not a hybrid (nothing reads it as an acceptance record),
        and refusing it would be a second, stricter shape rule living somewhere the shape rules
        do not otherwise live;
      * and if a hybrid reached the log by some other route, ``reduce_acceptance_log`` tests for
        a repudiation FIRST, so it resolves as a repudiation -- the fail-safe direction.

    So the honest statement is "nothing this module can write is a hybrid, and a hybrid that
    arrived some other way is read as a repudiation", not "the two predicates are mutually
    exclusive by construction." All three are pinned by test."""
    if not isinstance(rec, dict):
        return False
    if rec.get("schema") != REPUDIATION_RECORD_SCHEMA:
        return False
    try:
        if rec.get("capability_id") not in capability_ids:
            return False
    except TypeError:  # pragma: no cover - a non-container was passed
        return False
    if phase_id is not None and rec.get("phase_id") != phase_id:
        return False
    at = rec.get("repudiated_at")
    if not (isinstance(at, str) and at.strip()):
        return False
    confirmation = rec.get("operator_confirmation")
    return isinstance(confirmation, str) and bool(confirmation.strip())


@dataclass(frozen=True)
class ReducedAcceptance:
    """What the acceptance log currently says about ONE (capability, phase) pair.

    status:      one of ``ACCEPTANCE_STATUSES``. The whole answer -- read this; never infer the
                 state from whether ``record`` happens to be None.
    record:      the acceptance record, and ONLY when ``status`` is ACTIVE. A repudiated pair
                 deliberately hands back ``None`` even though the record is still on disk: that
                 record carries the hashes that say "this approval is current", and handing them
                 to a caller is precisely how a repudiation would end up changing nothing.
    repudiation: the repudiation event, and only when ``status`` is REPUDIATED -- so a surface
                 can quote the operator's own words back to them.
    """

    status: str
    record: Optional[Dict[str, Any]] = None
    repudiation: Optional[Dict[str, Any]] = None


def reduce_acceptance_log(
    audit_log_path: str, capability_ids: Any, phase_id: Optional[str],
) -> ReducedAcceptance:
    """THE answer to "is this capability's acceptance current?" -- reduced over the append-only
    audit log, LAST matching event wins. Every reader whose question is that one calls this;
    none of them scans the file itself.

    Why a reducer and not a presence check: the log is append-only, so taking an approval back
    means appending a repudiation, not editing the acceptance record. A reader that stopped at
    the first (or kept the latest) ACCEPTANCE record would go on answering "accepted" forever,
    and the repudiation would be a control that produces a record and no effect. Order is what
    decides: accept -> repudiate reduces to REPUDIATED, and accept -> repudiate -> accept
    reduces to ACTIVE again (an operator who re-trialled and re-approved IS approved).

    ``capability_ids`` is any container of DECLARED ids -- typically a capability's alias set --
    and a line matches only when its own ``capability_id`` value is one of them. The join is on
    the declared value, never on a filename, a module stem, or a line's position in the file.

    ``phase_id``: when given, ONLY events carrying that exact phase count -- deliberately no
    cross-phase fallback, mirroring the pre-existing reader contract this replaces. When
    ``None`` (which happens only when the descriptor itself carries no phase binding), any phase
    counts and the latest event of either kind decides; a repudiation from another phase can
    therefore reduce a phase-less read to REPUDIATED, which is the fail-safe direction -- it
    forces a re-trial rather than trusting an approval the operator disowned.

    Fail-safe, and never raises. A file that does not exist is ABSENT (nothing recorded yet --
    normal). A file that EXISTS but cannot be opened at all is UNREADABLE, never conflated with
    ABSENT. An individual malformed line is skipped rather than treated as a whole-file failure:
    an append-only log that survived a partial write on one line must not lose every other
    line's evidence."""
    try:
        with open(audit_log_path, encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return ReducedAcceptance(status=ACCEPTANCE_STATUS_ABSENT)
    except OSError:
        return ReducedAcceptance(status=ACCEPTANCE_STATUS_UNREADABLE)
    except UnicodeDecodeError:
        return ReducedAcceptance(status=ACCEPTANCE_STATUS_UNREADABLE)

    status = ACCEPTANCE_STATUS_ABSENT
    record: Optional[Dict[str, Any]] = None
    repudiation: Optional[Dict[str, Any]] = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        if is_valid_repudiation_record(rec, capability_ids, phase_id):
            status, record, repudiation = ACCEPTANCE_STATUS_REPUDIATED, None, rec
            continue
        cap_id = rec.get("capability_id")
        if cap_id not in capability_ids:
            continue
        # DELEGATE the pair+shape decision to the one predicate that owns it, rather than
        # re-spelling it here: two implementations of "is this line a real acceptance record for
        # this pair" with nothing forcing them to agree is the defect shape this package's worst
        # bugs have taken, and it would also have left that predicate with no caller on any
        # enforced path.
        #
        # The alias MEMBERSHIP just above is the only part that cannot go through it -- the
        # predicate takes a single declared id and this reducer reads over an alias set -- so the
        # id handed to it is the one that line already matched. When no phase was requested, the
        # record's own phase is passed, which makes the predicate's phase clause a self-comparison
        # and is exactly this reducer's documented ``phase_id=None`` semantics ("any phase
        # counts"), not a weakening of the predicate. Everything else -- the shape clauses -- is
        # decided there and only there.
        if is_valid_acceptance_record(
                rec, cap_id, phase_id if phase_id is not None else rec.get("phase_id")):
            status, record, repudiation = ACCEPTANCE_STATUS_ACTIVE, rec, None
    return ReducedAcceptance(status=status, record=record, repudiation=repudiation)


def build_repudiation_record(
    capability_id: str, phase_id: Optional[str], operator_confirmation: str, *,
    repudiated_at: str, repudiated_implementation_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """The one builder of a repudiation event, so its shape is declared in exactly one place.

    ``capability_id`` / ``phase_id`` MUST be copied from the acceptance record being taken back,
    not from whatever spelling the caller happened to be invoked with -- that is what makes the
    reducer's join find the event that answers for that record.

    ``repudiated_implementation_hash`` is recorded for the audit trail (WHICH approval was taken
    back) and is NOT a join key: the reducer joins on (capability_id, phase_id), the same pair
    every other reader of this log joins on. Recorded as an explicit ``null`` when unknown rather
    than omitted, so a reader can tell "not recorded" from "key absent because an older writer
    produced this line".

    Refuses a blank ``operator_confirmation``: the operator's own words are the entire content of
    this event, and a machine has nothing to put there."""
    if not (isinstance(capability_id, str) and capability_id.strip()):
        raise ValueError("a repudiation must name the capability it takes back")
    if not (isinstance(operator_confirmation, str) and operator_confirmation.strip()):
        raise ValueError(
            "a repudiation must carry the operator's own words; there is no default")
    if not (isinstance(repudiated_at, str) and repudiated_at.strip()):
        raise ValueError("a repudiation must carry the time it was recorded")
    return {
        "schema": REPUDIATION_RECORD_SCHEMA,
        "capability_id": capability_id,
        "phase_id": phase_id,
        "repudiated_at": repudiated_at,
        "operator_confirmation": operator_confirmation,
        "repudiated_implementation_hash": repudiated_implementation_hash,
    }


def append_repudiation_record(audit_log_path: str, record: Dict[str, Any]) -> None:
    """Append one repudiation event to the append-only audit log.

    Refuses a record this module's own validator does not recognize as a well-formed repudiation
    for its own declared pair, rather than writing a line the reducer would silently skip: a
    repudiation that lands as an unreadable line is indistinguishable from one that was never
    written, and the operator would be told their approval had been taken back when it had not.

    ALSO refuses a HYBRID -- a row carrying a repudiation ``schema`` together with BOTH of the
    acceptance record's own load-bearing fields (``implementation_hash`` AND ``op_kind``), which
    is precisely the shape that would satisfy ``is_valid_acceptance_record`` as well. This is the check that makes the
    two-shapes-are-disjoint property true of everything this module writes; the validators alone
    do not establish it (see ``is_valid_repudiation_record``'s own note). Enforced here rather
    than in the validator so that a hybrid which somehow reached the log by another route is
    still READ as a repudiation -- refusing it on read would let a malformed line resurrect a
    withdrawn approval, which is the fail-open direction."""
    declared_ids = (record.get("capability_id"),) if isinstance(record, dict) else ()
    declared_phase = record.get("phase_id") if isinstance(record, dict) else None
    if not is_valid_repudiation_record(record, declared_ids, declared_phase):
        raise ValueError(
            "refusing to append a malformed repudiation event -- build it with "
            "build_repudiation_record")
    if _has_acceptance_record_shape(record):
        raise ValueError(
            "refusing to append a repudiation event that also carries an acceptance record's "
            "implementation_hash / op_kind -- one line must be one event")
    _append_audit_log_record(audit_log_path, record)


@dataclass(frozen=True)
class ReceiptResolution:
    """The outcome of asking whether an acceptance record's ``operator_receipt_ref`` resolves.

    status: one of ``RECEIPT_STATUSES``.
    ref:    the ref exactly as it was recorded, when it was a usable string; else None.

    ``resolved`` is a computed property, never a stored field -- the same reasoning
    ``command_manifest.is_allowlist_eligible`` documents: a stored boolean can be set to disagree
    with the status it is supposed to summarize, and this one is read at a trust surface.
    """

    status: str
    ref: Optional[str] = None

    @property
    def resolved(self) -> bool:
        return self.status == RECEIPT_STATUS_RESOLVED


def resolve_operator_receipt_ref(
    record: Any, *, project_root: Optional[str] = None,
) -> ReceiptResolution:
    """Does this acceptance record's ``operator_receipt_ref`` point at a file that is there and
    parses as a JSON object?

    WHAT A ``resolved`` RESULT ESTABLISHES, EXACTLY: a path was recorded; something exists at
    that path; it could be read; its bytes parse as a JSON object. That is the whole claim.

    WHAT IT DOES NOT ESTABLISH -- disclosed residual, stated here because over-reading this is
    the very failure it was built to catch. It does NOT establish that the receipt is genuine,
    that its contents bind to this acceptance, that its ``capability_id`` / ``phase_id`` /
    ``copy_run_proof_ref`` match anything, or that the operator ever said the words inside it. A
    file an agent wrote a minute ago resolves exactly as well as one the operator's own
    confirmation produced. This is a RESOLUTION check, not an authenticity check, and no caller
    may render it as "this approval is genuine". The checks that DO validate a receipt's contents
    are ``accept_capability_for_live_use``'s Invariant 5, and they run at acceptance time against
    a receipt supplied then -- they cannot be re-run from a record alone, which is exactly why
    this weaker check has a job at all.

    Why it exists: before it, a record whose receipt had been deleted or moved was
    indistinguishable from one whose receipt is right there. Both read as genuine consent.

    ``project_root``, when given, resolves a RELATIVE ref against the project root rather than
    against the process working directory -- recorded refs in a real project are
    project-relative, and a reader is not guaranteed to be running from the project's top folder.

    Absent is distinguished from inaccessible via ``os.stat`` rather than an existence predicate:
    a path inside a directory the reader cannot traverse is NOT evidence that the receipt is
    gone, and reporting it gone would send an operator hunting for a file that is exactly where
    they left it. Never raises."""
    ref = record.get("operator_receipt_ref") if isinstance(record, dict) else None
    if not (isinstance(ref, str) and ref.strip()):
        return ReceiptResolution(status=RECEIPT_STATUS_NO_REF)

    path = Path(ref)
    if project_root is not None and not path.is_absolute():
        path = Path(project_root) / path

    try:
        os.stat(str(path))
    except FileNotFoundError:
        return ReceiptResolution(status=RECEIPT_STATUS_ABSENT, ref=ref)
    except OSError:
        return ReceiptResolution(status=RECEIPT_STATUS_UNREADABLE, ref=ref)

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ReceiptResolution(status=RECEIPT_STATUS_UNPARSABLE, ref=ref)
    except OSError:
        return ReceiptResolution(status=RECEIPT_STATUS_UNREADABLE, ref=ref)

    try:
        data = json.loads(text)
    except ValueError:
        return ReceiptResolution(status=RECEIPT_STATUS_UNPARSABLE, ref=ref)
    if not isinstance(data, dict):
        return ReceiptResolution(status=RECEIPT_STATUS_NOT_AN_OBJECT, ref=ref)
    return ReceiptResolution(status=RECEIPT_STATUS_RESOLVED, ref=ref)


def _acceptance_record_exists(audit_log_path: str, capability_id: str, phase_id: str) -> bool:
    """(Task B4, F-59; strictness fix, cross-vendor review) Fail-safe presence check: True IFF the
    log's CURRENT answer for THIS EXACT ``(capability_id, phase_id)`` pair is an active,
    un-repudiated acceptance -- i.e. ``reduce_acceptance_log`` reduces to
    ``ACCEPTANCE_STATUS_ACTIVE``.

    A thin boolean over the reducer, never a second scan of the file: this predicate and the
    reducer must give the same answer, so only one of them is allowed to decide.

    This is the dedup key the B4 idempotent-backfill path uses: an already-``accepted: true``
    descriptor is legitimately idempotent (no duplicate record) ONLY when a COMPLETE record for
    its own ``(capability_id, phase_id)`` pair is currently on file -- never merely because
    ``accepted is True`` (the F-59 defect: a descriptor can be ``accepted: true`` with NO audit
    record at all), and never merely because SOME dict with a matching id/phase pair happens to
    be present (a junk line with no ``implementation_hash`` / ``op_kind`` must not be mistaken
    for a real record and silently suppress the backfill).

    A REPUDIATED pair reads False here, and that is deliberate rather than incidental: the record
    on disk is still well-formed, but the operator took that approval back, so it is no longer
    evidence of a current one. For the caller (the backfill branch) that means an acceptance
    that has re-passed every invariant appends a fresh record, which is what re-approval after a
    withdrawal should leave behind.

    Fail-safe on every branch, never raises:
      * Log file does not exist yet -> no events at all -> False (the caller correctly appends).
      * Log file exists but cannot be opened at all (e.g. a permissions error) -> the reducer
        reports UNREADABLE, which is not ACTIVE -> False. Per this module's OVERRIDING fail-safe
        property, that is the safer outcome for AN AUDIT TRAIL: an extra record beats a silently
        missing one, and it never raises up into a refusal (the acceptance itself already
        happened; only audit completeness is at stake here).
      * An individual malformed line is skipped by the reducer, never fatal, and never itself
        counted as "already recorded".
    """
    return reduce_acceptance_log(
        audit_log_path, (capability_id,), phase_id).status == ACCEPTANCE_STATUS_ACTIVE


def accept_capability_for_live_use(
    capability_id: str,
    phase_id: str,
    copy_run_proof_ref: str,
    operator_receipt_ref: str,
    *,
    descriptor_set_path: Optional[str] = None,
    lib_dir: Optional[Path] = None,
    audit_log_path: Optional[str] = None,
    capability_module_path: Optional[str] = None,
) -> AcceptanceResult:
    """Accept exactly one capability for live use by flipping its descriptor's ``accepted`` to
    ``true`` — IFF every invariant in the module docstring holds. Fail-safe: on any missing /
    ambiguous / invalid input, refuse (no write; ``accepted`` stays false; a clear failure).

    Parameters
    ----------
    capability_id:         The target descriptor id to accept.
    phase_id:              The accepted phase id (must match the descriptor's owning phase).
    copy_run_proof_ref:    Filesystem path to the capability's ``copy_run_proof-v1`` JSON artifact.
    operator_receipt_ref:  Filesystem path to the operator-acceptance receipt JSON
                           (``OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA``).
    descriptor_set_path:   The descriptor-set file (default ``write_gate.DESCRIPTOR_SET_PATH``,
                           i.e. ``security/capability_descriptors.json``, project-root-relative).
    lib_dir:               Directory to resolve write-affecting dependency files for the
                           implementation-hash recomputation (default: proof_hash's own lib dir).
    audit_log_path:        Append-only acceptance-record log (default DEFAULT_AUDIT_LOG_PATH).
    capability_module_path: (Task B2b-fix) Filesystem path to the capability's OWN module file
                           (``agents/capabilities/<capability_id>_capability.py``) whose source
                           bytes are hashed into the acceptance record as ``capability_module_hash``
                           — the additive signal that lets ``lifecycle_state.acceptance_hash_is_
                           stale`` detect a capability-zone-only rebuild (e.g. a ``propose_
                           operations`` guard edit) that ``implementation_hash`` structurally
                           cannot see (that hash covers only the contract's declared
                           ``dependency_set`` + the op_kind's registered ADAPTER module — never
                           this file). Default (``None``): derived as
                           ``<cwd>/agents/capabilities/<capability_id>_capability.py`` — the SAME
                           project-root-relative convention ``descriptor_set_path`` already
                           defaults under (this ceremony runs from the operator project root).
                           Fail-safe, never a refusal reason: if this file cannot be read (missing,
                           unreadable, or the caller legitimately has no such file), the record
                           carries ``capability_module_hash: null`` rather than blocking
                           acceptance — additive and backward-compatible; the detector treats a
                           null/absent value as stale (forces one re-trial), never as "nothing to
                           verify."
    """
    # Basic input sanity — a non-string identifier is ambiguous; refuse.
    if not (isinstance(capability_id, str) and capability_id):
        return _refuse("no target capability_id supplied", None, phase_id)
    if not (isinstance(phase_id, str) and phase_id):
        return _refuse("no accepted phase_id supplied", capability_id, None)
    if not (isinstance(copy_run_proof_ref, str) and copy_run_proof_ref):
        return _refuse("no copy_run_proof reference supplied", capability_id, phase_id)
    if not (isinstance(operator_receipt_ref, str) and operator_receipt_ref):
        return _refuse("no operator-acceptance receipt reference supplied",
                       capability_id, phase_id)

    if descriptor_set_path is None:
        from external_write.write_gate import DESCRIPTOR_SET_PATH
        descriptor_set_path = DESCRIPTOR_SET_PATH
    if not descriptor_set_path:
        return _refuse("no descriptor-set path configured", capability_id, phase_id)
    if audit_log_path is None:
        audit_log_path = DEFAULT_AUDIT_LOG_PATH

    # --- Invariant 1: descriptor set loads + target well-formed ---------------------------
    try:
        entries = _strict_load_descriptor_set(descriptor_set_path)
    except Exception as e:
        return _refuse(
            f"descriptor set is unreadable / malformed / not a JSON array: {e}",
            capability_id, phase_id)

    target: Optional[Dict[str, Any]] = None
    for e in entries:
        if isinstance(e, dict) and e.get("id") == capability_id:
            target = e
            break
    if target is None:
        return _refuse(
            f"no descriptor with id {capability_id!r} in the set — nothing to accept",
            capability_id, phase_id)

    if capability_id.startswith(BASE_DESCRIPTOR_ID_PREFIX):
        return _refuse(
            f"{capability_id!r} is a reserved base placeholder descriptor, never an acceptable "
            "capability",
            capability_id, phase_id)

    descriptor_risk = target.get("risk_class")
    if not (isinstance(descriptor_risk, str) and descriptor_risk in RISK_CLASSES):
        return _refuse(
            f"target descriptor has an absent / out-of-vocabulary risk_class "
            f"{descriptor_risk!r}; known: {sorted(RISK_CLASSES)}",
            capability_id, phase_id)

    # Scope: only GATED capabilities have live-write acceptance semantics.
    if descriptor_risk not in GATED_RISK_CLASSES:
        return _refuse(
            f"acceptance applies only to gated capabilities; risk_class {descriptor_risk!r} is "
            "not gated (a read-only / plain-reversible descriptor needs no live-write acceptance)",
            capability_id, phase_id)

    # --- Invariant 3: blast-radius cap present on the gated descriptor --------------------
    cap = target.get("blast_radius_cap")
    if not (isinstance(cap, int) and not isinstance(cap, bool) and cap > 0):
        return _refuse(
            f"gated descriptor {capability_id!r} has no positive-integer blast_radius_cap "
            f"(got {cap!r}); an unbounded gated capability is never accepted",
            capability_id, phase_id)

    # --- Invariant 9: declared_test_target is the vocab token, not prose (D-i fix) --------
    # A prose description can never be programmatically matched by the write gate's
    # LIVE_BOUNDED lookup (write_gate._declared_entry does an EXACT string match against
    # TEST_TARGETS), so a mis-emitted prose value would silently strand the capability off the
    # declarative test-target path forever. Refuse rather than accept a capability like that.
    declared_target = target.get("declared_test_target")
    if not (isinstance(declared_target, str) and declared_target in TEST_TARGETS):
        return _refuse(
            f"gated descriptor {capability_id!r} has a declared_test_target that is not the "
            f"vocab token (got {declared_target!r}; must be one of {sorted(TEST_TARGETS)}) — "
            "a prose description is never programmatically matchable by the write gate",
            capability_id, phase_id)

    # --- Invariant 6: phase binding -------------------------------------------------------
    descriptor_phase = target.get(PHASE_ID_KEY)
    if not (isinstance(descriptor_phase, str) and descriptor_phase):
        return _refuse(
            f"descriptor {capability_id!r} carries no {PHASE_ID_KEY!r} binding — it cannot be "
            "accepted until its owning phase is populated (forward obligation on T4/T5)",
            capability_id, phase_id)
    if descriptor_phase != phase_id:
        return _refuse(
            f"phase mismatch: descriptor {capability_id!r} is owned by phase "
            f"{descriptor_phase!r}, not the accepted phase {phase_id!r}",
            capability_id, phase_id)

    # --- Invariant 5: operator-acceptance receipt present + bound -------------------------
    receipt = _load_json_file(operator_receipt_ref)
    if not isinstance(receipt, dict):
        return _refuse(
            "operator-acceptance receipt is missing / unreadable / malformed",
            capability_id, phase_id)
    for fld in _REQUIRED_RECEIPT_FIELDS:
        if fld not in receipt:
            return _refuse(
                f"operator receipt is missing required field {fld!r}", capability_id, phase_id)
    if receipt.get("schema") != OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA:
        return _refuse(
            f"operator receipt schema must be {OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA!r}; got "
            f"{receipt.get('schema')!r}",
            capability_id, phase_id)
    if receipt.get("capability_id") != capability_id:
        return _refuse(
            "operator receipt capability_id does not match the target — the receipt does not "
            "authorize accepting this capability",
            capability_id, phase_id)
    if receipt.get("phase_id") != phase_id:
        return _refuse(
            "operator receipt phase_id does not match the accepted phase", capability_id, phase_id)
    if receipt.get("copy_run_proof_ref") != copy_run_proof_ref:
        return _refuse(
            "operator receipt copy_run_proof_ref does not match the proof supplied — the operator "
            "did not attest to this proof",
            capability_id, phase_id)
    confirmation = receipt.get("operator_confirmation")
    if not (isinstance(confirmation, str) and confirmation.strip()):
        return _refuse(
            "operator receipt carries no non-empty operator_confirmation", capability_id, phase_id)

    # --- Invariant 4: validated copy_run_proof present ------------------------------------
    proof = _load_json_file(copy_run_proof_ref)
    if not isinstance(proof, dict):
        return _refuse(
            "copy_run_proof is missing / unreadable / malformed", capability_id, phase_id)
    proof_result = validate_copy_run_proof(proof)
    if not proof_result.ok:
        return _refuse(
            f"copy_run_proof did not validate (apply/undo/verify-restored): {proof_result.reason}",
            capability_id, phase_id)

    # --- Invariant 4b: proof BOUND to THIS specific capability ----------------------------
    # The proof must name the exact capability it proves and it must equal the target
    # descriptor's id (== capability_id). Without this, a valid proof produced for a DIFFERENT
    # same-op-kind / same-risk-class capability could satisfy the ceremony — the join would sit
    # at risk-class altitude, not at the specific capability. Fail-safe: an absent, non-string,
    # or mismatched proof capability_id refuses (a proof that does not name its capability cannot
    # authorize accepting one).
    proof_capability_id = proof.get("capability_id")
    if not (isinstance(proof_capability_id, str) and proof_capability_id):
        return _refuse(
            "copy_run_proof carries no capability_id — it does not name the capability it "
            "proves, so it cannot authorize accepting this one",
            capability_id, phase_id)
    if proof_capability_id != capability_id:
        return _refuse(
            f"copy_run_proof capability_id {proof_capability_id!r} does not match the target "
            f"capability {capability_id!r} — the proof belongs to a different capability; "
            "refusing (a same-risk proof must not cross-authorize)",
            capability_id, phase_id)

    # --- Invariant 7: WRITE PATH IS GATED (wire-verification) ------------------------
    # The proof must declare the capability's OWN write-affecting module files, and the FULL
    # set must scan clean under the SAME deterministic AST bypass scanner the build-time gate
    # runs (scan.scan_paths's zone-aware scanner). Reused verbatim, not reimplemented
    # (DRY; this is deliberately not a parallel call-graph check). Fail-safe on every branch:
    # a missing/malformed declaration, a named file that does not exist, or ANY reported
    # violation (a vendor SDK import, a direct surface-mutation call, a dynamic import, a
    # network shell-out, or a write-capable credential construction/widening) all refuse.
    module_paths = proof.get("capability_module_paths")
    if not (isinstance(module_paths, list) and module_paths
            and all(isinstance(p, str) and p.strip() for p in module_paths)):
        return _refuse(
            "copy_run_proof carries no non-empty capability_module_paths — the ceremony "
            "cannot verify the capability's write path is gated without the files to scan",
            capability_id, phase_id)
    for _p in module_paths:
        if not Path(_p).is_file():
            return _refuse(
                f"capability_module_paths entry {_p!r} does not exist as a file — a write "
                "path cannot be verified clean against a file that is not there",
                capability_id, phase_id)
    bypass_violations = scan_paths(module_paths)
    if bypass_violations:
        offenders = "; ".join(
            f"{v.path}:{v.lineno}:{v.kind}" for v in bypass_violations)
        return _refuse(
            "the capability's own modules did not pass the write-path bypass scan clean — "
            f"its write path is not gated: {offenders}",
            capability_id, phase_id)

    # --- Invariant 2: no risk downgrade, verified against the hash-bound canon -------------
    op_kind = proof.get("op_kind")
    contract = get_contract(op_kind) if isinstance(op_kind, str) else None
    if contract is None:
        return _refuse(
            f"copy_run_proof op_kind {op_kind!r} has no registered contract — cannot verify risk "
            "against the canon",
            capability_id, phase_id)

    # --- Invariant 8: NO SEAL GAP -----------------------------------------------------------
    # A registered adapter whose defining module cannot be resolved would be silently EXCLUDED
    # from the implementation_hash (effects_manifest.resolve_dependency_files) — and because
    # the ceremony's own recomputation below would be equally blind to it, the hash-equality
    # check just below can never detect this on its own (both hashes agree; neither covers the
    # adapter). Ask explicitly and refuse rather than mint a seal known to be incomplete.
    seal_gap = unresolvable_adapter_seal_gap(op_kind)
    if seal_gap is not None:
        return _refuse(seal_gap, capability_id, phase_id)

    # The descriptor's declared risk must equal the operation's contract risk (do not trust the
    # descriptor field in isolation — bind it to the contract).
    if descriptor_risk != contract.risk_class:
        return _refuse(
            f"risk mismatch: descriptor risk_class {descriptor_risk!r} does not equal the "
            f"contract risk_class {contract.risk_class!r} for op_kind {op_kind!r} — a downgrade "
            "or mis-binding; refusing",
            capability_id, phase_id)
    # The proof must be bound to the CURRENT hash canon: any post-proof change to a hash-bound
    # risk field (risk_class / requires_accepted_phase / blast_radius_cap) or to any
    # write-affecting dependency breaks these recomputed hashes.
    try:
        expected_contract_hash = compute_contract_hash(op_kind)
        expected_impl_hash = compute_implementation_hash(op_kind, lib_dir=lib_dir)
    except ProofHashError as e:
        return _refuse(
            f"could not recompute the proof-bound canon for op_kind {op_kind!r}: {e}",
            capability_id, phase_id)
    if proof.get("contract_hash") != expected_contract_hash:
        return _refuse(
            "copy_run_proof contract_hash does not match the recomputed canon — the contract "
            "(risk fields included) changed since the proof; refusing (possible risk downgrade)",
            capability_id, phase_id)
    if proof.get("implementation_hash") != expected_impl_hash:
        return _refuse(
            "copy_run_proof implementation_hash does not match the recomputed canon — the "
            "write-affecting code changed since the proof; refusing",
            capability_id, phase_id)

    # --- Build the durable acceptance record now (used by BOTH the real-flip path below and the
    # B4 idempotent-backfill path) -- built from the SAME recomputed canon (expected_contract_hash
    # / expected_impl_hash / op_kind / descriptor_risk / confirmation) regardless of which branch
    # below actually appends it, so the two paths can never disagree on record shape.
    # (Task B2b-fix, Critical 1) Resolve + hash the capability's OWN module file. Fail-safe, never
    # a refusal reason — a missing/unreadable file simply records capability_module_hash: null,
    # which the detector treats as stale (see _compute_capability_module_hash's own docstring).
    resolved_capability_module_path = (
        capability_module_path if capability_module_path is not None
        else str(Path.cwd() / CAPABILITIES_DIR_REL / f"{capability_id}{CAPABILITY_FILE_SUFFIX}")
    )
    capability_module_hash = _compute_capability_module_hash(resolved_capability_module_path)
    record = {
        "schema": ACCEPTANCE_RECORD_SCHEMA,
        "capability_id": capability_id,
        "phase_id": phase_id,
        "risk_class": descriptor_risk,
        "op_kind": op_kind,
        "copy_run_proof_ref": copy_run_proof_ref,
        "operator_receipt_ref": operator_receipt_ref,
        "contract_hash": expected_contract_hash,
        "implementation_hash": expected_impl_hash,
        "capability_module_hash": capability_module_hash,
        "operator_confirmation": confirmation,
        "receipt_accepted_at": receipt.get("accepted_at"),
    }

    # --- All invariants held: perform the atomic flip, OR (B4, F-59) backfill a missing audit
    # record for an already-accepted descriptor -------------------------------------------------
    if target.get("accepted") is True:
        # Already accepted: nothing to flip. This is EITHER (a) a legitimate idempotent
        # re-acceptance whose audit record for this exact (capability_id, phase_id) already
        # exists -- report success, no duplicate -- OR (b) the F-59 residual: the descriptor is
        # accepted:true but NO CURRENT record for this pair (a pre-B4 early-return that never
        # audited at all, a prior best-effort append that failed after the real flip, or a
        # record the operator has since REPUDIATED). An acceptance event must never be silently
        # un-audited, so (b) records it now, keyed on the pair (not merely on `accepted is
        # True`).
        #
        # The wording below says "no current record was on file" rather than "the record was
        # missing", because the predicate does not distinguish those two and the repudiated case
        # is a real one: the record IS on disk, it is simply no longer the current answer. A
        # warning that said "missing" would send someone looking for a line that is right there.
        if _acceptance_record_exists(audit_log_path, capability_id, phase_id):
            return AcceptanceResult(accepted=True, reason=None, capability_id=capability_id,
                                    phase_id=phase_id, record_ref=None,
                                    warning="descriptor was already accepted; no change written")
        try:
            _append_audit_log_record(audit_log_path, record)
        except Exception as e:
            return AcceptanceResult(
                accepted=True, reason=None, capability_id=capability_id, phase_id=phase_id,
                record_ref=None,
                warning=("descriptor was already accepted, and no current acceptance record was "
                         f"on file for this phase; recording one failed: {e}"))
        return AcceptanceResult(
            accepted=True, reason=None, capability_id=capability_id, phase_id=phase_id,
            record_ref=audit_log_path,
            warning=("descriptor was already accepted, and no current acceptance record was on "
                     "file for this phase; recorded one"))

    # Build the new entry list, flipping ONLY the target entry's `accepted` (its other keys and
    # every other entry stay byte-identical after re-dump).
    new_entries: List[Any] = []
    for e in entries:
        if e is target:
            flipped = dict(e)
            flipped["accepted"] = True
            new_entries.append(flipped)
        else:
            new_entries.append(e)

    try:
        _atomic_write_json_list(descriptor_set_path, new_entries)
    except Exception as e:
        # Atomic write failed — the original file is intact (os.replace never happened, or
        # happened wholly). Refuse; accepted stays false.
        return _refuse(
            f"atomic write of the descriptor set failed; no change made: {e}",
            capability_id, phase_id)

    # Authoritative act succeeded. Append the durable acceptance record (best-effort — a log
    # failure does NOT undo a legitimate acceptance; it is surfaced as a warning).
    try:
        _append_audit_log_record(audit_log_path, record)
    except Exception as e:
        return AcceptanceResult(
            accepted=True, reason=None, capability_id=capability_id, phase_id=phase_id,
            record_ref=None,
            warning=f"capability accepted, but the acceptance record could not be written: {e}")

    return AcceptanceResult(accepted=True, reason=None, capability_id=capability_id,
                            phase_id=phase_id, record_ref=audit_log_path)


# ---------------------------------------------------------------------------
# CLI wrapper — mirrors coverage_gate.py's invocation shape. Run from the operator project root
# so the default descriptor-set path resolves. Exits 0 on acceptance, 1 on refusal, 2 on usage.
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover
    import sys as _sys

    _args = _sys.argv[1:]
    _opts: Dict[str, Optional[str]] = {
        "--capability-id": None, "--phase-id": None, "--copy-run-proof": None,
        "--operator-receipt": None, "--descriptor-set": None, "--audit-log": None,
    }
    _i = 0
    _usage = ("Usage: acceptance_ceremony.py --capability-id <id> --phase-id <id> "
              "--copy-run-proof <path> --operator-receipt <path> "
              "[--descriptor-set <path>] [--audit-log <path>]")
    while _i < len(_args):
        _a = _args[_i]
        if _a in _opts:
            if _i + 1 >= len(_args):
                print(_usage, file=_sys.stderr)
                _sys.exit(2)
            _opts[_a] = _args[_i + 1]
            _i += 2
        else:
            print(f"unknown argument {_a!r}\n{_usage}", file=_sys.stderr)
            _sys.exit(2)

    for _req in ("--capability-id", "--phase-id", "--copy-run-proof", "--operator-receipt"):
        if not _opts[_req]:
            print(f"missing required {_req}\n{_usage}", file=_sys.stderr)
            _sys.exit(2)

    _res = accept_capability_for_live_use(
        _opts["--capability-id"], _opts["--phase-id"],
        _opts["--copy-run-proof"], _opts["--operator-receipt"],
        descriptor_set_path=_opts["--descriptor-set"],
        audit_log_path=_opts["--audit-log"])
    if _res.accepted:
        _msg = f"ACCEPTED: capability {_res.capability_id!r} is now live-authorized for phase " \
               f"{_res.phase_id!r}."
        if _res.warning:
            _msg += f" (warning: {_res.warning})"
        print(_msg)
        _sys.exit(0)
    else:
        print(f"REFUSED: {_res.reason}", file=_sys.stderr)
        _sys.exit(1)
