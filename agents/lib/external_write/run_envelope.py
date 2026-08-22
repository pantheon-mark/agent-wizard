"""The RunEnvelope primitive — the persisted approval-run manifest (Task 4, A1
— v0.12.0 Slice 1, design §0), plus the envelope-driven run path that threads
the read-only client and records per-unit verification into ``tranches[]``.

Why this exists
---------------
A live MULTI-UNIT run (a bulk whittle across chunks / a regenerated loop / a
crash-and-restart) has safety-critical run state that the "bulk op_kind" shape
left homeless: the frozen reviewed candidate set, the aggregate blast-radius
ceiling, the operator consent, and the verification trail. The RunEnvelope is
the single home for that state, persisted under the operator project. A live
run may not proceed without a spendable envelope.

I1 — SOLE-MINTER (the trust core)
---------------------------------
An APPROVED envelope with SPENDABLE budget may be minted ONLY by
``mint_run_envelope`` — the consent-ceremony entry point — exactly as
``acceptance_ceremony.accept_capability_for_live_use`` is the sole hash-bound
writer of ``accepted: true``. The mechanism that makes this hold against
GENERATED LOOP CODE (which could otherwise fabricate a fresh ``run_id`` to
escape an exhausted budget):

  * Spendable budget lives ONLY in an envelope FILE the ceremony wrote, keyed
    by ``run_id``. ``load_run_envelope`` for a caller-chosen / fabricated
    ``run_id`` finds no file and returns the EMPTY envelope (0 budget, no frozen
    reviewed set) — fail-closed at the gate.
  * The gate/run path uses the DISK envelope's budget + the DISK ledger count,
    never an in-memory object a caller hands it — so constructing a
    ``RunEnvelope`` with fake budget in memory buys nothing.
  * On load, the envelope is RE-VALIDATED for internal consistency
    (``is_spendable``): the ``reviewed_set_digest`` must recompute over the
    frozen ``reviewed_set``; the consent must be present, non-empty, and bound
    to that digest; the ceiling must grant a positive budget; and the stored
    ``ledger_window_id`` must equal the value DERIVED from the verified
    identity. A hand-fabricated envelope that skips the ceremony cannot satisfy
    all of these without effectively replaying it (which needs the operator's
    real "yes").
  * ``ledger_window_id`` is a DERIVED property (``derive_ledger_window_id`` over
    run_id + capability + op_kind + hashes + reviewed_set_digest), never the
    mutable stored field — a tampered stored value is detected and voids
    spendability.

Enforcement ceiling (unchanged, disclosed): build-time + operator-as-approver,
NOT a runtime or OS-level guarantee. Like ``acceptance_ceremony``, this is the
sole LEGITIMATE minter and re-validates everything on load; it makes no claim of
tamper-proofness against a deliberate operator hand-edit of the trust file.

Emission (forward obligation): this runs at operator-side run time, so it must
be emitted into operator systems. A later slice-close step must add
``run_envelope.py`` (and ``bounds.py``) to ``agent_emitter._EXTERNAL_WRITE_LIB_
FILES`` + the foundation bundle — NOT wired here (CANONICAL-ONLY), mirroring the
``acceptance_ceremony.py`` emission note.

Stdlib only — no third-party dependencies.
"""

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from uuid import uuid4

# sys.path bootstrap (mirrors acceptance_ceremony.py): make the package parent
# importable when run as a direct script from the project root.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write.bounds import (
    DEFAULT_KNOB_B_FLOOR,
    DEFAULT_SAMPLE_PERCENT,
    FAIL_SAFE_RECOVERY_TIER,
    absolute_cap_for_risk_class,
    knob_b_ceiling,
    recovery_tier_for_risk_class,
)
from external_write.contracts import get_contract
from external_write.operations import Result
# ``AGGREGATE_LEDGER_KEY`` IS IMPORTED FOR RE-EXPORT, NOT FOR USE HERE, and it is
# said out loud because nothing else in this module says it. The constant was
# declared here until the one decoder needed it; it moved to the module that owns
# the record it is a field of, and this module imports it back so that
# ``run_envelope.AGGREGATE_LEDGER_KEY`` still resolves for anything that already
# reads it there. By an AST load count it therefore looks exactly like an unused
# import — zero loads in this file — and a routine unused-import sweep would
# delete the one import in this line that has consumers. Two others on this line
# did look identical and WERE dead (the undecodable refusal token and the repair
# chooser, left behind when the duplicated refusal was collapsed into one, with
# zero loads here, zero importers from here, and zero references on a real
# operator estate); they are gone. This one stays.
from external_write.write_gate import (
    AGGREGATE_LEDGER_KEY, DEFAULT_LEDGER_DIR, LedgerScope,
    PersistentInvocationLedger, derive_ledger_window_id)

# Schema tag for the persisted envelope.
RUN_ENVELOPE_SCHEMA = "run_envelope-v1"

# ---------------------------------------------------------------------------
# Run-state WAL (Task D2, Cut 1.1 Cluster D — F-79/F-84 substrate)
# ---------------------------------------------------------------------------
# The explicit run-lifecycle state, persisted with the envelope. A mint always
# writes PENDING_RUN (WAL-first: intent + frozen reviewed_set + consent are
# durable before any mutation is attempted). `append_tranche` — the one place
# a tranche actually lands — advances the state to EXECUTING. A separate
# `finalize_run` finalizer (NOT the apply path) sets FINALIZED once the whole
# run is done; `run_enveloped_operation` applies one op and returns, so it
# cannot itself know a run is complete.
RUN_STATE_PENDING = "pending_run"
RUN_STATE_EXECUTING = "executing"
RUN_STATE_FINALIZED = "finalized"
# A run the operator DECIDED to stop. It is NOT "finished" -- recording an
# abandoned run as completed would falsify the ledger, which is why the
# existing `finalize_run` is deliberately NOT the close-out route for it.
# Abandonment is consent WITHDRAWAL: it removes authority, the opposite
# direction from an unpause, which is what makes it a permitted operator act
# where an unpause is not.
RUN_STATE_ABANDONED = "abandoned"
_RUN_STATES = (RUN_STATE_PENDING, RUN_STATE_EXECUTING, RUN_STATE_FINALIZED,
               RUN_STATE_ABANDONED)

# Spendability is a POSITIVE allowlist over run_state, never a denylist: a
# state absent from this set cannot authorize a write. Stated once and read by
# `RunEnvelope.is_spendable`, so a state added later is refused by default
# rather than permitted by omission.
_SPENDABLE_RUN_STATES = frozenset({RUN_STATE_PENDING, RUN_STATE_EXECUTING})
# Terminal states: a run here has stopped for good, by completion or by the
# operator's decision. Nothing may transition out of one.
_TERMINAL_RUN_STATES = frozenset({RUN_STATE_FINALIZED, RUN_STATE_ABANDONED})

# ---------------------------------------------------------------------------
# Honest recoverability reporting (Task D5, Cut 1.1 Cluster D — F-81)
# ---------------------------------------------------------------------------
# The estate OVERSTATED recoverability: it implied applied messages were
# recoverable when 225 had no surviving recovery manifest. `report_run_
# recoverability` (below) reports from DURABLE records ONLY -- every queried
# id gets an explicit claim, and any id lacking a durable applied-tranche
# entry is `not_recoverable_by_system`, never sampled-around or assumed.
RECOVERABLE_BY_SYSTEM = "recoverable_by_system"
NOT_RECOVERABLE_BY_SYSTEM = "not_recoverable_by_system"

# Project-root-relative home for persisted run envelopes (disk-first + audit).
DEFAULT_ENVELOPE_DIR = "security/run_envelopes"

# Schema tag for the INDEPENDENT run-consent receipt (Task 5, A1 — v0.12.0
# Slice 1, design §4). See the "Receipt binding" section below for why this
# is a SEPARATE persisted artifact from the envelope's own `consent` field.
RUN_CONSENT_RECEIPT_SCHEMA = "run_consent_receipt-v1"

# The key an EARLIER-FORMAT ledger record filed the run's whole-run total under is
# IMPORTED, not declared here — its one home is `write_gate`, beside the schema tag
# for the record it is a field of and beside the one decoder that now reads it. It
# was declared in this module while it was the key the envelope's aggregate ceiling
# was enforced under; that ceiling is now checked as a named limit against a single
# count, so nothing here keys anything by it. It kept being exported from here only
# because operator records on disk carry the string, and `write_gate` — which this
# module imports — could not have read it from here without inverting the
# dependency. The name still resolves through this module for anything that used
# it; there is exactly one object behind both spellings and a test pins that by
# identity rather than by equality.

# The gate tag every refusal from the envelope-to-operation identity binding
# carries. Named once and imported, never re-spelled at a call site or in a test.
OPERATION_IDENTITY_GATE = "run_envelope_operation_identity"

# ---------------------------------------------------------------------------
# reviewed_set schema versioning (Task 8, A3 / F-48 — v0.13.0 Slice 2)
# ---------------------------------------------------------------------------
#
# v1 (the v0.12.0 shape): `mint_run_envelope` validates only that `reviewed_set`
# is a non-empty list/tuple of mappings — the minimal shape every existing
# caller/test already produces (e.g. `{"unit_id": "row1", "prestate_digest": "d",
# ...}`). This is UNCHANGED and remains the default so every v0.12.0 caller
# keeps working with zero changes.
#
# v2 (the triage-driven shape): a reviewed_set produced by a judgment-path
# triage tool (see `triage.py`) carries stronger per-entry guarantees the
# operator's review actually depended on — a unique `unit_id`, a `reason_shown`
# the operator was told, and a `source_snapshot_digest` binding the entry to the
# exact state that was reviewed. F-48: without this, a mis-bucketed destructive
# item could be minted into a spendable envelope with nothing checking that the
# reviewed entries are what the operator actually reviewed, one at a time.
#
# ANTI-DOWNGRADE (AC-T8b): a caller cannot simply omit `reviewed_set_schema` (or
# pass v1) to skip the stronger v2 checks on a reviewed_set that is CLEARLY
# triage-shaped (carries the v2-only marker fields). `_looks_v2_shaped` catches
# exactly this: entries carrying `reason_shown` / `source_snapshot_digest` but
# declared v1 refuse the mint outright, rather than silently falling through to
# the weaker v1 validation. A genuinely legacy, non-triage v1 caller (the
# existing `_reviewed_set()` test shape — no `reason_shown` / no
# `source_snapshot_digest`) is unaffected and keeps minting exactly as before.
REVIEWED_SET_SCHEMA_V1 = "reviewed_set-v1"
REVIEWED_SET_SCHEMA_V2 = "reviewed_set-v2"
_REVIEWED_SET_SCHEMAS = (REVIEWED_SET_SCHEMA_V1, REVIEWED_SET_SCHEMA_V2)

# The v2-only marker fields: their mere PRESENCE on an entry is what triggers
# the anti-downgrade refusal above when the caller declares v1 anyway.
_V2_MARKER_KEYS = ("reason_shown", "source_snapshot_digest")


def _looks_v2_shaped(reviewed_set: Any) -> bool:
    """True if ANY entry carries a v2-only marker field. Used to refuse a
    declared-v1 mint over a reviewed_set that is clearly triage-shaped (AC-T8b
    anti-downgrade) -- never silently validated under the weaker v1 rules."""
    return any(
        isinstance(e, dict) and any(k in e for k in _V2_MARKER_KEYS)
        for e in (reviewed_set or []))


def _validate_reviewed_set_v2(reviewed_set: Any) -> Optional[str]:
    """The reviewed_set-v2 schema check (AC-T8b): every entry must carry a
    unique, non-empty ``unit_id``, ``reason_shown``, and
    ``source_snapshot_digest``. Returns a refusal reason string on the FIRST
    violation found (missing / empty / duplicate), or ``None`` when every
    entry passes -- fail-closed, never a partial acceptance."""
    seen_ids = set()
    for entry in (reviewed_set or []):
        uid = entry.get("unit_id") if isinstance(entry, dict) else None
        if not (isinstance(uid, str) and uid.strip()):
            return "reviewed_set-v2 entry is missing a non-empty unit_id"
        if uid in seen_ids:
            return (
                f"reviewed_set-v2 has a duplicate unit_id {uid!r} — every "
                "reviewed entry must be uniquely identified")
        seen_ids.add(uid)
        reason = entry.get("reason_shown")
        if not (isinstance(reason, str) and reason.strip()):
            return f"reviewed_set-v2 entry {uid!r} is missing a non-empty reason_shown"
        digest = entry.get("source_snapshot_digest")
        if not (isinstance(digest, str) and digest.strip()):
            return (
                f"reviewed_set-v2 entry {uid!r} is missing a non-empty "
                "source_snapshot_digest")
    return None


# Static enum -> plain-language label map for the operator-facing category
# column in ``render_review_artifact``. FIXED constant, never derived at
# render time — ``render_review_artifact`` must render identical bytes for an
# identical reviewed_set on every call (mint AND ``is_spendable`` both
# recompute the artifact from the frozen set and compare digests against it),
# so this map cannot vary by time, locale, or caller. An unrecognized/unknown
# category value is rendered verbatim (fail-safe) rather than raising, so an
# out-of-vocabulary value never breaks rendering or the digest.
_CATEGORY_PLAIN_LABELS: Dict[str, str] = {
    "uniformly_safe": "Uniformly safe",
    "contains_exceptions": "Contains exceptions",
    "requires_review": "Requires review",
    "protected": "Protected",
}


def render_review_artifact(reviewed_set: Any) -> Tuple[str, str]:
    """Deterministically render the operator-facing review artifact from the
    FROZEN ``reviewed_set`` — pure: an identical reviewed_set (content + order)
    always renders identical bytes/digest; no clock, no randomness. Returns
    ``(artifact_text, digest)``.

    This is the consent-binding surface AC-T8a closes: the caller shows this
    rendered text to the operator, the operator approves it, and the caller
    hands the EXACT approved text back to ``mint_run_envelope`` as
    ``operator_approved_review_artifact``. Mint NEVER trusts a caller-supplied
    digest number for this artifact — it always recomputes ``digest`` here,
    from the frozen reviewed_set, and separately hashes the approved text
    itself, then compares the two. A caller cannot simply assert "this digest
    matches" — the two hashes must actually agree.

    Rendered fields are ``unit_id``, a plain-language rendering of
    ``category`` (via the fixed ``_CATEGORY_PLAIN_LABELS`` map — an
    unrecognized value renders verbatim rather than raising), and
    ``reason_shown``. ``unit_id`` and the category label are deliberately
    INCLUDED here — they are exactly what the operator's approval must bind
    to (which items, and how each was classified), per the consent-binding
    purpose this function serves. What is EXCLUDED is the raw internal hash:
    ``source_snapshot_digest`` stays part of the underlying reviewed_set (and
    so still binds via ``reviewed_set_digest``), it is simply not printed
    into operator-facing text — no digest/hash leaks into the consent
    surface, the same convention ``consent_narration.py`` follows. A missing
    field renders as an empty string rather than raising — this function is
    pure rendering, never validation (schema validation is
    ``_validate_reviewed_set_v2``'s job)."""
    normalized = [dict(e) for e in (reviewed_set or [])]
    lines: List[str] = [
        "REVIEWED ITEMS FOR APPROVAL",
        f"total: {len(normalized)}",
        "",
    ]
    for e in normalized:
        unit_id = e.get("unit_id", "")
        category = e.get("category", "")
        category_label = _CATEGORY_PLAIN_LABELS.get(category, category)
        reason = e.get("reason_shown", "")
        lines.append(f"- {unit_id} [{category_label}]: {reason}")
    artifact = "\n".join(lines) + "\n"
    digest = hashlib.sha256(artifact.encode("utf-8")).hexdigest()
    return artifact, digest


# ---------------------------------------------------------------------------
# Digest / identity derivation (never a trusted stored field)
# ---------------------------------------------------------------------------

def compute_reviewed_set_digest(reviewed_set: Any) -> str:
    """Deterministic digest over the FROZEN reviewed candidate set. Sorted-key
    JSON over the ordered list of entries, so the digest is independent of dict
    insertion order but bound to entry ORDER + content."""
    normalized: List[Dict[str, Any]] = [dict(e) for e in (reviewed_set or [])]
    canon = json.dumps(normalized, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(canon.encode()).hexdigest()


# `derive_ledger_window_id` and `LedgerScope` are IMPORTED from write_gate (see
# the module imports above) rather than defined here. There is exactly one
# derivation in the package: the record on disk and the envelope in memory have to
# agree about what a window id IS, and two implementations of one digest are two
# things that can drift apart. This name stays importable from this module because
# the envelope is where callers reason about run identity.


# ---------------------------------------------------------------------------
# Envelope sub-structures (design §0)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Ceiling:
    """The aggregate blast-radius budget for one approval (Knob B, §3)."""
    granted_this_approval: int
    remaining_budget: int
    absolute_cap: int
    recovery_tier: str


@dataclass(frozen=True)
class Consent:
    """The operator consent record. ``approval_bound_to`` binds the operator's
    verbatim approval to the frozen ``reviewed_set_digest`` (the manifest
    digest/cap live in the receipt; the operator-facing sentence is Task 6)."""
    operator_approval_verbatim: str
    consent_sentence_shown: str
    approved_at: str
    approval_bound_to: str


@dataclass(frozen=True)
class Tranche:
    """One applied tranche's record: which units were applied, the per-unit
    result + verification, the aggregate verification status, and the prior
    tranche's restore result (progressive-tranche gating, §3)."""
    applied_unit_ids: Tuple[str, ...]
    per_unit_result: Dict[str, Any]
    verification_status: str
    restore_verified: Optional[bool] = None


@dataclass(frozen=True)
class RunEnvelope:
    """The persisted approval-run manifest (design §0). Above ``Operation``.

    ``ledger_window_id`` is intentionally NOT a plain stored field: the raw
    stored value is kept only for tamper-detection (``stored_ledger_window_id``);
    the authoritative value is the DERIVED ``ledger_window_id`` property."""

    run_id: str
    capability_id: str
    op_kind: str
    contract_hash: str
    implementation_hash: str
    reviewed_set: Tuple[Dict[str, Any], ...]
    reviewed_set_digest: str
    population_count: int
    stratification_summary: Dict[str, Any]
    ceiling: Optional[Ceiling]
    consent: Optional[Consent]
    evidence_policy: Dict[str, Any]
    tranches: Tuple[Tranche, ...]
    stored_ledger_window_id: str = ""
    # Task 8 (A3 / F-48): the reviewed_set schema tag ("reviewed_set-v1" default
    # / "reviewed_set-v2") and the review-artifact digest the operator's
    # approval is bound to (v2 only; empty for v1). See the "reviewed_set
    # schema versioning" section above `RunEnvelope` for the full rationale.
    reviewed_set_schema: str = REVIEWED_SET_SCHEMA_V1
    review_artifact_digest: str = ""
    # Task D2 (Cut 1.1 Cluster D): the WAL run-lifecycle state. New field,
    # appended LAST so every existing positional RunEnvelope(...) construction
    # (mint, append_tranche rebuild, hand-built test fixtures) keeps working
    # and gets the safe PENDING default when omitted.
    run_state: str = RUN_STATE_PENDING
    # Task D3 (F-80): the MACHINE mint-time audit field -- distinct from
    # `consent.approved_at` (the operator-utterance time). Appended LAST for
    # the same reason as `run_state` above. Never used as a consent time.
    minted_at: str = ""
    # Set ONLY by `abandon_run`, together with RUN_STATE_ABANDONED. Both are
    # "" on every envelope written before abandonment existed and on every
    # run that was never abandoned -- absence is the normal case, not a
    # defect, so neither is ever read as evidence of anything on its own.
    abandoned_at: str = ""
    abandonment_confirmation: str = ""

    @property
    def ledger_scope(self) -> LedgerScope:
        """This run's blast-radius window identity, as ONE immutable value.

        THE one constructor for it: the ledger this envelope spends against is
        built from this scope, and the scope block the ledger writes into its own
        record comes from the same object. So the envelope side and the ledger
        side are two representations of one identity rather than two identities
        that have to be kept in step."""
        return LedgerScope(
            run_id=self.run_id, capability_id=self.capability_id,
            op_kind=self.op_kind, contract_hash=self.contract_hash,
            implementation_hash=self.implementation_hash,
            reviewed_set_digest=self.reviewed_set_digest)

    @property
    def ledger_window_id(self) -> str:
        """The DERIVED window id (never the stored field).

        DELIBERATELY NOT ROUTED THROUGH ``ledger_scope``, and that is a decision
        rather than an oversight. ``LedgerScope`` refuses to exist with a blank
        identity field, and this property is read by ``is_spendable`` — a
        fail-closed predicate that must return a verdict, never raise. That is the
        whole reason. Routing it through the scope would ALSO move the refusal of a
        record with a blank ``capability_id`` or ``op_kind`` from the
        operation-identity binding (which names WHICH field is missing, in a
        sentence an operator can act on) up to a coarse "not spendable", losing the
        finer, actionable refusal.

        WHAT THAT WOULD *NOT* DO — corrected, because the plausible version of this
        claim is wrong and was measured: it would not make the identity binding's
        tests vacuous. Those tests assert their own precondition, so routing it
        through the scope makes them go RED with the construction error rather than
        pass while measuring nothing. They break loudly; the loss is the sentence
        the operator gets, not the test's ability to see it.

        The derivation itself is the same one function either way, so there is
        still exactly one implementation of what a window id is."""
        return derive_ledger_window_id(
            run_id=self.run_id, capability_id=self.capability_id,
            op_kind=self.op_kind, contract_hash=self.contract_hash,
            implementation_hash=self.implementation_hash,
            reviewed_set_digest=self.reviewed_set_digest)

    def is_spendable(self) -> bool:
        """True IFF this envelope is an internally-consistent, ceremony-shaped,
        approved manifest with a positive budget. Every check defaults to
        refuse — an empty / fabricated / tampered / budgetless envelope is not
        spendable (I1, fail-closed)."""
        # D2 review Fix 1: the WAL is one-way PENDING_RUN -> EXECUTING ->
        # FINALIZED. A FINALIZED run's consent is closed -- it must never be
        # spendable again, so a further run_enveloped_operation is refused by
        # this pre-check BEFORE any external write (no apply-path body change
        # needed; see also the append_tranche defense-in-depth below).
        #
        # This is a POSITIVE ALLOWLIST, and the shape is the point. It read
        # `== RUN_STATE_FINALIZED` -- a denylist -- so every state that was not
        # literally FINALIZED fell through to spendable, and the next terminal
        # state added would have been spendable the moment it existed, with
        # nothing to notice. Membership is stated once, in
        # `_SPENDABLE_RUN_STATES`, so a new state is refused by DEFAULT and has
        # to be added deliberately to become spendable. The flip is
        # behaviour-preserving over the three states that shipped before it
        # (PENDING/EXECUTING spendable, FINALIZED not), which is pinned by its
        # own test rather than asserted here.
        if self.run_state not in _SPENDABLE_RUN_STATES:
            return False
        if not self.reviewed_set:
            return False
        if self.reviewed_set_digest != compute_reviewed_set_digest(self.reviewed_set):
            return False
        if self.consent is None:
            return False
        verbatim = self.consent.operator_approval_verbatim
        if not (isinstance(verbatim, str) and verbatim.strip()):
            return False
        if self.consent.approval_bound_to != self.reviewed_set_digest:
            return False
        if self.ceiling is None or self.ceiling.granted_this_approval <= 0:
            return False
        # C1: the stored window id must be PRESENT and equal the derived value.
        # A minted envelope always persists the derived id, so an EMPTY stored
        # value can no longer short-circuit this check to "spendable" — it fails
        # closed (a hand-built envelope that leaves it blank is refused), and a
        # tampered value that disagrees with the derived one is refused too.
        if not self.stored_ledger_window_id:
            return False
        if self.stored_ledger_window_id != self.ledger_window_id:
            return False
        # AC-T8a (verify half): for a reviewed_set-v2 envelope, the stored
        # review_artifact_digest must RECOMPUTE from the CURRENT reviewed_set
        # via render_review_artifact — never trusted as a bare stored field.
        # This mirrors the reviewed_set_digest self-check just above; it
        # catches a tamper of review_artifact_digest alone, or a reviewed_set
        # edit that leaves a now-stale review_artifact_digest behind. (A
        # single WHOLESALE self-consistent tamper of every one of these
        # fields together is the same disclosed residual the reviewed_set_digest/
        # consent self-check already carries -- see the "Receipt binding"
        # section above; closing that fully is the independent-receipt
        # mechanism, out of this check's scope.)
        if self.reviewed_set_schema == REVIEWED_SET_SCHEMA_V2:
            if not self.review_artifact_digest:
                return False
            _, recomputed_artifact_digest = render_review_artifact(self.reviewed_set)
            if self.review_artifact_digest != recomputed_artifact_digest:
                return False
        return True

    def remaining_budget(self) -> int:
        """The granted aggregate budget (0 when not spendable). Dynamic
        consumption is tracked by the persistent ledger keyed by
        ``ledger_window_id``, not decremented on this field."""
        if not self.is_spendable() or self.ceiling is None:
            return 0
        return self.ceiling.remaining_budget


# ---------------------------------------------------------------------------
# (De)serialization
# ---------------------------------------------------------------------------

def _empty_envelope(run_id: str) -> RunEnvelope:
    """The fail-closed EMPTY envelope: 0 budget, no frozen reviewed set. Returned
    for a fabricated / absent / malformed envelope (I1, fail-closed)."""
    return RunEnvelope(
        run_id=run_id if isinstance(run_id, str) else "",
        capability_id="", op_kind="", contract_hash="", implementation_hash="",
        reviewed_set=(), reviewed_set_digest="", population_count=0,
        stratification_summary={},
        ceiling=Ceiling(0, 0, 0, FAIL_SAFE_RECOVERY_TIER),
        consent=None, evidence_policy={}, tranches=(), stored_ledger_window_id="",
        reviewed_set_schema=REVIEWED_SET_SCHEMA_V1, review_artifact_digest="",
        # An empty envelope is not spendable regardless (0 budget, no consent);
        # FINALIZED communicates it plainly as "not a live/resumable run".
        run_state=RUN_STATE_FINALIZED)


def _to_disk_dict(env: RunEnvelope) -> Dict[str, Any]:
    return {
        "schema": RUN_ENVELOPE_SCHEMA,
        "run_id": env.run_id,
        "capability_id": env.capability_id,
        "op_kind": env.op_kind,
        "contract_hash": env.contract_hash,
        "implementation_hash": env.implementation_hash,
        "reviewed_set": [dict(e) for e in env.reviewed_set],
        "reviewed_set_digest": env.reviewed_set_digest,
        "population_count": env.population_count,
        "stratification_summary": dict(env.stratification_summary),
        "ceiling": None if env.ceiling is None else {
            "granted_this_approval": env.ceiling.granted_this_approval,
            "remaining_budget": env.ceiling.remaining_budget,
            "absolute_cap": env.ceiling.absolute_cap,
            "recovery_tier": env.ceiling.recovery_tier,
        },
        "consent": None if env.consent is None else {
            "operator_approval_verbatim": env.consent.operator_approval_verbatim,
            "consent_sentence_shown": env.consent.consent_sentence_shown,
            "approved_at": env.consent.approved_at,
            "approval_bound_to": env.consent.approval_bound_to,
        },
        "evidence_policy": dict(env.evidence_policy),
        # Persist the DERIVED window id (tamper-detected on load).
        "ledger_window_id": env.ledger_window_id,
        "reviewed_set_schema": env.reviewed_set_schema,
        "review_artifact_digest": env.review_artifact_digest,
        "run_state": env.run_state,
        "minted_at": env.minted_at,
        "abandoned_at": env.abandoned_at,
        "abandonment_confirmation": env.abandonment_confirmation,
        "tranches": [
            {
                "applied_unit_ids": list(t.applied_unit_ids),
                "per_unit_result": t.per_unit_result,
                "verification_status": t.verification_status,
                "restore_verified": t.restore_verified,
            }
            for t in env.tranches
        ],
    }


def _resolve_run_state(raw_run_state: Any, tranches: Any) -> str:
    """Resolve the on-disk ``run_state`` for ``_from_disk_dict`` (D2 review,
    Fixes 2/3). A present, recognized (``_RUN_STATES``-member) value is
    trusted verbatim. Otherwise -- the key is absent, falsy, or carries a
    corrupt/garbage value not in ``_RUN_STATES`` -- fall back fail-safe to a
    TRANCHE-AWARE default: ``RUN_STATE_EXECUTING`` if ``tranches`` is
    non-empty (a genuine pre-D2 on-disk envelope already mid-execution --
    the killed-mid-run F-79 shape -- must not misreport as PENDING), else
    ``RUN_STATE_PENDING``. Never propagates an unrecognized value verbatim."""
    if isinstance(raw_run_state, str) and raw_run_state in _RUN_STATES:
        return raw_run_state
    return RUN_STATE_EXECUTING if tranches else RUN_STATE_PENDING


def _from_disk_dict(raw: Dict[str, Any], run_id: str) -> RunEnvelope:
    """Build a RunEnvelope from a parsed disk dict. Tolerant of missing keys —
    a missing/blank field simply leaves the envelope non-spendable via
    ``is_spendable`` (never raises, never treats a malformed field as valid)."""
    ceiling_raw = raw.get("ceiling")
    ceiling = None
    if isinstance(ceiling_raw, dict):
        try:
            ceiling = Ceiling(
                granted_this_approval=int(ceiling_raw.get("granted_this_approval", 0)),
                remaining_budget=int(ceiling_raw.get("remaining_budget", 0)),
                absolute_cap=int(ceiling_raw.get("absolute_cap", 0)),
                recovery_tier=str(ceiling_raw.get("recovery_tier", FAIL_SAFE_RECOVERY_TIER)),
            )
        except (TypeError, ValueError):
            ceiling = None

    consent_raw = raw.get("consent")
    consent = None
    if isinstance(consent_raw, dict):
        consent = Consent(
            operator_approval_verbatim=str(consent_raw.get("operator_approval_verbatim", "")),
            consent_sentence_shown=str(consent_raw.get("consent_sentence_shown", "")),
            approved_at=str(consent_raw.get("approved_at", "")),
            approval_bound_to=str(consent_raw.get("approval_bound_to", "")),
        )

    reviewed_set_raw = raw.get("reviewed_set")
    reviewed_set: Tuple[Dict[str, Any], ...] = tuple(
        e for e in reviewed_set_raw if isinstance(e, dict)) \
        if isinstance(reviewed_set_raw, list) else ()

    tranches_raw = raw.get("tranches")
    tranches: List[Tranche] = []
    if isinstance(tranches_raw, list):
        for t in tranches_raw:
            if not isinstance(t, dict):
                continue
            tranches.append(Tranche(
                applied_unit_ids=tuple(t.get("applied_unit_ids") or ()),
                per_unit_result=t.get("per_unit_result") or {},
                verification_status=str(t.get("verification_status", "")),
                restore_verified=t.get("restore_verified"),
            ))

    return RunEnvelope(
        run_id=str(raw.get("run_id", run_id)),
        capability_id=str(raw.get("capability_id", "")),
        op_kind=str(raw.get("op_kind", "")),
        contract_hash=str(raw.get("contract_hash", "")),
        implementation_hash=str(raw.get("implementation_hash", "")),
        reviewed_set=reviewed_set,
        reviewed_set_digest=str(raw.get("reviewed_set_digest", "")),
        population_count=int(raw.get("population_count", 0))
        if isinstance(raw.get("population_count", 0), int) else 0,
        stratification_summary=raw.get("stratification_summary") or {},
        ceiling=ceiling,
        consent=consent,
        evidence_policy=raw.get("evidence_policy") or {},
        tranches=tuple(tranches),
        stored_ledger_window_id=str(raw.get("ledger_window_id", "")),
        reviewed_set_schema=str(raw.get("reviewed_set_schema") or REVIEWED_SET_SCHEMA_V1),
        review_artifact_digest=str(raw.get("review_artifact_digest", "")),
        # D2 review Fixes 2/3: an older envelope written before Task D2 (no
        # run_state on disk), or one carrying a corrupt/unrecognized value,
        # is resolved tranche-aware rather than defaulting blindly to
        # PENDING -- see `_resolve_run_state`.
        run_state=_resolve_run_state(raw.get("run_state"), tranches),
        # Task D3: machine mint-time audit metadata, distinct from
        # consent.approved_at. Absent on a pre-D3 on-disk envelope -> "".
        minted_at=str(raw.get("minted_at") or ""),
        # Absent on any envelope written before abandonment existed, and on
        # every run that was never abandoned -> "".
        abandoned_at=str(raw.get("abandoned_at") or ""),
        abandonment_confirmation=str(
            raw.get("abandonment_confirmation") or ""),
    )


def _safe_run_id(run_id: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in run_id)


def _envelope_path(run_id: str, envelope_dir: Optional[str]) -> str:
    directory = envelope_dir if envelope_dir else DEFAULT_ENVELOPE_DIR
    return os.path.join(directory, f"{_safe_run_id(run_id)}.json")


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".run_envelope.", suffix=".tmp", dir=directory)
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


def _exclusive_write_json(path: str, data: Dict[str, Any]) -> None:
    """Like ``_atomic_write_json`` but FAILS CLOSED if ``path`` already exists —
    a run_id/receipt is write-once; a re-used id must never clobber a prior
    run's recovery record (F-79). Callers treat ``FileExistsError`` as a mint
    refusal."""
    if os.path.exists(path):
        raise FileExistsError(path)
    _atomic_write_json(path, data)


def load_run_envelope(run_id: str, *, envelope_dir: Optional[str] = None) -> RunEnvelope:
    """Load the persisted envelope for ``run_id``. FAIL-CLOSED: an absent /
    unreadable / malformed file returns the EMPTY envelope (0 budget) — never a
    permissive one. Spendability is re-validated by ``is_spendable`` (I1)."""
    if not (isinstance(run_id, str) and run_id):
        return _empty_envelope(run_id if isinstance(run_id, str) else "")
    path = _envelope_path(run_id, envelope_dir)
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return _empty_envelope(run_id)
    if not isinstance(raw, dict):
        return _empty_envelope(run_id)
    return _from_disk_dict(raw, run_id)


# ---------------------------------------------------------------------------
# Orphaned-run enumerator (Cut 1.3, V15-3c) — a read-only survey over every
# run-envelope file on disk, feeding a later aggregate health-status object
# and a future cleanup feature. Purely additive; does not alter the WAL.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RunEnvelopeSummary:
    run_id: str
    run_state: str
    raw_had_run_state: bool
    capability_id: str
    minted_at: str
    tranche_count: int


@dataclass(frozen=True)
class RunEnvelopeSurvey:
    """WHAT THE SURVEY SAW, AND WHAT IT COULD NOT SEE — the second half being the
    whole reason this type exists.

    ``enumerate_run_envelopes`` answers "which runs are on disk" and has always
    answered a directory it could not list, and a file it could not read, with
    SILENCE: an empty list, indistinguishable from a project that has never run
    anything. That is honest for a best-effort survey feeding an advisory list,
    and it is the wrong input for anything that must FAIL CLOSED, because "no
    runs" and "nothing could be read" are opposite findings and only one of them
    licenses proceeding. A caller that needs the difference reads it here.

    ``directory_absent`` is the ONE sound absence: no run-envelope directory has
    ever been created, so no run has ever been minted. ``directory_unreadable``
    is its opposite — the directory is there and its contents could not be
    established — and the two are told apart with ``os.lstat`` rather than an
    ``isdir`` test, so a symlink whose target is gone reads as unreadable rather
    than as "nothing was ever run": something made that link, and what it pointed
    at is no longer there.

    ``unreadable_names`` carries every entry that exists and could not be turned
    into a summary — unreadable, not JSON, or JSON that is not an object. Those
    entries are STILL omitted from ``summaries``, because a summary cannot be
    invented for a record nobody could read; they are named here instead of
    dropped."""
    summaries: Tuple[RunEnvelopeSummary, ...]
    directory_absent: bool
    directory_unreadable: bool
    unreadable_names: Tuple[str, ...]

    @property
    def fully_established(self) -> bool:
        """True IFF every run record on disk was read. A fail-closed caller
        proceeds only on this; anything else means the survey is a floor, not a
        census, and "no active runs" cannot be concluded from it."""
        return not (self.directory_unreadable or self.unreadable_names)


def survey_run_envelopes(project_root=".", *, envelope_dir=None) -> RunEnvelopeSurvey:
    """THE survey. Reads every run-envelope record on disk and reports what it
    could not read alongside what it could.

    Reads the RAW json per file (not load_run_envelope) so an old-format record
    with no ``run_state`` key is distinguishable (raw_had_run_state).

    This never raises: an unreadable directory or file is REPORTED, not thrown,
    because the callers that must fail closed need a verdict they can compose
    with other evidence rather than an exception to catch. Fail-soft in what it
    returns, fail-honest in what it says it saw."""
    base = envelope_dir if envelope_dir is not None else os.path.join(
        str(project_root), DEFAULT_ENVELOPE_DIR)
    out = []
    unreadable = []
    try:
        os.lstat(base)
    except FileNotFoundError:
        return RunEnvelopeSurvey(summaries=(), directory_absent=True,
                                 directory_unreadable=False, unreadable_names=())
    except OSError:
        return RunEnvelopeSurvey(summaries=(), directory_absent=False,
                                 directory_unreadable=True, unreadable_names=())
    try:
        names = sorted(os.listdir(base))
    except OSError:
        # The path EXISTS (the lstat above succeeded) and its contents could not
        # be established — a mode-000 directory, a dangling link, a plain file
        # where a directory belongs. None of those is "no runs".
        return RunEnvelopeSurvey(summaries=(), directory_absent=False,
                                 directory_unreadable=True, unreadable_names=())
    for name in names:
        if not name.endswith(".json") or name.endswith(".consent_receipt.json"):
            continue
        path = os.path.join(base, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            unreadable.append(name)
            continue
        if not isinstance(raw, dict):
            unreadable.append(name)
            continue
        raw_had = isinstance(raw.get("run_state"), str) and bool(raw.get("run_state"))
        tranches = raw.get("tranches") or []
        run_id = raw.get("run_id") or name[:-len(".json")]
        out.append(RunEnvelopeSummary(
            run_id=str(run_id),
            run_state=_resolve_run_state(raw.get("run_state"), tranches),
            raw_had_run_state=raw_had,
            capability_id=str(raw.get("capability_id") or ""),
            minted_at=str(raw.get("minted_at") or ""),
            tranche_count=len(tranches) if isinstance(tranches, list) else 0,
        ))
    return RunEnvelopeSurvey(summaries=tuple(out), directory_absent=False,
                             directory_unreadable=False,
                             unreadable_names=tuple(unreadable))


def enumerate_run_envelopes(project_root=".", *, envelope_dir=None):
    """Best-effort survey of every run-envelope record on disk.

    Reads the RAW json per file (not load_run_envelope) so an old-format
    record with no ``run_state`` key is distinguishable (raw_had_run_state).
    Fail-soft: an unreadable/malformed file is skipped, never raised.

    A VIEW over ``survey_run_envelopes``, not a second walk of the directory —
    the summaries this returns and the ones the survey reports are the same
    objects in the same order. What it drops is the survey's account of what
    could NOT be read, which is exactly the distinction its own callers do not
    need and a fail-closed caller must never be handed this shape to guess at.
    """
    return list(survey_run_envelopes(project_root, envelope_dir=envelope_dir).summaries)


def nonfinalized_runs(project_root=".", *, envelope_dir=None):
    """Run summaries whose run_state is not FINALIZED (executing/pending/old-format)."""
    return [s for s in enumerate_run_envelopes(project_root, envelope_dir=envelope_dir)
            if s.run_state != RUN_STATE_FINALIZED]


# ---------------------------------------------------------------------------
# Receipt binding (Task 5, A1/T5 — v0.12.0 Slice 1, design §4; closes F-40's
# consent-fidelity half)
# ---------------------------------------------------------------------------
#
# WHY A SEPARATE ARTIFACT, when the envelope already carries a `consent` field
# whose `approval_bound_to` is checked against `reviewed_set_digest` by
# `is_spendable()`? Because that internal check can only ever compare the
# envelope's OWN fields against EACH OTHER — a single, wholesale, SELF-
# CONSISTENT tamper of the persisted envelope file (rewrite `reviewed_set`,
# recompute `reviewed_set_digest` to match, and rewrite
# `consent.approval_bound_to` to match too) would still satisfy
# `is_spendable()`, because nothing outside that one file is ever consulted.
# The run-consent RECEIPT is minted ONCE, at the same ceremony moment
# (`mint_run_envelope`), into its OWN file — mirroring exactly how
# `acceptance_ceremony` does not trust a descriptor's own fields in isolation
# but cross-checks them against the INDEPENDENTLY-produced
# `operator_acceptance_receipt-v1`. A receipt whose bound
# `reviewed_set_digest` disagrees with the envelope's CURRENT
# `reviewed_set_digest` — because the reviewed set was mutated, reordered
# (order is digest-significant; see `compute_reviewed_set_digest`), or
# re-scanned post-approval — is refused, even if the envelope file alone
# looks perfectly self-consistent.
#
# Disk-authoritative, exactly like the envelope itself (C1): the receipt is
# always re-loaded from its own file by `verify_run_consent_receipt`, never
# trusted from a caller-supplied in-memory value.


def _consent_receipt_path(run_id: str, receipt_dir: Optional[str]) -> str:
    # Stored ALONGSIDE the envelope by default (same directory) so every
    # existing call site that scopes an envelope to a directory (tests, a
    # per-run working directory) automatically scopes its receipt too, with
    # no extra plumbing required.
    directory = receipt_dir if receipt_dir else DEFAULT_ENVELOPE_DIR
    return os.path.join(directory, f"{_safe_run_id(run_id)}.consent_receipt.json")


def load_run_consent_receipt(run_id: str, *, receipt_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Fail-safe load of the persisted run-consent receipt. Returns None on an
    absent / unreadable / malformed file — NEVER raises, never treats a
    malformed receipt as present."""
    if not (isinstance(run_id, str) and run_id):
        return None
    path = _consent_receipt_path(run_id, receipt_dir)
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None


def _mint_run_consent_receipt(
    *, run_id: str, reviewed_set_digest: str, operator_confirmation: str,
    approved_at: str, minted_at: str, receipt_dir: Optional[str] = None,
) -> str:
    """Persist the run-consent receipt atomically. Raises on any write failure
    (the caller — `mint_run_envelope` — treats that as a mint refusal).

    ``approved_at`` is the operator-utterance consent time; ``minted_at`` is
    the DISTINCT machine mint-time audit field (Task D3 / F-80) — the receipt
    carries both so audit can see them without conflating them."""
    receipt = {
        "schema": RUN_CONSENT_RECEIPT_SCHEMA,
        "run_id": run_id,
        "reviewed_set_digest": reviewed_set_digest,
        "operator_confirmation": operator_confirmation,
        "approved_at": approved_at,
        "minted_at": minted_at,
    }
    path = _consent_receipt_path(run_id, receipt_dir)
    _exclusive_write_json(path, receipt)
    return path


def verify_run_consent_receipt(
    envelope: RunEnvelope, *, receipt_dir: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """Verify that an INDEPENDENTLY-persisted run-consent receipt exists for
    ``envelope.run_id`` and binds the operator's approval to EXACTLY
    ``envelope``'s CURRENT ``reviewed_set_digest``. Fail-closed on every
    branch: absent, unreadable, malformed, wrong schema/run_id, an empty
    confirmation, or ANY digest mismatch all refuse — (ok=False, reason).
    ``(True, None)`` only when every check holds."""
    receipt = load_run_consent_receipt(envelope.run_id, receipt_dir=receipt_dir)
    if not isinstance(receipt, dict):
        return False, (
            "no run-consent receipt found for this run — a live run may not "
            "proceed without an independently-persisted record of the "
            "operator's approval bound to the reviewed set")
    if receipt.get("schema") != RUN_CONSENT_RECEIPT_SCHEMA:
        return False, (
            f"run-consent receipt has an unexpected schema "
            f"{receipt.get('schema')!r}; expected {RUN_CONSENT_RECEIPT_SCHEMA!r}")
    if receipt.get("run_id") != envelope.run_id:
        return False, (
            "run-consent receipt run_id does not match this envelope's run_id "
            "— it does not authorize this run")
    bound_digest = receipt.get("reviewed_set_digest")
    if not (isinstance(bound_digest, str) and bound_digest):
        return False, "run-consent receipt carries no non-empty reviewed_set_digest"
    if bound_digest != envelope.reviewed_set_digest:
        return False, (
            f"run-consent receipt is bound to reviewed_set_digest {bound_digest!r}, "
            f"which does not match the envelope's CURRENT reviewed_set_digest "
            f"{envelope.reviewed_set_digest!r} — the reviewed set was mutated, "
            "reordered, or re-scanned since the operator approved it; refusing "
            "rather than acting on a set the operator never actually saw")
    confirmation = receipt.get("operator_confirmation")
    if not (isinstance(confirmation, str) and confirmation.strip()):
        return False, "run-consent receipt carries no non-empty operator_confirmation"
    return True, None


# ---------------------------------------------------------------------------
# Apply-by-id + forced diff-and-reconfirm (Task 5, A1/T5 — v0.12.0 Slice 1,
# design §4; closes F-40's mechanism half)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ReviewedSetDiff:
    """A CONCRETE, id-keyed diff between a FROZEN reviewed set and a fresh
    re-scan — never a full-population diff, however large the population.
    Entries are sorted unit_id tuples for deterministic comparison/testing."""
    added_ids: Tuple[str, ...]
    removed_ids: Tuple[str, ...]
    changed_category_ids: Tuple[str, ...]
    changed_protected_status_ids: Tuple[str, ...]

    def is_divergent(self) -> bool:
        return bool(self.added_ids or self.removed_ids
                    or self.changed_category_ids or self.changed_protected_status_ids)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "added_ids": list(self.added_ids),
            "removed_ids": list(self.removed_ids),
            "changed_category_ids": list(self.changed_category_ids),
            "changed_protected_status_ids": list(self.changed_protected_status_ids),
        }


def diff_reviewed_set_against_rescan(
    frozen_reviewed_set: Any, rescanned_entries: Any,
) -> ReviewedSetDiff:
    """Compute the CONCRETE diff between the FROZEN reviewed_set (the entries
    an approved envelope carries) and a fresh re-scan of the same candidate
    shape (`{unit_id, prestate_digest, intended_mutation, category,
    protected_status}` entries). Used when a re-scan is genuinely unavoidable
    (design §4): never a silent re-scan, never a 15k-line/full-population
    diff — exactly which ids were added, removed, or changed category/
    protected-status. Malformed entries (not a dict, or no `unit_id`) are
    ignored on both sides (they cannot be compared by identity)."""
    def _by_id(entries: Any) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for e in (entries or []):
            if isinstance(e, dict):
                uid = e.get("unit_id")
                if isinstance(uid, str) and uid:
                    out[uid] = e
        return out

    frozen_by_id = _by_id(frozen_reviewed_set)
    rescan_by_id = _by_id(rescanned_entries)
    frozen_ids = set(frozen_by_id)
    rescan_ids = set(rescan_by_id)

    added = tuple(sorted(rescan_ids - frozen_ids))
    removed = tuple(sorted(frozen_ids - rescan_ids))
    common = frozen_ids & rescan_ids
    changed_category = tuple(sorted(
        uid for uid in common
        if frozen_by_id[uid].get("category") != rescan_by_id[uid].get("category")))
    changed_protected = tuple(sorted(
        uid for uid in common
        if frozen_by_id[uid].get("protected_status") != rescan_by_id[uid].get("protected_status")))
    return ReviewedSetDiff(added, removed, changed_category, changed_protected)


def refuse_on_rescan_divergence(
    frozen_reviewed_set: Any, rescanned_entries: Any,
) -> Optional[Result]:
    """If a re-scan is genuinely unavoidable, call this BEFORE proceeding.
    Returns a `Result(status="refused", ...)` carrying the CONCRETE diff when
    the fresh scan diverges from the frozen reviewed set in ANY way (added /
    removed / changed category / changed protected-status) — the caller must
    force a fresh operator reconfirm on that exact diff before continuing,
    NEVER proceed silently. Returns None when the re-scan matches the frozen
    set exactly (nothing to reconfirm)."""
    diff = diff_reviewed_set_against_rescan(frozen_reviewed_set, rescanned_entries)
    if not diff.is_divergent():
        return None
    return Result(
        status="refused",
        detail={
            "reason": (
                "a re-scan of the candidate population diverges from the "
                "reviewed set the operator approved — re-confirm with the "
                "operator on this EXACT diff before proceeding; never a "
                "silent re-scan, never a full-population diff"),
            "gate": "reviewed_set_rescan_divergence",
            "diff": diff.as_dict(),
        })


# ---------------------------------------------------------------------------
# I1 — the SOLE minter of a spendable approved envelope
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MintResult:
    accepted: bool
    reason: Optional[str] = None
    envelope_ref: Optional[str] = None
    envelope: Optional[RunEnvelope] = None
    receipt_ref: Optional[str] = None


def _mint_refuse(reason: str) -> MintResult:
    return MintResult(accepted=False, reason=reason)


def _now_iso_z() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mint_run_envelope(
    *,
    run_id: str,
    capability_id: str,
    op_kind: str,
    contract_hash: str,
    implementation_hash: str,
    reviewed_set: Any,
    population_count: int,
    stratification_summary: Optional[Dict[str, Any]] = None,
    operator_approval_verbatim: str,
    consent_sentence_shown: str,
    approved_at: Optional[str] = None,
    evidence_policy: Optional[Dict[str, Any]] = None,
    envelope_dir: Optional[str] = None,
    sample_percent: float = DEFAULT_SAMPLE_PERCENT,
    floor: int = DEFAULT_KNOB_B_FLOOR,
    reviewed_set_schema: Optional[str] = None,
    operator_approved_review_artifact: Optional[str] = None,
) -> MintResult:
    """Mint an APPROVED, spendable RunEnvelope and persist it atomically — the
    SOLE minter (I1). Fail-safe: any missing / ambiguous / empty input refuses
    and writes nothing spendable.

    The ceiling is computed by Knob B (``bounds.knob_b_ceiling``) from the
    frozen ``population_count`` and the op_kind's contract risk class; the
    ``ledger_window_id`` is DERIVED from the verified identity; the consent is
    bound to the ``reviewed_set_digest``. (The machine-generated consent SENTENCE
    is Task 6 and apply-by-id enforcement is Task 5 — this mints the manifest.)

    ``approved_at`` is REQUIRED (Task D3 / F-80): it is the operator-utterance
    consent timestamp — the moment the operator actually approved — and must
    be supplied by the caller. A missing/empty value refuses; it is never
    defaulted to the machine's mint time. The separate ``minted_at`` field
    (stamped by this function via ``_now_iso_z()``) captures the machine mint
    time as distinct audit metadata.

    Task 8 (A3 / F-48) adds two OPTIONAL, backward-compatible parameters:
    ``reviewed_set_schema`` (default "reviewed_set-v1" — every v0.12.0 caller's
    existing call keeps minting exactly as before) and, for
    ``"reviewed_set-v2"`` only, ``operator_approved_review_artifact`` — the
    EXACT text of the rendered review artifact (``render_review_artifact``) the
    operator approved. See the "reviewed_set schema versioning" section near
    the top of this module for the full v1/v2 + anti-downgrade rationale."""
    for name, val in (("run_id", run_id), ("capability_id", capability_id),
                      ("op_kind", op_kind), ("contract_hash", contract_hash),
                      ("implementation_hash", implementation_hash)):
        if not (isinstance(val, str) and val.strip()):
            return _mint_refuse(f"missing / empty {name}")

    # F-79: a run_id is write-once. Refuse BEFORE anything is minted/written if
    # either the envelope or the consent receipt already exists on disk for
    # this run_id — a reused id (a crash-and-retry, a regenerated loop
    # replaying a prior id) must never clobber a prior run's persisted
    # recovery record. Defense in depth: `_exclusive_write_json` below
    # enforces this again at write time.
    env_path = _envelope_path(run_id, envelope_dir)
    rcpt_path = _consent_receipt_path(run_id, envelope_dir)
    if os.path.exists(env_path) or os.path.exists(rcpt_path):
        return _mint_refuse(
            f"a run envelope or consent receipt already exists for run_id "
            f"{run_id!r} — a run id is write-once; refusing to overwrite a "
            "prior run's recovery record. Use a fresh run id, or the "
            "sanctioned resume path which validates the frozen reviewed set "
            "before continuing.")

    if not (isinstance(reviewed_set, (list, tuple)) and len(reviewed_set) > 0):
        return _mint_refuse(
            "reviewed_set is empty — a spendable envelope needs a frozen "
            "reviewed candidate set")
    if not all(isinstance(e, dict) for e in reviewed_set):
        return _mint_refuse("reviewed_set entries must be mappings")

    # reviewed_set schema resolution + validation (Task 8 / AC-T8b). Resolve
    # FIRST, before anything else touches reviewed_set, so a bad/downgraded
    # schema refuses before any budget/consent work happens.
    schema = (reviewed_set_schema if isinstance(reviewed_set_schema, str)
              and reviewed_set_schema.strip() else REVIEWED_SET_SCHEMA_V1)
    if schema not in _REVIEWED_SET_SCHEMAS:
        return _mint_refuse(f"unrecognized reviewed_set_schema {schema!r}")
    if schema == REVIEWED_SET_SCHEMA_V1 and _looks_v2_shaped(reviewed_set):
        return _mint_refuse(
            "reviewed_set entries carry reviewed_set-v2 fields (reason_shown / "
            "source_snapshot_digest) but reviewed_set_schema was not declared "
            "'reviewed_set-v2' — a triage-driven reviewed set may not downgrade "
            "to v1 to skip v2 validation; pass "
            "reviewed_set_schema='reviewed_set-v2' explicitly")
    if schema == REVIEWED_SET_SCHEMA_V2:
        v2_reason = _validate_reviewed_set_v2(reviewed_set)
        if v2_reason:
            return _mint_refuse(v2_reason)

    # Honest capture: an empty operator "yes" is not consent (mirrors
    # operator_acceptance.record_operator_acceptance).
    if not (isinstance(operator_approval_verbatim, str) and operator_approval_verbatim.strip()):
        return _mint_refuse(
            "operator confirmation is empty — the operator has not confirmed; "
            "nothing minted, nothing spendable")

    # F-80: approved_at (the CONSENT field) must be the real operator-utterance
    # time -- the moment the operator actually approved -- never silently
    # defaulted to the machine's mint time. Refuse rather than fabricate it.
    if not (isinstance(approved_at, str) and approved_at.strip()):
        return _mint_refuse(
            "approved_at (the operator-utterance timestamp) is required — the consent "
            "record must carry the moment the operator actually approved, not the "
            "machine's mint time. Pass the operator-utterance timestamp explicitly.")

    if not (isinstance(population_count, int) and not isinstance(population_count, bool)
            and population_count >= 0):
        return _mint_refuse("population_count must be a non-negative integer")

    contract = get_contract(op_kind)
    if contract is None:
        return _mint_refuse(
            f"op_kind {op_kind!r} has no registered contract — cannot resolve a "
            "recovery tier / ceiling")
    risk_class = contract.risk_class

    granted = knob_b_ceiling(population_count, risk_class,
                             sample_percent=sample_percent, floor=floor)
    if granted <= 0:
        return _mint_refuse(
            f"Knob B ceiling resolved to 0 for population {population_count} — "
            "nothing to authorize")

    ceiling = Ceiling(
        granted_this_approval=granted,
        remaining_budget=granted,
        absolute_cap=absolute_cap_for_risk_class(risk_class),
        recovery_tier=recovery_tier_for_risk_class(risk_class),
    )

    reviewed_set_tuple: Tuple[Dict[str, Any], ...] = tuple(dict(e) for e in reviewed_set)
    reviewed_set_digest = compute_reviewed_set_digest(reviewed_set_tuple)
    # Validated non-empty above -- the CONSENT time is exactly the caller's
    # operator-utterance timestamp, never a machine-minted fallback.
    resolved_approved_at = approved_at
    # Separate machine mint-time audit metadata (Task D3 / F-80) -- distinct
    # from resolved_approved_at, never conflated with it.
    minted_at = _now_iso_z()

    # AC-T8a — the consent-artifact binding (v2 only): recompute the review
    # artifact digest from the FROZEN, schema-validated reviewed_set and
    # compare it to a digest WE compute over the operator-approved text. Never
    # trust a caller-supplied artifact digest as authoritative — there is no
    # parameter here that even accepts one; only the raw approved TEXT, hashed
    # by this function itself.
    review_artifact_digest = ""
    if schema == REVIEWED_SET_SCHEMA_V2:
        if not (isinstance(operator_approved_review_artifact, str)
                and operator_approved_review_artifact.strip()):
            return _mint_refuse(
                "reviewed_set-v2 requires operator_approved_review_artifact — "
                "the operator must approve the rendered review artifact "
                "(render_review_artifact), not merely give a verbatim "
                "confirmation string")
        _, recomputed_artifact_digest = render_review_artifact(reviewed_set_tuple)
        approved_digest = hashlib.sha256(
            operator_approved_review_artifact.encode("utf-8")).hexdigest()
        if recomputed_artifact_digest != approved_digest:
            return _mint_refuse(
                "review artifact digest mismatch: the artifact rendered from "
                "the frozen reviewed_set does not match the artifact the "
                "operator approved — refusing rather than trusting a "
                "caller-supplied digest or acting on an artifact the operator "
                "never actually saw")
        review_artifact_digest = recomputed_artifact_digest

    consent = Consent(
        operator_approval_verbatim=operator_approval_verbatim,
        consent_sentence_shown=consent_sentence_shown if isinstance(consent_sentence_shown, str) else "",
        approved_at=resolved_approved_at,
        approval_bound_to=reviewed_set_digest,
    )

    # Receipt binding (Task 5, design §4): mint the INDEPENDENT run-consent
    # receipt FIRST, bound to this exact reviewed_set_digest, before the
    # envelope itself is persisted. If the receipt cannot be written, refuse
    # outright — nothing spendable is left on disk without an independently
    # verifiable record of the operator's approval (see the "Receipt binding"
    # section above for why this is a SEPARATE artifact from `consent`).
    try:
        receipt_ref = _mint_run_consent_receipt(
            run_id=run_id, reviewed_set_digest=reviewed_set_digest,
            operator_confirmation=operator_approval_verbatim,
            approved_at=resolved_approved_at, minted_at=minted_at,
            receipt_dir=envelope_dir)
    except Exception as e:
        return _mint_refuse(
            f"could not persist the run-consent receipt; nothing minted: {e}")

    env = RunEnvelope(
        run_id=run_id,
        capability_id=capability_id,
        op_kind=op_kind,
        contract_hash=contract_hash,
        implementation_hash=implementation_hash,
        reviewed_set=reviewed_set_tuple,
        reviewed_set_digest=reviewed_set_digest,
        population_count=population_count,
        stratification_summary=dict(stratification_summary or {}),
        ceiling=ceiling,
        consent=consent,
        evidence_policy=dict(evidence_policy or {"predicate_version": None,
                                                 "verification_mode": None}),
        tranches=(),
        stored_ledger_window_id="",  # never trusted; the property derives it
        reviewed_set_schema=schema,
        review_artifact_digest=review_artifact_digest,
        run_state=RUN_STATE_PENDING,
        minted_at=minted_at,
    )

    path = _envelope_path(run_id, envelope_dir)
    try:
        _exclusive_write_json(path, _to_disk_dict(env))
    except Exception as e:
        return _mint_refuse(f"could not persist the run envelope; nothing minted: {e}")

    # Re-load from disk so the returned envelope carries the persisted
    # (derived) ledger_window_id and matches exactly what any consumer will see.
    loaded = load_run_envelope(run_id, envelope_dir=envelope_dir)
    return MintResult(accepted=True, envelope_ref=path, envelope=loaded, receipt_ref=receipt_ref)


# ---------------------------------------------------------------------------
# Tranche recording + the envelope-driven run path
# ---------------------------------------------------------------------------

def append_tranche(env: RunEnvelope, tranche: Tranche, *,
                   envelope_dir: Optional[str] = None) -> RunEnvelope:
    """Append a tranche record to the envelope and persist it atomically.
    Returns the updated envelope.

    D2 review Fix 1 (defense-in-depth): reload the DISK-authoritative
    envelope for ``env.run_id`` first. If it is already FINALIZED, this is
    the one place a tranche actually lands and the WAL is one-way -- do NOT
    advance/revert its state (a stale in-memory ``env`` captured before a
    ``finalize_run`` must never resurrect a closed run back to EXECUTING).
    Fail closed: no write happens, and the unchanged disk-authoritative
    (already-FINALIZED) envelope is returned, matching this function's only
    existing convention for signaling "nothing to append" -- returning a
    RunEnvelope rather than raising."""
    disk_env = load_run_envelope(env.run_id, envelope_dir=envelope_dir)
    if disk_env.run_state == RUN_STATE_FINALIZED:
        return disk_env
    updated = RunEnvelope(
        run_id=env.run_id, capability_id=env.capability_id, op_kind=env.op_kind,
        contract_hash=env.contract_hash, implementation_hash=env.implementation_hash,
        reviewed_set=env.reviewed_set, reviewed_set_digest=env.reviewed_set_digest,
        population_count=env.population_count,
        stratification_summary=env.stratification_summary,
        ceiling=env.ceiling, consent=env.consent,
        evidence_policy=env.evidence_policy,
        tranches=env.tranches + (tranche,),
        stored_ledger_window_id=env.stored_ledger_window_id,
        reviewed_set_schema=env.reviewed_set_schema,
        review_artifact_digest=env.review_artifact_digest,
        # D2: the one place a tranche actually lands is exactly where the
        # run-state WAL advances from PENDING to EXECUTING.
        run_state=RUN_STATE_EXECUTING,
        # D3: carry the machine mint-time audit field forward unchanged.
        minted_at=env.minted_at,
    )
    _atomic_write_json(_envelope_path(env.run_id, envelope_dir), _to_disk_dict(updated))
    return updated


def finalize_run(run_id: str, *, envelope_dir: Optional[str] = None) -> RunEnvelope:
    """Mark a run FINALIZED — the run is done, not resumable as a live run.
    Loads the disk-authoritative envelope (never trusts a passed-in one);
    fail-closed on a non-spendable/absent envelope: nothing durable to
    finalize, so nothing is written and the loaded (non-spendable) envelope is
    returned unchanged. Idempotent: finalizing an already-FINALIZED envelope
    is a no-op write of the same state."""
    env = load_run_envelope(run_id, envelope_dir=envelope_dir)
    if not env.is_spendable():
        return env
    updated = replace(env, run_state=RUN_STATE_FINALIZED)
    _atomic_write_json(_envelope_path(run_id, envelope_dir), _to_disk_dict(updated))
    return updated


@dataclass(frozen=True)
class AbandonResult:
    accepted: bool
    reason: Optional[str] = None
    envelope: Optional[RunEnvelope] = None


def abandon_run(
    run_id: str, *, operator_confirmation: str,
    envelope_dir: Optional[str] = None,
) -> AbandonResult:
    """Terminally close a run the operator has DECIDED to stop, recording that
    decision. Consent WITHDRAWAL: it removes authority and grants none, which
    is what makes it a permitted operator act where an unpause is not.

    Why this exists rather than exposing `finalize_run`. A run that cannot be
    finished previously had no sanctioned close-out at all -- `finalize_run`'s
    only non-test caller sits inside `run_sanctioned_bulk` and is reached only
    on a fully completed run -- and a pre-apply fence can hold an upgrade until
    an open run is finished, over a population that cannot finish it. Exposing
    `finalize_run` was the register's own named remedy and is REFUSED: it would
    record an abandoned run as COMPLETED, making an aborted run
    indistinguishable from a successful one in the ledger. A distinct terminal
    state is the whole point; reusing the completion state would defeat it.

    `operator_confirmation` is REQUIRED and must be non-blank. Abandonment is a
    consent act, and a machine writing an affirmative a human owes is forged
    consent -- so an absent or whitespace-only confirmation REFUSES rather than
    defaulting to a machine-authored one.

    Refuses, without writing anything, when: the confirmation is blank; the
    envelope is absent or unreadable; or the run is already TERMINAL. An
    already-abandoned run is refused rather than silently rewritten, so the
    original decision's recorded time and words are never overwritten by a
    second call. An already-FINALIZED run is refused because it completed --
    there is nothing to abandon.

    Deliberately does NOT require `is_spendable()`. A husk -- a run whose
    approval or budget is gone, so it can neither be spent nor finished -- is
    exactly the thing that needs closing, and requiring spendability would
    leave the unfinishable population with no exit, which is the state this
    function exists to end.

    Disclosed bound, because it is a property of the state and not of this
    function: an OLDER reader that predates `RUN_STATE_ABANDONED` does not
    recognise the value, so `_resolve_run_state` coerces it tranche-aware to
    EXECUTING or PENDING -- both spendable. So abandonment binds for readers
    at or after this release, and a downgrade or a restored pre-abandonment
    envelope copy is outside what it can hold. Mitigating that by also
    clearing consent or zeroing the ceiling was considered and NOT taken: both
    would make an old reader refuse, but both rewrite forensic fields to obtain
    a side effect, and neither was ruled. Recorded rather than silently fixed.
    """
    if not (isinstance(operator_confirmation, str)
            and operator_confirmation.strip()):
        return AbandonResult(
            accepted=False,
            reason="abandoning a run records YOUR decision, so it needs your "
                   "own words -- nothing was changed. Say what you decided and "
                   "run this again.")
    # ABSENT is checked on the PATH, not inferred from the loaded envelope.
    # `load_run_envelope` fails closed to `_empty_envelope`, which carries the
    # requested run_id and run_state FINALIZED -- so an absent run reaching the
    # FINALIZED branch below would be told its run "finished", which is false
    # and is exactly the class of operator-facing claim this cut exists to end.
    path = _envelope_path(run_id, envelope_dir)
    if not os.path.exists(path):
        return AbandonResult(
            accepted=False,
            reason=f"there is no run on record with the id {run_id!r}, so "
                   "there is nothing to close -- nothing was changed.")
    env = load_run_envelope(run_id, envelope_dir=envelope_dir)
    # PRESENT but unreadable is a third fact, and it is distinguished from a
    # genuine completion rather than sharing its sentence: a real FINALIZED
    # envelope always carries consent, while the fail-closed empty sentinel
    # never does. Refusing is correct -- a record we cannot read is a record we
    # must not overwrite.
    if env.consent is None and not env.reviewed_set:
        return AbandonResult(
            accepted=False,
            reason=f"the record for run {run_id!r} is there but cannot be "
                   "read, so it was left exactly as it is. Nothing was "
                   "changed.",
            envelope=env)
    if env.run_state == RUN_STATE_ABANDONED:
        return AbandonResult(
            accepted=False,
            reason=f"run {run_id!r} was already closed as abandoned"
                   + (f" on {env.abandoned_at}" if env.abandoned_at else "")
                   + " -- nothing was changed, and the original decision is "
                     "kept as it was recorded.",
            envelope=env)
    if env.run_state == RUN_STATE_FINALIZED:
        return AbandonResult(
            accepted=False,
            reason=f"run {run_id!r} finished, so it cannot be abandoned -- "
                   "nothing was changed.",
            envelope=env)
    updated = replace(
        env, run_state=RUN_STATE_ABANDONED, abandoned_at=_now_iso_z(),
        abandonment_confirmation=operator_confirmation)
    _atomic_write_json(_envelope_path(run_id, envelope_dir),
                       _to_disk_dict(updated))
    return AbandonResult(accepted=True, envelope=updated)


def resume_run_envelope(
    run_id: str, *, envelope_dir: Optional[str] = None,
) -> Tuple[RunEnvelope, Tuple[str, ...]]:
    """Resume a run by LOADING the existing envelope — NEVER re-minting (D1
    already makes a re-used run_id refuse at mint time; this is the sanctioned
    counterpart: the one-mint-many-tranches model resumes by reading the same
    run_id's disk-authoritative state). Returns ``(envelope, already_applied_
    unit_ids)`` where the second is the sorted, de-duplicated union of every
    persisted tranche's ``applied_unit_ids`` — so a caller resuming a
    killed-mid-run bulk operation knows exactly which units to skip rather
    than re-applying them."""
    env = load_run_envelope(run_id, envelope_dir=envelope_dir)
    applied: List[str] = []
    for t in env.tranches:
        applied.extend(t.applied_unit_ids)
    return env, tuple(sorted(set(applied)))


# Task D4 (F-84): a resume is a FRESH operator decision at the process
# boundary, never an automatic continuation. A background/unattended process
# that resumed a paused run and kept mutating without a fresh operator
# decision is exactly the escaped-consent failure this gate closes.
DEFAULT_RESUME_MAX_AGE_SECONDS = 3600

# D4 review Fix 3 (Minor): the empty-verbatim and empty-approved_at refusals
# are the SAME operator-facing situation ("no fresh confirmation was
# supplied at all") and must say so identically -- a shared constant so the
# two call sites cannot drift apart wording-wise over time.
_NO_FRESH_CONSENT_REASON = (
    "This run cannot resume on its own — resuming a paused run needs a "
    "fresh yes from you, not the earlier approval reused. Ask the operator "
    "to confirm continuing before this run goes further.")


@dataclass(frozen=True)
class ResumeAuthorization:
    """The result of `authorize_resume`. ``authorized`` defaults false-shaped
    (no envelope, no reason) so a caller that forgets to check the flag still
    cannot get at a spendable envelope by accident."""
    authorized: bool
    reason: Optional[str] = None
    envelope: Optional[RunEnvelope] = None
    already_applied_unit_ids: Tuple[str, ...] = ()


def _parse_iso_z(ts: str) -> Optional[datetime]:
    """Parse an ISO-Z timestamp (``YYYY-MM-DDTHH:MM:SSZ``). Returns None on
    any parse failure — the caller treats that as fail-closed (expired)."""
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def authorize_resume(
    run_id: str,
    *,
    fresh_operator_approval_verbatim: str,
    fresh_approved_at: str,
    current_reviewed_set_digest: str,
    current_contract_hash: str,
    current_implementation_hash: str,
    now_iso: Optional[str] = None,
    max_age_seconds: int = DEFAULT_RESUME_MAX_AGE_SECONDS,
    envelope_dir: Optional[str] = None,
) -> ResumeAuthorization:
    """Gate a resume/re-scope at the process boundary (Task D4, F-84), layered
    OVER `resume_run_envelope` (D2). A resume is a FRESH operator decision —
    this REFUSES fail-closed (never a traceback; a plain-language reason with
    a concrete next step) when:

      1. the loaded envelope is not spendable / absent;
      2. the run is already FINALIZED (closed — start a fresh run, do not
         resume);
      3. no fresh operator consent was supplied at all (the F-84 escaped-
         process case: a background/non-interactive resume with nothing but
         the prior state to go on);
      4. the supplied consent REPLAYS the paused run's stored consent event —
         EITHER ``fresh_operator_approval_verbatim`` equals the envelope's
         stored ``consent.operator_approval_verbatim`` OR
         ``fresh_approved_at`` equals the stored ``consent.approved_at`` (or
         either is empty). A genuinely fresh consent event must carry BOTH a
         new verbatim AND a new approved_at — matching on either alone is
         treated as the same earlier approval being echoed back, not a new
         one;
      5. the reviewed-set digest has changed (a re-scope / new-scan needs a
         fresh MINT, not a resume);
      6. the contract or implementation hash has changed (a changed command /
         changed adapter contract version);
      7. the stored consent is older than ``max_age_seconds`` relative to
         ``now_iso`` (expiry).

    Authorizes only when every check passes, carrying the loaded envelope and
    the already-applied unit ids from D2's ``resume_run_envelope`` so the
    caller continues the SAME run under the SAME envelope, applying only the
    not-yet-applied remaining work.

    Enforcement ceiling (disclosed, mirrors ``mint_run_envelope`` /
    ``acceptance_ceremony``): this detects a REPLAYED consent EVENT at the
    operator-approval ceiling -- a caller holding the paused envelope who
    resupplies the stored verbatim and/or the stored timestamp is refused.
    It is NOT a runtime guarantee against a determined, automated caller that
    fabricates a plausible-looking NEW verbatim and NEW timestamp; nothing
    here cryptographically proves a human actually typed the confirmation.
    That residual is carried by the emitted operator guidance and the
    operator-as-approver discipline, the same way ``mint_run_envelope``
    discloses it cannot prove the mint-time "yes" was human-typed either."""
    env, already_applied = resume_run_envelope(run_id, envelope_dir=envelope_dir)

    # D4 review Fix 2 (Important): check the FINALIZED-specific case BEFORE
    # the general is_spendable()/absent check. is_spendable() already returns
    # False for any FINALIZED envelope (D2), so without this ordering the
    # general "not resumable" branch below always wins and the friendlier
    # FINALIZED-specific message is dead code. Guard on `env.consent is not
    # None` to tell a REAL finalized run (mint always sets consent; a
    # finalize_run() call preserves it) apart from the fail-closed EMPTY
    # envelope returned for an absent/fabricated run_id, which ALSO defaults
    # run_state to FINALIZED as its own not-resumable signal
    # (`_empty_envelope`) but carries no consent -- that case must keep
    # getting the "cannot be found" message, not "already finished".
    if env.run_state == RUN_STATE_FINALIZED and env.consent is not None:
        return ResumeAuthorization(
            authorized=False,
            reason="This run has already finished and is closed — it cannot be "
                   "resumed. If more work is needed, start a fresh run.")

    if not env.is_spendable():
        return ResumeAuthorization(
            authorized=False,
            reason="This run cannot be found or is not in a resumable state — "
                   "there is nothing here to continue. Start a fresh run instead.")

    if not (isinstance(fresh_operator_approval_verbatim, str)
            and fresh_operator_approval_verbatim.strip()):
        return ResumeAuthorization(authorized=False, reason=_NO_FRESH_CONSENT_REASON)

    stored_approved_at = env.consent.approved_at if env.consent else ""
    if not (isinstance(fresh_approved_at, str) and fresh_approved_at.strip()):
        return ResumeAuthorization(authorized=False, reason=_NO_FRESH_CONSENT_REASON)

    # D4 review Fix 1 (Critical): refuse a resume consent event that replays
    # EITHER half of the paused run's stored consent -- the verbatim OR the
    # approved_at. Previously only approved_at was compared, so a caller
    # holding the paused envelope could replay the STORED verbatim alongside
    # a genuinely fresh clock timestamp and be authorized (reopening F-84).
    # A truly fresh consent event carries BOTH a new verbatim AND a new
    # approved_at.
    stored_verbatim = env.consent.operator_approval_verbatim if env.consent else ""
    if fresh_operator_approval_verbatim == stored_verbatim:
        return ResumeAuthorization(
            authorized=False,
            reason="This looks like the earlier approval being reused — a "
                   "resume needs a new confirmation from the operator, not "
                   "the same words used to start this run. Ask the operator "
                   "to confirm again, in their own words, before this run "
                   "goes further.")
    if fresh_approved_at == stored_approved_at:
        return ResumeAuthorization(
            authorized=False,
            reason="That confirmation was already used to start this run — it "
                   "cannot be replayed to continue it. Ask the operator to "
                   "confirm again, right now, before this run goes further.")

    if current_reviewed_set_digest != env.reviewed_set_digest:
        return ResumeAuthorization(
            authorized=False,
            reason="What this run would apply has changed since it was paused "
                   "— this is a new scope, not a continuation. Start a fresh "
                   "run so the operator can review and approve the new set.")

    if (current_contract_hash != env.contract_hash
            or current_implementation_hash != env.implementation_hash):
        return ResumeAuthorization(
            authorized=False,
            reason="The command or its underlying version has changed since "
                   "this run was paused — it cannot be resumed as-is. Start a "
                   "fresh run so the operator can review and approve under the "
                   "current version.")

    now_dt = _parse_iso_z(now_iso) if now_iso else datetime.now(timezone.utc)
    stored_dt = _parse_iso_z(stored_approved_at)
    if now_dt is None or stored_dt is None:
        return ResumeAuthorization(
            authorized=False,
            reason="This run's confirmation time could not be verified, so it "
                   "is treated as expired. Ask the operator to confirm again "
                   "before this run goes further.")
    age_seconds = (now_dt - stored_dt).total_seconds()
    if age_seconds > max_age_seconds:
        return ResumeAuthorization(
            authorized=False,
            reason="The confirmation that started this run has expired — too "
                   "much time has passed to resume it automatically. Ask the "
                   "operator to confirm again before this run goes further.")

    return ResumeAuthorization(
        authorized=True, reason=None, envelope=env,
        already_applied_unit_ids=already_applied)


def _tranche_from_result(result: Result) -> Tranche:
    """Build a tranche record from a run_operation Result's verification detail.
    Honest: absent/partial verification records ``applied_not_verified``, never
    ``verified`` (mirrors Task 3's `_verify_applied_units`)."""
    detail = result.detail if isinstance(result.detail, dict) else {}
    verification = detail.get("verification") if isinstance(detail, dict) else None
    if not isinstance(verification, dict):
        return Tranche(applied_unit_ids=(), per_unit_result={},
                       verification_status="applied_not_verified", restore_verified=None)
    per_unit = verification.get("per_unit") if isinstance(verification.get("per_unit"), dict) else {}
    applied_ids = tuple(per_unit.keys())
    verified_count = verification.get("verified_count", 0)
    unverified_count = verification.get("applied_not_verified_count", 0)
    status = "verified" if (unverified_count == 0 and isinstance(verified_count, int)
                            and verified_count > 0) else "applied_not_verified"
    return Tranche(applied_unit_ids=applied_ids, per_unit_result=per_unit,
                   verification_status=status, restore_verified=None)


def _identity_refusal(reason: str, binding: str, **extra: Any) -> Result:
    """One shape for every refusal the identity binding produces: the operator
    sentence, the gate tag, and a MACHINE-READABLE ``binding`` naming which of the
    binding's conditions failed.

    ``binding`` is not decoration. A test that pinned one of these refusals by
    matching a fragment of its prose would pass on ANY refusal whose sentence
    happened to contain that fragment -- including one raised earlier, by a
    different check, for a different reason -- and this branch has already shipped
    three tests that passed while establishing nothing in exactly that way. A
    typed field pins a refusal to the condition that produced it."""
    detail: Dict[str, Any] = {
        "reason": reason,
        "gate": OPERATION_IDENTITY_GATE,
        "binding": binding,
    }
    detail.update(extra)
    return Result(status="refused", detail=detail)


def _with_surface_diagnosis(result: Any, carried: Optional[str]) -> Any:
    """Attach the reason the running capability's declared surface could not be read to
    the ONE refusal that absence causes, and to nothing else.

    WHY IT IS SAFE, and it is safe by construction rather than by care. It reads a Result
    that is ALREADY ``status="refused"`` and returns a Result that is ``status="refused"``.
    It can neither create a refusal nor clear one, so no operation's permit/refuse outcome
    can differ by its presence -- only the sentence the operator reads.

    HOW IT FINDS THE RIGHT ONE. On the gate's own typed condition
    (``write_gate.CONDITION_BOUND_SURFACE_ABSENT``), never by matching a substring of the
    refusal's prose and never by re-deriving the gate's predicate here. The gate decides;
    this reads the decision. A second copy of that predicate is the defect shape this
    package pays for most often.

    The carried sentence REPLACES the gate's generic one rather than being appended to it:
    the generic one's Fix step is addressed to the trusted caller, and an operator handed
    two Fix steps, one of which they cannot perform, has been given a choice they should
    never have been asked to make. The gate's own text is unchanged for every caller that
    resolves its own surface -- it is this run path that knows better, because it is this
    run path that tried and failed to resolve it."""
    if carried is None or result is None:
        return result
    detail = getattr(result, "detail", None)
    if getattr(result, "status", None) != "refused" or not isinstance(detail, dict):
        return result
    from external_write.write_gate import (
        CONDITION_BOUND_SURFACE_ABSENT, REFUSAL_CONDITION_KEY)
    if detail.get(REFUSAL_CONDITION_KEY) != CONDITION_BOUND_SURFACE_ABSENT:
        return result
    enriched = dict(detail)
    enriched["reason"] = f"run refused: {carried}"
    enriched["capability_surface_unavailable"] = carried
    return Result(status="refused", detail=enriched)


def _refuse_unbound_operation(envelope: RunEnvelope, op: Any,
                              project_root: Any) -> Optional[Result]:
    """Bind the approval record's own identity to the operation about to run, or
    return the refusal. ``None`` means the two are bound and the run may continue.

    An approval record names ONE capability and ONE kind of change. Both are inputs
    to the derived window the blast-radius count is kept under, so both are
    tamper-evident ON THE RECORD -- but neither was ever compared against the
    operation the run actually carried out.

    TWO CHECKS, because they close two different holes.

    (1) THE KIND OF CHANGE, against the record reloaded FROM DISK. Everything
    downstream classifies off the operation's own ``op_kind`` -- which contract
    applies, which risk class, whether the write is gated at all -- while the
    budget, the window and the operator's consent sentence all come from the
    record. Without this check an approval given for one kind of change could
    carry out a different, harsher one on the very units the operator reviewed
    (the frozen-set membership check binds WHICH items, never WHAT is done to
    them), and spend the budget granted for the first. The comparison is against
    the DISK record because the caller's in-memory copy is not evidence of
    anything; the disk reload at the top of the run path has already replaced it.

    (2) THE RECORDED CAPABILITY, against what that capability's own module
    DECLARES it does. The write gate selects the descriptor that authorizes a live
    write by capability identity, so a run recorded in a more permissive
    capability's name borrows that capability's acceptance and its limit -- and
    the surface binding does not catch it, because a surface is a plain string on
    the operation that the same code can set to match. An operation carries no
    capability identity of its own, so there is nothing to compare an identity
    against directly; what it does carry is the kind of change, and the recorded
    capability declares which kind of change IT makes. WHICH MODULE ANSWERS IS
    CHOSEN BY THE RECORD ON DISK, never by the operation -- that is what stops
    this being a value compared against itself.

    WHAT (2) DOES NOT ESTABLISH, said plainly: two capabilities that genuinely
    declare the same kind of change are not told apart by it. It binds the record
    to "a capability that makes this kind of change", not to a unique one.

    SCOPE OF (2), and it is a scoping decision rather than an omission. It is
    quantified over the capabilities THIS PROJECT DECLARES. A record naming a
    capability that is not in this project has no declaration to compare against,
    so no comparison is made -- while a capability that IS here and is silent
    about what it does REFUSES, because silence inside the declared set is exactly
    what must not pass. Nothing a live write needs is thereby permitted: the same
    module is where the write gate reads the running capability's declared surface
    from, so the live and live-bounded branches refuse there instead. Refusing
    HERE for a capability that is not in the project would instead fire on every
    preview and every ungated operation -- which consult no identity at all -- for
    want of a value they never read.

    Ordering is part of the contract: this runs BEFORE anything is reserved
    against the run's budget. (The reservation itself is no longer made in this
    module — the one transition that makes it runs in the write gate's tail, which
    this path reaches only after this check has passed. The property is unchanged;
    the site it used to name is not here any more.) Refusing after it would still
    be fail-safe, but it would spend budget on an operation that was never going to
    run."""
    # Deferred, matching every other cross-module reach in this module: the run
    # path stays free of import-order coupling at package load. Deliberately
    # OUTSIDE the try below -- a kernel module that will not import is not "this
    # project has no such capability", and swallowing it there would silently
    # disable the binding.
    from external_write.capability_runner import (
        CapabilityDeclarationError, CapabilityRunnerError,
        declared_capability_op_kind)

    approved_op_kind = getattr(envelope, "op_kind", None)
    capability_id = getattr(envelope, "capability_id", None)
    running_op_kind = getattr(op, "op_kind", None)

    # The record's own identity fields must be POSITIVELY present. `is_spendable`
    # does not require either of them to be non-empty -- it checks that the stored
    # window id equals the derived one, and a blank field derives a perfectly
    # consistent window -- so an empty identity is a shape a spendable record can
    # actually have, and it must refuse rather than compare against nothing.
    if not (isinstance(approved_op_kind, str) and approved_op_kind.strip()):
        return _identity_refusal(
            "run refused: the approval record for this run does not say which "
            "kind of change it covers, so there is nothing to check this "
            "operation against. Fix step: this run needs to be approved again "
            "through the normal approval step, which records the change being "
            "approved. Nothing was changed.",
            "record_op_kind_absent")
    if not (isinstance(capability_id, str) and capability_id.strip()):
        return _identity_refusal(
            "run refused: the approval record for this run does not say which "
            "capability it belongs to, so this operation cannot be checked "
            "against the capability that is running. Fix step: this run needs to "
            "be approved again through the normal approval step, which records "
            "the capability being approved. Nothing was changed.",
            "record_capability_absent")
    if not (isinstance(running_op_kind, str) and running_op_kind.strip()):
        return _identity_refusal(
            "run refused: this operation does not say what kind of change it "
            "makes, so it cannot be matched to what this run was approved for. "
            "Fix step: this capability needs to be rebuilt so that what it "
            "proposes says what it is. Nothing was changed.",
            "operation_op_kind_absent", approved_op_kind=approved_op_kind)

    if running_op_kind != approved_op_kind:
        return _identity_refusal(
            f"run refused: this run was approved for {approved_op_kind!r}, but "
            f"the change being carried out is {running_op_kind!r}. An approval "
            "covers the change the operator was actually shown, not a different "
            "one applied to the same items. Fix step: carry out the change this "
            "approval covers, or go back to the operator for a fresh approval of "
            "the change you mean to make. Nothing was changed.",
            "op_kind_mismatch",
            approved_op_kind=approved_op_kind, running_op_kind=running_op_kind)

    try:
        declared_op_kind = declared_capability_op_kind(project_root, capability_id)
    except CapabilityDeclarationError as exc:
        # The capability IS here and says nothing about what it does. Its own
        # plain-language sentence names the repair, so it is CARRIED rather than
        # replaced by a generic one -- an operator handed a vaguer message than
        # the one already available has been given less to act on for no reason.
        return _identity_refusal(
            f"run refused: {exc}", "capability_declares_no_op_kind",
            capability_id=capability_id, running_op_kind=running_op_kind)
    except CapabilityRunnerError:
        # No capability of that name in this project. Out of the declared set --
        # see the SCOPE paragraph above for why this does not refuse here and what
        # refuses instead on the branches that consult an identity at all.
        return None

    if running_op_kind != declared_op_kind:
        return _identity_refusal(
            f"run refused: this run is recorded as `{capability_id}`'s, but "
            f"`{capability_id}` says it works on {declared_op_kind!r} and this "
            f"change is {running_op_kind!r}. A run is authorized against the "
            "record of the capability that is running, so a run recorded under "
            "one capability may not carry out another's change. Fix step: run "
            f"this change under the capability that declares it, or rebuild "
            f"`{capability_id}` so that what it does matches what it declares. "
            "Nothing was changed.",
            "capability_op_kind_mismatch",
            capability_id=capability_id, declared_op_kind=declared_op_kind,
            running_op_kind=running_op_kind)

    return None


def run_enveloped_operation(
    envelope: RunEnvelope,
    op: Any,
    receipt: Any,
    client: Any,
    *,
    read_only_client: Any = None,
    cap_ledger: Optional[PersistentInvocationLedger] = None,
    descriptor_set: Any = None,
    clock: Any = None,
    target: str = "live",
    envelope_dir: Optional[str] = None,
    ledger_dir: Optional[str] = None,
    receipt_dir: Optional[str] = None,
    project_root: Any = ".",
) -> Tuple[RunEnvelope, Result]:
    """Run one operation UNDER an approved envelope, counting against the
    persistent ledger keyed by the envelope's derived ``ledger_window_id`` and
    recording the per-unit verification into ``tranches[]``.

    C1 — DISK-AUTHORITATIVE: the passed ``envelope`` is NEVER trusted for its
    spendability. Every input ``is_spendable`` checks is caller-computable
    (``reviewed_set_digest``, ``consent.approval_bound_to``, ``ceiling``, and the
    derivable ``ledger_window_id``), so generated loop code could hand-build a
    spendable-LOOKING envelope with a FRESH ``run_id`` to escape an exhausted
    budget. To close that, this reloads the persisted envelope via
    ``load_run_envelope(envelope.run_id)`` and enforces ``is_spendable`` on the
    DISK object — a ``run_id`` never minted to disk loads EMPTY (0 budget) and is
    refused. This mirrors the write gate reading acceptance from disk
    (``load_descriptor_set``) rather than trusting an in-memory flag.

    I-3 — AGGREGATE CEILING: ``ceiling.granted_this_approval`` is read off the
    DISK-authoritative envelope and threaded down as ``run_ceiling``, where the
    gate's ONE reserve transition checks it — together with the capability's
    per-operation limit, against ONE monotone counter in the per-window ledger,
    incrementing once or not at all. This bound is enforced for EVERY op_kind
    regardless of the write gate's per-op gating, because the transition runs at
    the one point every permitted operation passes through: so a reversible bulk
    run, which the gate does not cap, is still bounded. If the reservation would
    exceed the granted budget the run refuses (require re-confirm), applying
    nothing, and the refusal NAMES which of the two ceilings stopped it.

    It used to be reserved HERE, under its own dictionary key, with the per-op
    limit reserved again under another one. Two reservations against one window
    file for one operation is why a single counter could not land until both
    sites became one; the key that separated them was chosen by the operation.

    This also closes the Task 3 carry-forward (broker.py:128): ``read_only_client``
    is THREADED straight into ``run_operation`` so Task 3's ``_verify_applied_units``
    runs a real-surface check on envelope-driven ops. Credential isolation is
    preserved — the read-only client is passed ONLY as ``run_operation``'s
    ``read_only_client`` argument, never as the write ``client``.

    RECEIPT BINDING + APPLY-BY-ID (Task 5, A1/T5 — v0.12.0 Slice 1, design §4;
    closes F-40): two ADDITIONAL fail-closed checks run before anything is
    applied. (1) ``verify_run_consent_receipt`` re-loads an INDEPENDENTLY
    persisted receipt (never the passed envelope's own ``consent`` field) and
    refuses if it is not bound to this envelope's CURRENT
    ``reviewed_set_digest``. (2) every planned effect unit's ``unit_id`` must
    be a member of the envelope's FROZEN ``reviewed_set`` — any id outside it
    (a live re-scan result, a regenerated loop's fresh query, "--all" instead
    of the reviewed subset) refuses with a CONCRETE diff, never silently and
    never a full-population diff.

    IDENTITY BINDING: the envelope names ONE capability and ONE op_kind, and until
    this check existed neither was ever compared against the operation being run --
    so a run could carry out a different kind of change from the one approved, on
    the very units the operator reviewed (the frozen-set membership check binds
    WHICH items, never WHAT is done to them), or run under a more permissive
    capability's record. Both are bound HERE, before anything is reserved against
    the approved budget, so a refusal spends none of it.
    ``_refuse_unbound_operation`` carries the full rationale, the scope of the
    capability half, and what it does NOT establish.

    ``project_root``: where this project's capabilities live. Used for one purpose --
    reading what the capability the envelope's own ``capability_id`` names DECLARES,
    by loading that module and reading its constants off it: the surface it works on
    (which the gate needs, because permission for a live change of this kind -- and
    the per-operation limit that comes with it -- was granted to this capability for
    the outside system it DECLARES it works on, and the operation's own surface is a
    plain caller-supplied string, so an operation naming a different system would
    otherwise be authorized by a grant that was never about that system) and the kind
    of change it makes (which the identity binding above needs). Both values have to come from
    somewhere the code that built the operation does not choose. Defaults to the current
    directory, which is the project root every agent runs from -- the same convention
    the descriptor set and the ledger directory resolve against. A caller that must not
    depend on ambient project state (a test, above all) passes its own.

    Returns ``(updated_envelope, result)``. On any refusal the returned envelope
    is the disk-authoritative one (or the empty envelope), and no tranche is
    appended."""
    # C1: reload and enforce spendability on the DISK object, never the passed one.
    disk_envelope = load_run_envelope(envelope.run_id, envelope_dir=envelope_dir)
    if not disk_envelope.is_spendable():
        return disk_envelope, Result(
            status="refused",
            detail={
                "reason": (
                    "run envelope is not spendable (absent / malformed / "
                    "tampered / no approved budget, or never minted to disk under "
                    "this run_id) — fail-closed; a live run may not proceed "
                    "without a ceremony-minted envelope on disk"),
                "gate": "run_envelope_v1",
            })
    envelope = disk_envelope

    # Receipt binding (Task 5, design §4): the envelope's own internal
    # consistency (is_spendable, just above) is NOT sufficient on its own — a
    # wholesale, self-consistent tamper of the envelope file would still pass
    # it (see the "Receipt binding" section's docstring above). Independently
    # re-load the run-consent receipt and verify it is bound to EXACTLY this
    # envelope's CURRENT reviewed_set_digest. Absent / malformed / mismatched
    # -> refuse before anything is applied.
    receipt_ok, receipt_reason = verify_run_consent_receipt(
        envelope, receipt_dir=receipt_dir if receipt_dir is not None else envelope_dir)
    if not receipt_ok:
        return envelope, Result(
            status="refused",
            detail={"reason": receipt_reason, "gate": "run_envelope_consent_receipt"})

    # THE RECORD'S IDENTITY, BOUND TO THE OPERATION IT IS ABOUT TO RUN. Placed
    # here deliberately: after the DISK reload (so the record being compared is the
    # ceremony-minted one, never the caller's in-memory copy) and BEFORE anything
    # is reserved against the approved budget, so an operation this record never
    # approved spends none of it. The reservation is not made in this module any
    # more — one transition in the write gate's tail makes it, and this path
    # reaches the gate only below this check — so the ordering property is
    # unchanged while the site it used to name is gone. Refusing after the
    # reservation would still be fail-safe, but it would consume budget for an
    # operation that was never going to run. See `_refuse_unbound_operation` for what each half
    # establishes and, just as important, what neither of them does.
    identity_refusal = _refuse_unbound_operation(envelope, op, project_root)
    if identity_refusal is not None:
        return envelope, identity_refusal

    # THE WINDOW'S IDENTITY, as one immutable scope, built here and handed to the
    # ledger — which accepts nothing else, so the record it writes carries the six
    # inputs its window id is derived from rather than the digest alone.
    #
    # A REFUSAL, NOT AN EXCEPTION. Every field of a ceremony-minted envelope is
    # populated, and the operation-identity binding above has already refused a
    # record with a blank capability or op_kind by name. What is left is a
    # hand-assembled record with a blank hash whose stored window id happens to
    # agree; that must not reach a non-technical operator as a traceback, so the
    # scope's own construction refusal is turned into the gate's kind of answer
    # here, BEFORE any budget is reserved.
    # THE CONSTRUCTION ERROR IS NOT INTERPOLATED, deliberately. Its text names the
    # internal identity field that was blank, and every one of the six field names
    # is on the list of internal identifiers that may never appear in
    # operator-facing text — so interpolating it leaked one on EVERY instance of
    # this refusal, along with a class name and a sentence about hash digests, to a
    # reader this project defines as non-technical. Which field it was is a
    # developer's question, answerable from the record on disk; the operator's
    # question is whether this run can be trusted and what to do next.
    try:
        ledger_scope = envelope.ledger_scope
    except ValueError:
        return envelope, Result(
            status="refused",
            detail={
                "reason": (
                    "run refused: this run's approval record does not carry a "
                    "complete description of what it is allowed to spend "
                    "against, so the limit for this run cannot be tracked. "
                    "Nothing was applied and nothing was changed. Fix step: this "
                    "run needs to be approved again from the start, so its "
                    "record is written with every part of that description "
                    "present."),
                "gate": "run_envelope_ledger_scope",
            })
    ledger = cap_ledger if cap_ledger is not None else PersistentInvocationLedger(
        ledger_scope,
        ledger_dir=ledger_dir if ledger_dir is not None else DEFAULT_LEDGER_DIR)

    # Deferred import to avoid any import-order coupling at package load; adapters
    # imports write_gate, this module imports both, and adapters never imports
    # this module — so there is no cycle, but the local import keeps the run path
    # self-evidently side-effect-free at module import time. ``planned_unit_ids``
    # lives in adapters (not here) so the adapter-registry reference stays inside a
    # scanner-exempt module — see its docstring.
    from external_write.adapters import planned_unit_ids, run_operation

    # THE SURFACE THE RUNNING CAPABILITY DECLARES, resolved from the identity on the
    # DISK-authoritative envelope — the same trusted value this function already hands
    # the gate as `capability_id`, used to select the capability's own module and read
    # the surface off it. It is deliberately NOT read off `op`: the whole point is to
    # have a value the code that built the operation did not supply, so that the gate's
    # ledger-key check compares two independently sourced things rather than one value
    # against itself. This function therefore takes no `bound_surface` argument.
    #
    # Resolved best-effort, and the failure arm carries NO value rather than a
    # substitute one: if this capability has no loadable module, or that module
    # declares no surface, `bound_surface` stays None and the gate REFUSES at the one
    # place the value is required — the live-enforcement funnel. It is resolved here
    # rather than made a precondition of the whole function because most operations
    # never reach that funnel (an ungated op_kind, a preview) and refusing those for
    # want of a value they never consult would deny writes that nothing about this
    # check makes unsafe.
    #
    # WHEN IT CANNOT BE RESOLVED, THE REASON IS KEPT rather than discarded. The two
    # sentences `declared_capability_surface` raises name a repair an operator can act on
    # -- "there is no capability called X in this project", and "X does not say which
    # outside system it writes to ... it needs to be rebuilt so that it declares [it]".
    # Throwing them away left the operator reading the gate's own generic sentence, whose
    # Fix step is addressed to the trusted CALLER -- i.e. to code the operator cannot
    # write. The message is carried verbatim, exactly as the identity binding above
    # carries the declares-nothing sentence, and attached below to the one refusal this
    # absence causes.
    #
    # The import is hoisted OUT of the try for the same reason it is in the identity
    # binding: a kernel module that will not import is not "this capability declares no
    # surface", and an unexpected exception PROPAGATES rather than being turned into a
    # missing value. Only the module's own declared refusal type is caught, by name.
    from external_write.capability_runner import (
        CapabilityRunnerError, declared_capability_surface)

    bound_surface: Optional[str] = None
    surface_unavailable_reason: Optional[str] = None
    try:
        bound_surface = declared_capability_surface(project_root, envelope.capability_id)
    except CapabilityRunnerError as exc:
        bound_surface = None
        surface_unavailable_reason = str(exc)

    # NAME THE RUN'S APPROVED CEILING AND SIZE THE REQUEST, so the one transition
    # below the gate can check both limits against one counter. This used to READ
    # "enforce the aggregate Knob B ceiling BEFORE applying" and it used to be where
    # the reservation was made; the reservation moved and the enforcement point with
    # it, so what happens here is resolution, not enforcement. The units are the
    # same planned unit ids `run_operation` will apply.
    ids = planned_unit_ids(op)
    n_units = None if ids is None else len(ids)
    granted = envelope.ceiling.granted_this_approval if envelope.ceiling else 0

    if n_units is None:
        # plan() failed / malformed params: nothing will be applied, so consume
        # none of the approved budget — let run_operation return the clean refusal.
        # The ceiling IS still threaded, and nothing is reserved against it anyway:
        # the authorization step plans before it reaches the gate and turns a plan()
        # failure into the refusal, so the one transition in the gate's tail is
        # never reached on this arm.
        result = run_operation(
            op, receipt, client, target=target, descriptor_set=descriptor_set,
            cap_ledger=ledger, clock=clock, read_only_client=read_only_client,
            capability_id=envelope.capability_id, bound_surface=bound_surface,
            run_ceiling=granted)
        return envelope, _with_surface_diagnosis(result, surface_unavailable_reason)

    # APPLY-BY-ID (Task 5, design §4 — the core F-40 fix): the planned effect
    # units this op will apply must be addressed by their STABLE unit_id, and
    # every one of those ids must be a MEMBER of the FROZEN reviewed_set this
    # envelope was approved against. This is never a live re-scan check on the
    # candidate POPULATION — it is a structural guarantee that the op ACTUALLY
    # being applied cannot touch anything outside what the operator reviewed
    # and approved, however its params were constructed upstream (a regenerated
    # loop, a "--all" re-scan, a reordered/mutated candidate list). Any id
    # planned that is NOT in the frozen reviewed set refuses with a CONCRETE
    # diff (added ids named explicitly) — never silently, never a
    # full-population diff, and never applied.
    frozen_ids = {
        e.get("unit_id") for e in envelope.reviewed_set
        if isinstance(e, dict) and isinstance(e.get("unit_id"), str)
    }
    divergent_ids = sorted(set(ids) - frozen_ids)
    if divergent_ids:
        return envelope, Result(
            status="refused",
            detail={
                "reason": (
                    "run refused: this operation plans to apply "
                    f"{len(divergent_ids)} effect unit(s) whose id is NOT a "
                    "member of the frozen reviewed set this run was approved "
                    "against — apply-by-id requires every applied unit to be "
                    "one the operator actually reviewed; re-confirm with the "
                    "operator on this exact diff before proceeding (never a "
                    "silent re-scan, never applied)."
                ),
                "gate": "run_envelope_apply_by_id",
                "diff": {
                    "added_ids": divergent_ids,
                    "reviewed_set_size": len(frozen_ids),
                    "planned_size": len(ids),
                },
            })

    # THE AGGREGATE RESERVATION IS NOT MADE HERE ANY MORE, and the reason is that
    # it used to be one of TWO reservations for one operation against the same
    # window file. This path reserved the planned units against the run's approved
    # budget; the write gate's live funnel then reserved the SAME units again
    # against the capability's per-operation limit. Two reservations were only
    # tolerable because each used its own dictionary key, and that key was built
    # from `op.surface` -- a plain string on the operation -- so the count a limit
    # was enforced against was selected by whatever built the operation.
    #
    # The key is deleted, so the window holds ONE counter, and one counter
    # incremented twice for one operation charges twice the units against ceilings
    # sized for one: every real operation would refuse. The two sites are therefore
    # ONE transition, and it runs in the gate's tail -- the one place every
    # permitted operation passes through, gated or not. This path's job is to name
    # the ceiling it owns and hand it down: `run_ceiling` is the units this run's
    # operator approval granted, read off the DISK-authoritative envelope reloaded
    # at the top of this function, never off the caller's copy.
    #
    # NOTHING MOVED ABOUT THE ORDER OF REFUSALS. The identity binding and the
    # frozen-reviewed-set check above still refuse BEFORE anything is reserved, so
    # an operation this record never approved still spends none of the budget it
    # was approved for. What changed is that an operation the GATE refuses now also
    # spends none -- previously the aggregate reservation had already been
    # committed by the time the gate looked. That is the honest direction for a
    # count whose name is `reserved_units`, and it is not a weakening: a refused
    # operation applies nothing.

    # `capability_id` is read off `envelope`, which the disk-authoritative reload at
    # the top of this function already replaced with the on-disk object — so the
    # identity the gate selects a descriptor with comes from the ceremony-minted
    # envelope on disk, not from the caller's in-memory copy, and never from `op`.
    result = run_operation(
        op, receipt, client, target=target, descriptor_set=descriptor_set,
        cap_ledger=ledger, clock=clock, read_only_client=read_only_client,
        capability_id=envelope.capability_id, bound_surface=bound_surface,
        run_ceiling=granted)

    # A refused/needs-choice op applied nothing — record no tranche. A refusal
    # raised BY THE ADAPTER, after the gate permitted and the one transition
    # reserved, leaves the reservation standing: over-counting on a later failure
    # is the SAFE direction for a limit, and the field is named `reserved_units`
    # rather than `applied` precisely so the count does not claim otherwise. A
    # refusal from the GATE reserves nothing at all.
    if result.status != "written":
        return envelope, _with_surface_diagnosis(result, surface_unavailable_reason)

    tranche = _tranche_from_result(result)
    updated = append_tranche(envelope, tranche, envelope_dir=envelope_dir)
    return updated, result


# ---------------------------------------------------------------------------
# Task D5 (F-81): honest recoverability reporting from durable records
# ---------------------------------------------------------------------------

def _envelope_is_durable(env: RunEnvelope) -> bool:
    """True iff ``env`` is a genuinely minted, on-disk envelope — never the
    fail-closed EMPTY sentinel ``load_run_envelope`` returns for an absent /
    malformed / never-minted ``run_id`` (``_empty_envelope``: no reviewed_set,
    no consent). Deliberately does NOT check ``is_spendable()`` / ``run_state``
    — a FINALIZED run's durable records are still reportable (recoverability
    must not gate on the WAL lifecycle state; only on whether the ceremony
    actually happened and left durable records on disk)."""
    if not env.reviewed_set:
        return False
    if env.reviewed_set_digest != compute_reviewed_set_digest(env.reviewed_set):
        return False
    if env.consent is None:
        return False
    if not env.stored_ledger_window_id or env.stored_ledger_window_id != env.ledger_window_id:
        return False
    return True


def report_run_recoverability(
    run_id: str,
    *,
    candidate_unit_ids: Optional[Sequence[str]] = None,
    envelope_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Report, from DURABLE records ONLY, which ids from a run are recoverable
    BY THE SYSTEM (F-81 — the estate overstated recoverability: it implied
    applied messages were recoverable when 225 had no surviving recovery
    manifest). READ-ONLY: writes, mutates, and mints nothing.

    An id is ``RECOVERABLE_BY_SYSTEM`` iff ALL of:
      (a) it is a member of the DURABLE frozen ``reviewed_set`` for a run
          whose envelope is genuinely on disk (``_envelope_is_durable``) —
          this is the id's recovery basis, the persisted ``prestate_digest``;
      (b) it has a durable applied-tranche entry (appears in some
          ``tranches[].applied_unit_ids``);
      (c) the op is REVERSIBLE — the envelope's ``ceiling.recovery_tier`` is
          ``"reversible"`` (restore-from-prestate is possible; an
          irreversible-tier op's prestate is not a sufficient restore basis).
    An id missing ANY of (a)/(b)/(c) is ``NOT_RECOVERABLE_BY_SYSTEM`` — never
    sampled-around, never assumed. A non-durable / absent envelope reports
    every queried id not-recoverable (fail-closed).

    Recoverability and verification are kept as SEPARATE axes (they are not
    conflated here): this never gates on ``Tranche.verification_status`` — an
    applied-but-``applied_not_verified`` unit (the estate's real evidence
    shape: Gmail Trash + prestate, verified or not) is still reported
    recoverable when (a)-(c) hold, otherwise honest recoverability reporting
    would falsely report zero recoverable for a fully-recoverable run.

    Every id in the query set (``candidate_unit_ids`` if given, else the
    union of reviewed and applied ids) gets an explicit claim in ``per_id``.

    ``counts`` — INTERNAL CONSISTENCY (D5 review Fix 1): every count in
    ``{reviewed, applied, recoverable_by_system, not_recoverable_by_system,
    verified, applied_not_verified}`` is computed over the SAME set — the
    QUERY set (``per_id``'s keys), never a mix of the whole envelope and the
    query. This guarantees ``recoverable_by_system + not_recoverable_by_system
    == len(per_id)`` (the number of candidate ids actually classified) for
    ANY ``candidate_unit_ids``, including a PARTIAL one over a larger
    reviewed/applied set. The whole-envelope figures are still reported as
    useful run-level context, but under the visibly-DISTINCT names
    ``reviewed_total`` / ``applied_total`` — so a consumer can never assume
    the query-scoped and whole-envelope families sum together. When
    ``candidate_unit_ids`` is ``None``, the query set IS the whole reviewed
    union applied set, so ``reviewed``/``applied`` and
    ``reviewed_total``/``applied_total`` naturally coincide.
    """
    env = load_run_envelope(run_id, envelope_dir=envelope_dir)

    reviewed_ids = {
        e.get("unit_id") for e in env.reviewed_set
        if isinstance(e, dict) and isinstance(e.get("unit_id"), str)
    }
    applied_ids: set = set()
    verified_ids: set = set()
    for t in env.tranches:
        applied_ids.update(t.applied_unit_ids)
        if t.verification_status == "verified":
            verified_ids.update(t.applied_unit_ids)

    is_reversible = (
        _envelope_is_durable(env)
        and env.ceiling is not None
        and env.ceiling.recovery_tier == "reversible"
    )
    recoverable_ids = (applied_ids & reviewed_ids) if is_reversible else set()

    query_ids = (
        list(candidate_unit_ids) if candidate_unit_ids is not None
        else sorted(reviewed_ids | applied_ids)
    )

    per_id: Dict[str, str] = {}
    verified_by_id: Dict[str, bool] = {}
    for uid in query_ids:
        per_id[uid] = (RECOVERABLE_BY_SYSTEM if uid in recoverable_ids
                       else NOT_RECOVERABLE_BY_SYSTEM)
        verified_by_id[uid] = uid in verified_ids

    recoverable_count = sum(1 for v in per_id.values() if v == RECOVERABLE_BY_SYSTEM)
    # D5 review Fix 1: `reviewed`/`applied` are scoped to the SAME query set
    # (per_id's keys — de-duplicated) as the recoverable/not_recoverable and
    # verified/applied_not_verified families below, so every count in this
    # object is internally consistent for ANY candidate_unit_ids, including a
    # PARTIAL one over a larger reviewed/applied set.
    queried_ids = per_id.keys()
    reviewed_in_query = sum(1 for uid in queried_ids if uid in reviewed_ids)
    applied_in_query = sum(1 for uid in queried_ids if uid in applied_ids)
    return {
        "run_id": run_id,
        "run_state": env.run_state,
        "counts": {
            "reviewed": reviewed_in_query,
            "applied": applied_in_query,
            # Whole-envelope figures, kept as run-level context under
            # visibly-distinct names — never summed with the query-scoped
            # family above by any consumer.
            "reviewed_total": len(reviewed_ids),
            "applied_total": len(applied_ids),
            "recoverable_by_system": recoverable_count,
            "not_recoverable_by_system": len(per_id) - recoverable_count,
            # Verification is a SEPARATE axis from recoverability (Controller
            # Q2) — reported alongside, never used to gate the counts above.
            "verified": sum(1 for v in verified_by_id.values() if v),
            "applied_not_verified": sum(
                1 for uid, v in verified_by_id.items() if not v and uid in applied_ids),
        },
        "per_id": per_id,
        "verified_by_id": verified_by_id,
    }


# ---------------------------------------------------------------------------
# Task D6a (Cut 1.1 Cluster D — F-79/F-80): the sanctioned bulk-run helper.
# ---------------------------------------------------------------------------
# Root cause: the estate hand-rolled a per-batch loop that RE-MINTED a fresh
# envelope per batch (``run_id = inbox-bulk-<date>-<N>``, N restarting at 1
# each invocation) -- 225 first-pass manifests were overwritten (F-79) and one
# "yes go ahead" was fabricated into 11 per-batch consent receipts with
# machine-paced ``approved_at`` (F-80). The wizard emitted only LOW-LEVEL
# primitives (mint-once + single-op run) and nothing sanctioned for a MULTI-
# CHUNK bulk run, so a naive agent invented the broken loop.
#
# ``run_sanctioned_bulk`` closes that hole by OWNING the mint: it is the ONE
# thing an agent calls for a whole bulk run. Internally it mints EXACTLY ONCE
# (never re-derives ``run_id``, never mints per chunk), loops
# ``run_enveloped_operation`` per chunk under that ONE run_id (each call
# appends one tranche against the frozen ``reviewed_set``), and calls
# ``finalize_run`` only once every chunk has written. A resumed run is loaded
# by the SAME recorded ``run_id`` -- never re-minted -- and gated by
# ``authorize_resume`` (D4) so a resume requires a genuinely FRESH operator
# consent, never an automatic continuation.
#
# ONE run-level consent, N mechanical per-chunk receipts (Decision 2): the
# single operator consent for the whole run is the envelope + its
# ``run_consent_receipt-v1``, minted ONCE by this helper via
# ``mint_run_envelope``. ``run_enveloped_operation``'s ``receipt`` argument is
# a DISTINCT, non-consent artifact -- ``write_authorization.validate_receipt`` requires
# ``receipt["approved_operation_digest"] == op.digest()`` for the EXACT op,
# and every chunk is a distinct ``Operation`` (distinct digest), so this
# write-gate receipt is necessarily per-chunk. ``_op_receipt`` below issues it
# INTERNALLY -- a bare ``{approved_operation_digest, expires_at}`` mirroring
# the reference tests' ``_receipt(op)`` / the broker's self-issued receipt --
# it NEVER carries an ``operator_confirmation`` field, so it can never be
# mistaken for (or degrade into) a consent record. There is exactly one
# consent artifact per run; the op-receipts are mechanical plumbing.

DEFAULT_BULK_CHUNK_SIZE = 25  # arbitrary batch size; configurable -- NEVER a run_id component.

# TTL for the internally self-issued, per-chunk write-gate receipt (Decision 2)
# -- mirrors the reference tests' ``_receipt(op)`` / the broker's self-issued
# receipt shape.
_OP_RECEIPT_TTL_SECONDS = 900


def new_bulk_run_id(run_label: str) -> str:
    """A run-scoped-UNIQUE id for a FRESH bulk run:
    ``f'{_safe_run_id(run_label)}-{uuid4().hex[:12]}'``. Derived ONCE inside
    ``run_sanctioned_bulk`` on a fresh run; the helper RETURNS it in the
    summary so the caller can record it durably and pass it back verbatim as
    ``resume_run_id``. Never re-derived on resume, and never a per-chunk
    counter -- a restart-at-1 counter is exactly the F-79 anti-pattern
    (``run_id = inbox-bulk-<date>-<N>``, N restarting at 1 each invocation)."""
    return f"{_safe_run_id(run_label)}-{uuid4().hex[:12]}"


def _op_receipt(op: Any) -> Dict[str, Any]:
    """Self-issue the per-chunk write-gate receipt (Decision 2). This is a
    MECHANICAL integrity binding to the exact ``Operation`` being applied --
    ``write_authorization.validate_receipt`` requires ``approved_operation_digest ==
    op.digest()``, and each chunk is a distinct Operation (distinct
    ``canonical_repr()`` -> distinct digest), so it cannot be one shared value
    across chunks. It carries NO ``operator_confirmation`` field and is NOT a
    consent artifact -- the run's single consent artifact is the run-level
    ``run_consent_receipt`` minted once by ``mint_run_envelope``. Mirrors the
    reference tests' ``_receipt(op)`` / the broker's own self-issued receipt
    shape exactly."""
    expires_at = (datetime.now(timezone.utc)
                  + timedelta(seconds=_OP_RECEIPT_TTL_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"approved_operation_digest": op.digest(), "expires_at": expires_at}


def _chunked(ids: Sequence[str], size: int) -> List[Tuple[str, ...]]:
    """Split ``ids`` into fixed-size chunks (the last may be smaller). The
    chunk INDEX here is a tranche ordinal only -- it is never part of the
    run_id (the F-79 fix lives in ``new_bulk_run_id``, not here)."""
    n = size if isinstance(size, int) and size > 0 else DEFAULT_BULK_CHUNK_SIZE
    return [tuple(ids[i:i + n]) for i in range(0, len(ids), n)]


@dataclass(frozen=True)
class BulkRunSummary:
    """The outcome of one ``run_sanctioned_bulk`` call (fresh or resume)."""
    run_id: str
    completed: bool                       # True iff every planned id applied AND run finalized
    finalized: bool
    applied_unit_ids: Tuple[str, ...]
    skipped_already_applied: Tuple[str, ...]
    refused: bool
    refusal_reason: Optional[str] = None   # plain-language; from mint/authorize_resume/chunk refusal
    recoverability: Dict[str, Any] = None  # report_run_recoverability(run_id) output
    per_chunk_status: Tuple[str, ...] = ()  # one Result.status per chunk attempted

    def __post_init__(self):
        if self.recoverability is None:
            object.__setattr__(self, "recoverability", {})


def _bulk_refusal(
    run_id: str, reason: str, *, envelope_dir: Optional[str],
    already_applied: Tuple[str, ...] = (), applied: Tuple[str, ...] = (),
    per_chunk_status: Tuple[str, ...] = (),
) -> BulkRunSummary:
    """Build a refused ``BulkRunSummary``, always attaching recoverability
    (Control-flow step 6: every return path attaches
    ``report_run_recoverability``, even a refusal that minted nothing)."""
    recoverability = (
        report_run_recoverability(run_id, envelope_dir=envelope_dir) if run_id else {})
    return BulkRunSummary(
        run_id=run_id, completed=False, finalized=False,
        applied_unit_ids=applied, skipped_already_applied=already_applied,
        refused=True, refusal_reason=reason, recoverability=recoverability,
        per_chunk_status=per_chunk_status)


def run_sanctioned_bulk(
    *,
    # ---- op-shape + execution (shared by fresh + resume) ----
    op_builder: Callable[[Tuple[str, ...]], Any],
    client: Any = None,
    read_only_client: Any = None,
    chunk_size: int = DEFAULT_BULK_CHUNK_SIZE,
    envelope_dir: Optional[str] = None,
    ledger_dir: Optional[str] = None,
    receipt_dir: Optional[str] = None,
    # ---- FRESH run (resume_run_id is None): the helper MINTS ONCE with these ----
    run_label: Optional[str] = None,
    capability_id: Optional[str] = None,
    op_kind: Optional[str] = None,
    contract_hash: Optional[str] = None,
    implementation_hash: Optional[str] = None,
    reviewed_set: Optional[Any] = None,
    stratification_summary: Optional[Dict[str, Any]] = None,
    operator_approval_verbatim: Optional[str] = None,
    consent_sentence_shown: Optional[str] = None,
    approved_at: Optional[str] = None,
    reviewed_set_schema: Optional[str] = None,
    operator_approved_review_artifact: Optional[str] = None,
    # ---- RESUME (resume_run_id given): the helper does NOT mint; authorize_resume gates ----
    resume_run_id: Optional[str] = None,
    fresh_operator_approval_verbatim: Optional[str] = None,
    fresh_approved_at: Optional[str] = None,
    now_iso: Optional[str] = None,
    project_root: Any = ".",
) -> BulkRunSummary:
    """The sanctioned bulk-run entry point (Task D6a): one call = one mint =
    one run_id = one run-level consent = many tranches. Never call
    ``mint_run_envelope`` yourself for a bulk run and never hand-roll a
    per-batch loop -- this is the one right thing to call instead (see the
    module docstring above for the full F-79/F-80 rationale).

    FRESH run (``resume_run_id`` is None): validates the mint inputs are
    present -- fail-closed refusal (nothing minted, nothing written) if
    ``approved_at`` / the verbatim / ``reviewed_set`` / any identity field is
    missing. ``approved_at`` is never defaulted to a machine time (F-80).
    Derives ``run_id`` via ``new_bulk_run_id(run_label)`` ONCE and mints ONCE.

    RESUME (``resume_run_id`` given): loads the existing envelope by that
    EXACT id (never re-derives, never re-mints). A genuinely FINALIZED run is
    an idempotent no-op (no writes, no consent needed). Otherwise
    ``authorize_resume`` (D4) must authorize a FRESH operator consent before
    continuing -- a stale / replayed / re-scoped / expired consent refuses.

    Both paths then loop ``run_enveloped_operation`` per chunk of the
    envelope's own frozen ``reviewed_set`` (minus anything already applied),
    self-issuing the per-chunk write-gate receipt via ``_op_receipt`` (never a
    consent artifact -- Decision 2). Any chunk that does not come back
    ``"written"`` STOPS the run without finalizing (it stays resumable); only
    once every chunk has written does this call ``finalize_run``. Every
    return path -- refused or completed -- attaches
    ``report_run_recoverability`` to the summary."""
    if resume_run_id is None:
        # FRESH run: validate every mint input is present BEFORE deriving a
        # run_id or minting anything (fail-closed; nothing minted, nothing
        # written on any of these refusals).
        for name, val in (
            ("run_label", run_label), ("capability_id", capability_id),
            ("op_kind", op_kind), ("contract_hash", contract_hash),
            ("implementation_hash", implementation_hash),
            ("operator_approval_verbatim", operator_approval_verbatim),
            ("consent_sentence_shown", consent_sentence_shown),
        ):
            if not (isinstance(val, str) and val.strip()):
                return _bulk_refusal(
                    "", f"missing / empty {name} -- a fresh bulk run needs this "
                    "to mint its run envelope", envelope_dir=envelope_dir)
        if not (isinstance(reviewed_set, (list, tuple)) and len(reviewed_set) > 0):
            return _bulk_refusal(
                "", "reviewed_set is empty -- a bulk run needs a frozen "
                "reviewed candidate set to apply", envelope_dir=envelope_dir)
        # F-80: approved_at is the REAL operator-utterance time -- never
        # defaulted to the machine's mint time. mint_run_envelope enforces
        # this too, but checking here means a fresh run refuses BEFORE a
        # run_id is even derived.
        if not (isinstance(approved_at, str) and approved_at.strip()):
            return _bulk_refusal(
                "", "approved_at (the operator-utterance timestamp) is "
                "required -- the moment the operator actually approved this "
                "run, never a machine time.", envelope_dir=envelope_dir)

        run_id = new_bulk_run_id(run_label)
        mint = mint_run_envelope(
            run_id=run_id, capability_id=capability_id, op_kind=op_kind,
            contract_hash=contract_hash, implementation_hash=implementation_hash,
            reviewed_set=reviewed_set, population_count=len(reviewed_set),
            stratification_summary=stratification_summary,
            operator_approval_verbatim=operator_approval_verbatim,
            consent_sentence_shown=consent_sentence_shown, approved_at=approved_at,
            envelope_dir=envelope_dir, reviewed_set_schema=reviewed_set_schema,
            operator_approved_review_artifact=operator_approved_review_artifact)
        if not mint.accepted:
            return _bulk_refusal(run_id, mint.reason or "mint refused", envelope_dir=envelope_dir)
        env = mint.envelope
        already_applied: Tuple[str, ...] = ()
    else:
        # RESUME: load by the EXACT recorded run_id -- never re-derive, never re-mint.
        run_id = resume_run_id
        env, already_applied = resume_run_envelope(run_id, envelope_dir=envelope_dir)
        # A genuinely FINALIZED run (real consent on record) is an idempotent
        # no-op: no writes, no fresh consent required. Guard on `env.consent
        # is not None` so an ABSENT/never-minted run_id (which also defaults
        # run_state to FINALIZED as its own fail-closed sentinel) is NOT
        # mistaken for a completed run -- it falls through to
        # authorize_resume, which reports "cannot be found".
        if env.run_state == RUN_STATE_FINALIZED and env.consent is not None:
            return BulkRunSummary(
                run_id=run_id, completed=True, finalized=True,
                applied_unit_ids=(), skipped_already_applied=already_applied,
                refused=False, refusal_reason=None,
                recoverability=report_run_recoverability(run_id, envelope_dir=envelope_dir),
                per_chunk_status=())
        auth = authorize_resume(
            run_id,
            fresh_operator_approval_verbatim=fresh_operator_approval_verbatim or "",
            fresh_approved_at=fresh_approved_at or "",
            current_reviewed_set_digest=env.reviewed_set_digest,
            current_contract_hash=env.contract_hash,
            current_implementation_hash=env.implementation_hash,
            now_iso=now_iso, envelope_dir=envelope_dir)
        if not auth.authorized:
            return _bulk_refusal(
                run_id, auth.reason or "resume refused",
                envelope_dir=envelope_dir, already_applied=already_applied)
        env = auth.envelope
        already_applied = auth.already_applied_unit_ids

    # Loop (both paths): apply the envelope's OWN frozen reviewed_set, minus
    # anything already applied, in chunks under this ONE run_id.
    planned_ids = tuple(
        e.get("unit_id") for e in env.reviewed_set
        if isinstance(e, dict) and isinstance(e.get("unit_id"), str)
        and e.get("unit_id") not in already_applied)
    chunks = _chunked(planned_ids, chunk_size)

    # D6a review Fix 2: `applied_unit_ids` is read back from the envelope's
    # OWN durable tranche records (ground truth) rather than assumed from the
    # requested `chunk_ids` -- consistent with D5's "durable-records-only"
    # principle. `start_tranche_count` marks where THIS call's tranches begin
    # (0 for a fresh mint; len(already-persisted tranches) on a resume), so
    # only tranches appended during this invocation are counted -- never a
    # prior call's or a resumed run's already-applied tranches.
    start_tranche_count = len(env.tranches)

    def _applied_since_start(from_env: RunEnvelope) -> Tuple[str, ...]:
        return tuple(
            uid for t in from_env.tranches[start_tranche_count:]
            for uid in t.applied_unit_ids)

    per_chunk_status: List[str] = []
    for chunk_ids in chunks:
        op = op_builder(chunk_ids)
        receipt = _op_receipt(op)
        env, result = run_enveloped_operation(
            env, op, receipt, client, read_only_client=read_only_client,
            envelope_dir=envelope_dir, ledger_dir=ledger_dir, receipt_dir=receipt_dir,
            project_root=project_root)
        per_chunk_status.append(result.status)
        if result.status != "written":
            # STOP without finalizing -- the run stays resumable.
            reason = (result.detail.get("reason") if isinstance(result.detail, dict) else None)
            return _bulk_refusal(
                run_id, reason or f"a chunk was refused (status={result.status!r})",
                envelope_dir=envelope_dir, already_applied=already_applied,
                applied=_applied_since_start(env), per_chunk_status=tuple(per_chunk_status))

    finalized_env = finalize_run(run_id, envelope_dir=envelope_dir)
    # D6a review Fix 1: `completed` is DERIVED from the ACTUAL finalized state
    # -- never hardcoded True here. `finalize_run` returns a NON-finalized
    # envelope when the loaded envelope turns out non-spendable, and a
    # hardcoded True would then report `completed=True, finalized=False` -- a
    # self-contradiction on this honesty-critical summary.
    is_finalized = finalized_env.run_state == RUN_STATE_FINALIZED
    return BulkRunSummary(
        run_id=run_id, completed=is_finalized,
        finalized=is_finalized,
        applied_unit_ids=_applied_since_start(finalized_env),
        skipped_already_applied=already_applied,
        refused=False, refusal_reason=None,
        recoverability=report_run_recoverability(run_id, envelope_dir=envelope_dir),
        per_chunk_status=tuple(per_chunk_status))
