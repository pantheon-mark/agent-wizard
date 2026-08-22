"""Tests for the RunEnvelope primitive (Task 4, A1 — v0.12.0 Slice 1, design
§0) + the envelope-driven run path that threads the read-only client and
records per-unit verification into ``tranches[]``.

Invariants under test:
  * I1 SOLE-MINTER — an approved RunEnvelope with spendable budget may be
    minted ONLY by ``mint_run_envelope`` (the consent-ceremony entry point),
    receipt-bound. A caller-chosen / fabricated ``run_id`` yields an EMPTY
    envelope (0 budget, no frozen reviewed set) -> fail-closed. A fabricated
    on-disk envelope (wrong reviewed_set_digest, tampered ledger_window_id, or
    absent operator consent) is NOT spendable. ``ledger_window_id`` is DERIVED
    from verified identity, never a trusted stored field.
  * Fail-closed load — absent / unreadable / malformed envelope file loads as
    the empty envelope (0 budget), never as a permissive one.
  * Run-path wiring (closes the Task 3 carry-forward at broker.py:128 — a run
    path that calls run_operation WITHOUT a read-only client): the enveloped
    run threads ``read_only_client`` into ``run_operation`` and records the
    per-unit verification result into ``RunEnvelope.tranches[]``, keeping
    credential isolation intact.

Anti-overfit (Global Constraint #3): exercised on ≥2 divergent op_kinds — a
field/spreadsheet op AND the gmail.message.trash op_kind.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

import hashlib
import json
import os
import sys
import dataclasses
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import contracts as contracts_mod  # noqa: E402
from external_write import run_envelope  # noqa: E402
from external_write import write_gate as write_gate_mod  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    CONDITION_BOUND_SURFACE_ABSENT,
    CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
    REFUSAL_CONDITION_KEY,
)
from external_write.consent_narration import (  # noqa: E402
    FORBIDDEN_INTERNAL_TERMS,
)
from external_write.contracts import OperationContract  # noqa: E402
from external_write.operations import Operation, EffectUnit, Result  # noqa: E402
from external_write.adapter_registry import (  # noqa: E402
    register_adapter, unregister_adapter,
)
from external_write.read_facade import (  # noqa: E402
    ReadFacade, register_read_facade, unregister_read_facade,
)
from external_write.run_envelope import (  # noqa: E402
    Ceiling,
    Consent,
    RunEnvelope,
    Tranche,
    REVIEWED_SET_SCHEMA_V1,
    REVIEWED_SET_SCHEMA_V2,
    RUN_STATE_PENDING,
    RUN_STATE_EXECUTING,
    RUN_STATE_FINALIZED,
    RUN_STATE_ABANDONED,
    RECOVERABLE_BY_SYSTEM,
    NOT_RECOVERABLE_BY_SYSTEM,
    ResumeAuthorization,
    abandon_run,
    append_tranche,
    authorize_resume,
    compute_reviewed_set_digest,
    derive_ledger_window_id,
    finalize_run,
    load_run_consent_receipt,
    load_run_envelope,
    mint_run_envelope,
    render_review_artifact,
    report_run_recoverability,
    resume_run_envelope,
    run_enveloped_operation,
    # D6a — the sanctioned bulk-run helper (F-79/F-80).
    BulkRunSummary,
    new_bulk_run_id,
    run_sanctioned_bulk,
    _op_receipt,
)


def _receipt(op):
    digest = hashlib.sha256(op.canonical_repr().encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=900)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    return {"approved_operation_digest": digest, "expires_at": expires_at}


def _reviewed_set(n=3, prefix="row"):
    return [
        {"unit_id": f"{prefix}{i}", "prestate_digest": f"d{i}",
         "intended_mutation": {"value": "Complete"},
         "category": "status_change", "protected_status": False}
        for i in range(n)
    ]


# A reversible field op_kind so mint computes a real (reversible-tier) ceiling.
FIELD_OP = "_env_field_probe"
GMAIL_OP = "gmail.message.trash"


def _register_field_contract():
    contracts_mod.OPERATION_CONTRACTS[FIELD_OP] = OperationContract(
        op_kind=FIELD_OP, writes=("Status",), produces=(), dependency_set=(),
        verifier_set=(), introduces_persistent_binding=False,
        risk_class="reversible_external", read_only_scope="fixture.readonly")


def _unregister_field_contract():
    contracts_mod.OPERATION_CONTRACTS.pop(FIELD_OP, None)


# ===========================================================================
# Minting + serialization round-trip
# ===========================================================================

class TestMintAndLoad(unittest.TestCase):

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def _mint(self, d, run_id="run-1", population=15000, op_kind=FIELD_OP):
        return mint_run_envelope(
            run_id=run_id, capability_id="cap:test", op_kind=op_kind,
            contract_hash="ch-abc", implementation_hash="ih-abc",
            reviewed_set=_reviewed_set(3), population_count=population,
            stratification_summary={"status_change": 3},
            operator_approval_verbatim="yes, apply these three changes",
            consent_sentence_shown="Apply 3 reversible status changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d)

    def test_mint_produces_spendable_envelope_with_budget(self):
        with tempfile.TemporaryDirectory() as d:
            res = self._mint(d)
            self.assertTrue(res.accepted, res.reason)
            env = res.envelope
            self.assertTrue(env.is_spendable())
            self.assertGreater(env.remaining_budget(), 0)
            # reversible tier, population 15000 -> clamped to the reversible cap.
            self.assertEqual(env.ceiling.recovery_tier, "reversible")
            self.assertEqual(env.remaining_budget(), env.ceiling.granted_this_approval)

    def test_load_round_trips_a_minted_spendable_envelope(self):
        with tempfile.TemporaryDirectory() as d:
            minted = self._mint(d).envelope
            loaded = load_run_envelope("run-1", envelope_dir=d)
            self.assertTrue(loaded.is_spendable())
            self.assertEqual(loaded.remaining_budget(), minted.remaining_budget())
            self.assertEqual(loaded.reviewed_set_digest, minted.reviewed_set_digest)
            self.assertEqual(loaded.ledger_window_id, minted.ledger_window_id)

    def test_reviewed_set_digest_matches_the_frozen_set(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            self.assertEqual(
                env.reviewed_set_digest,
                compute_reviewed_set_digest(_reviewed_set(3)))

    def test_ledger_window_id_is_derived_from_identity(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            expected = derive_ledger_window_id(
                run_id="run-1", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch-abc", implementation_hash="ih-abc",
                reviewed_set_digest=env.reviewed_set_digest)
            self.assertEqual(env.ledger_window_id, expected)

    def test_gmail_op_kind_mints_reversible_tier_envelope(self):
        # Divergent op_kind #2: gmail.message.trash (sensitive_data -> reversible tier).
        with tempfile.TemporaryDirectory() as d:
            res = self._mint(d, run_id="run-gmail", op_kind=GMAIL_OP)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(res.envelope.ceiling.recovery_tier, "reversible")
            self.assertTrue(res.envelope.is_spendable())

    # -- D2: WAL run-state + load-existing resume (F-79/F-84 substrate) -----

    def test_mint_writes_pending_run_state(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            self.assertEqual(env.run_state, RUN_STATE_PENDING)
            # persisted + reloadable
            self.assertEqual(load_run_envelope("run-1", envelope_dir=d).run_state,
                             RUN_STATE_PENDING)

    def test_append_tranche_advances_to_executing(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            updated = append_tranche(
                env, Tranche(applied_unit_ids=("row0",), per_unit_result={},
                             verification_status="applied_not_verified"),
                envelope_dir=d)
            self.assertEqual(updated.run_state, RUN_STATE_EXECUTING)
            self.assertEqual(load_run_envelope("run-1", envelope_dir=d).run_state,
                             RUN_STATE_EXECUTING)

    def test_finalize_run_sets_finalized_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            f1 = finalize_run("run-1", envelope_dir=d)
            self.assertEqual(f1.run_state, RUN_STATE_FINALIZED)
            f2 = finalize_run("run-1", envelope_dir=d)  # idempotent
            self.assertEqual(f2.run_state, RUN_STATE_FINALIZED)

    def test_finalized_envelope_is_not_spendable(self):
        # Fix 1 (D2 review): the WAL is one-way PENDING_RUN->EXECUTING->
        # FINALIZED -- a further run_enveloped_operation/append_tranche must
        # never write after the run's consent is closed. is_spendable() must
        # inspect run_state directly, not just budget/consent fields.
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            finalize_run("run-1", envelope_dir=d)
            env = load_run_envelope("run-1", envelope_dir=d)
            self.assertEqual(env.run_state, RUN_STATE_FINALIZED)
            self.assertFalse(
                env.is_spendable(),
                "a FINALIZED run must not be spendable -- no writes after a "
                "consent-closed run")

    def test_append_tranche_on_finalized_run_does_not_revert_state(self):
        # Fix 1 defense-in-depth: append_tranche must not silently revert a
        # FINALIZED run back to EXECUTING, even if called with a stale
        # in-memory envelope captured before finalize_run.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            finalize_run("run-1", envelope_dir=d)
            result = append_tranche(
                env, Tranche(applied_unit_ids=("row0",), per_unit_result={},
                             verification_status="applied_not_verified"),
                envelope_dir=d)
            self.assertEqual(
                result.run_state, RUN_STATE_FINALIZED,
                "append_tranche must not revert a FINALIZED run back to EXECUTING")
            reloaded = load_run_envelope("run-1", envelope_dir=d)
            self.assertEqual(reloaded.run_state, RUN_STATE_FINALIZED)
            self.assertEqual(
                len(reloaded.tranches), 0,
                "no tranche may be appended to a finalized run")

    def test_finalize_after_append_tranche_is_idempotent(self):
        # Fix 4: the realistic idempotency case -- EXECUTING -> FINALIZED ->
        # FINALIZED, after at least one real append_tranche (not just the
        # PENDING -> FINALIZED -> FINALIZED case already covered above).
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            updated = append_tranche(
                env, Tranche(applied_unit_ids=("row0",), per_unit_result={},
                             verification_status="applied_not_verified"),
                envelope_dir=d)
            self.assertEqual(updated.run_state, RUN_STATE_EXECUTING)
            f1 = finalize_run("run-1", envelope_dir=d)
            self.assertEqual(f1.run_state, RUN_STATE_FINALIZED)
            self.assertEqual(len(f1.tranches), 1)
            f2 = finalize_run("run-1", envelope_dir=d)  # idempotent
            self.assertEqual(f2.run_state, RUN_STATE_FINALIZED)
            self.assertEqual(len(f2.tranches), 1)

    def test_resume_loads_existing_and_reports_already_applied(self):
        # A killed-mid-run envelope resumes by LOADING the same run_id (never
        # re-minting a colliding id, which D1 refuses) and reports which
        # unit_ids were already applied so the caller does not re-apply them.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d).envelope
            append_tranche(
                env, Tranche(applied_unit_ids=("row0", "row1"), per_unit_result={},
                             verification_status="applied_not_verified"),
                envelope_dir=d)
            resumed, already = resume_run_envelope("run-1", envelope_dir=d)
            self.assertEqual(resumed.run_id, "run-1")
            self.assertEqual(resumed.run_state, RUN_STATE_EXECUTING)
            self.assertEqual(already, ("row0", "row1"))
            # resume did NOT create a second envelope / re-mint
            self.assertEqual(len([p for p in os.listdir(d) if p.endswith(".json")
                                  and "consent_receipt" not in p]), 1)


# ===========================================================================
# Fix 2/3 (D2 review) — tranche-aware run_state backfill for a pre-D2
# on-disk envelope, and fail-safe validation of a corrupt run_state value.
# ===========================================================================

class TestRunStateBackfillFromDisk(unittest.TestCase):

    def _write_old_shape(self, d, run_id, *, tranches, has_run_state_key=False,
                         run_state_value=None):
        raw = {
            "schema": "run_envelope-v1",
            "run_id": run_id, "capability_id": "cap:test", "op_kind": "whatever",
            "contract_hash": "ch", "implementation_hash": "ih",
            "reviewed_set": _reviewed_set(1), "reviewed_set_digest": "x",
            "population_count": 1, "stratification_summary": {},
            "ceiling": None, "consent": None, "evidence_policy": {},
            "ledger_window_id": "", "tranches": tranches,
        }
        if has_run_state_key:
            raw["run_state"] = run_state_value
        (Path(d) / f"{run_id}.json").write_text(json.dumps(raw), encoding="utf-8")

    def _tranche_dict(self):
        return {"applied_unit_ids": ["row0"], "per_unit_result": {},
                "verification_status": "applied_not_verified",
                "restore_verified": None}

    def test_old_shape_with_tranches_and_no_run_state_key_loads_executing(self):
        # F-79 killed-mid-run shape: a genuine pre-D2 envelope with recorded
        # tranches but no run_state key must load as EXECUTING, not PENDING
        # -- it contradicts resume_run_envelope's non-empty already-applied
        # output otherwise.
        with tempfile.TemporaryDirectory() as d:
            self._write_old_shape(d, "pre-d2-midrun",
                                  tranches=[self._tranche_dict()])
            env = load_run_envelope("pre-d2-midrun", envelope_dir=d)
            self.assertEqual(env.run_state, RUN_STATE_EXECUTING)

    def test_old_shape_without_tranches_and_no_run_state_key_loads_pending(self):
        with tempfile.TemporaryDirectory() as d:
            self._write_old_shape(d, "pre-d2-fresh", tranches=[])
            env = load_run_envelope("pre-d2-fresh", envelope_dir=d)
            self.assertEqual(env.run_state, RUN_STATE_PENDING)

    def test_corrupt_run_state_value_falls_back_to_tranche_derived_default(self):
        # Fix 3: _RUN_STATES validation -- a garbage on-disk run_state value
        # must never be propagated verbatim; fall back fail-safe to the
        # Fix-2 tranche-derived default.
        with tempfile.TemporaryDirectory() as d:
            self._write_old_shape(d, "bogus-state", tranches=[self._tranche_dict()],
                                  has_run_state_key=True, run_state_value="bogus")
            env = load_run_envelope("bogus-state", envelope_dir=d)
            self.assertEqual(env.run_state, RUN_STATE_EXECUTING)
            self.assertNotEqual(env.run_state, "bogus")


# ===========================================================================
# I1 — sole-minter + fail-closed
# ===========================================================================

class TestI1SoleMinter(unittest.TestCase):

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def test_fabricated_run_id_never_minted_loads_empty_zero_budget(self):
        with tempfile.TemporaryDirectory() as d:
            env = load_run_envelope("a_run_id_the_loop_made_up", envelope_dir=d)
            self.assertFalse(env.is_spendable())
            self.assertEqual(env.remaining_budget(), 0)
            self.assertEqual(len(env.reviewed_set), 0)

    def test_mint_refuses_empty_operator_confirmation(self):
        # Honest capture: an empty operator "yes" is not consent; nothing minted.
        with tempfile.TemporaryDirectory() as d:
            res = mint_run_envelope(
                run_id="run-x", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="   ",
                consent_sentence_shown="Apply 3 changes.", envelope_dir=d)
            self.assertFalse(res.accepted)
            # And nothing spendable was written to disk.
            self.assertFalse(load_run_envelope("run-x", envelope_dir=d).is_spendable())

    def test_mint_refuses_empty_reviewed_set(self):
        with tempfile.TemporaryDirectory() as d:
            res = mint_run_envelope(
                run_id="run-y", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=[], population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="x", envelope_dir=d)
            self.assertFalse(res.accepted)

    def test_mint_refuses_to_overwrite_existing_run_id(self):
        # F-79: a run_id is write-once. A reused run_id (e.g. a crash-and-retry
        # that reuses the same id, or a generated loop replaying a prior id)
        # must never clobber a prior run's persisted envelope/receipt — that
        # would destroy the recovery record for a possibly in-flight run.
        with tempfile.TemporaryDirectory() as d:
            kw = dict(
                run_id="inbox-bulk-1", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply 3 changes.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
            first = mint_run_envelope(**kw)
            self.assertTrue(first.accepted, first.reason)
            second = mint_run_envelope(**kw)  # same run_id, second invocation
            self.assertFalse(second.accepted)
            self.assertIn("already exists", (second.reason or ""))
            # the first run's envelope + receipt are UNTOUCHED
            self.assertTrue(os.path.exists(os.path.join(d, "inbox-bulk-1.json")))
            self.assertTrue(os.path.exists(
                os.path.join(d, "inbox-bulk-1.consent_receipt.json")))

    def test_hand_fabricated_envelope_with_fake_budget_is_not_spendable(self):
        # A loop writes its OWN envelope file with a huge budget but a
        # reviewed_set_digest that does not match its reviewed_set -> the
        # consistency check refuses it (0 budget). It cannot fabricate a fresh
        # approved window to escape an exhausted budget.
        with tempfile.TemporaryDirectory() as d:
            forged = {
                "schema": "run_envelope-v1",
                "run_id": "forged", "capability_id": "cap:test",
                "op_kind": FIELD_OP, "contract_hash": "ch", "implementation_hash": "ih",
                "reviewed_set": _reviewed_set(3),
                "reviewed_set_digest": "deadbeef_not_the_real_digest",
                "population_count": 3,
                "stratification_summary": {},
                "ceiling": {"granted_this_approval": 999999, "remaining_budget": 999999,
                            "absolute_cap": 600, "recovery_tier": "reversible"},
                "consent": {"operator_approval_verbatim": "yes",
                            "consent_sentence_shown": "x", "approved_at": "now",
                            "approval_bound_to": "deadbeef_not_the_real_digest"},
                "evidence_policy": {},
                "ledger_window_id": "whatever",
                "tranches": [],
            }
            (Path(d) / "forged.json").write_text(json.dumps(forged), encoding="utf-8")
            env = load_run_envelope("forged", envelope_dir=d)
            self.assertFalse(env.is_spendable())
            self.assertEqual(env.remaining_budget(), 0)

    def test_tampered_ledger_window_id_is_not_spendable_and_property_is_derived(self):
        with tempfile.TemporaryDirectory() as d:
            mint_run_envelope(
                run_id="run-t", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply 3 changes.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
            p = Path(d) / "run-t.json"
            raw = json.loads(p.read_text())
            raw["ledger_window_id"] = "tampered_window_id"
            p.write_text(json.dumps(raw), encoding="utf-8")
            env = load_run_envelope("run-t", envelope_dir=d)
            self.assertFalse(env.is_spendable(),
                             "a tampered ledger_window_id must void spendability")
            # The property is DERIVED, never the trusted stored field.
            self.assertNotEqual(env.ledger_window_id, "tampered_window_id")
            self.assertEqual(env.ledger_window_id, derive_ledger_window_id(
                run_id="run-t", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set_digest=env.reviewed_set_digest))

    def test_malformed_envelope_file_loads_empty(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "junk.json").write_text("{not valid json", encoding="utf-8")
            env = load_run_envelope("junk", envelope_dir=d)
            self.assertFalse(env.is_spendable())
            self.assertEqual(env.remaining_budget(), 0)

    def test_empty_stored_ledger_window_id_is_not_spendable(self):
        # C1: an EMPTY stored ledger_window_id can no longer short-circuit the
        # tamper check to "spendable" — it fails closed even when every other
        # field is internally consistent (a minted envelope always persists the
        # derived id, so a blank one is a hand-built envelope skipping the ceremony).
        reviewed = _reviewed_set(3)
        digest = compute_reviewed_set_digest(reviewed)
        env = RunEnvelope(
            run_id="r", capability_id="c", op_kind=FIELD_OP,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=tuple(reviewed), reviewed_set_digest=digest,
            population_count=3, stratification_summary={},
            ceiling=Ceiling(granted_this_approval=10, remaining_budget=10,
                            absolute_cap=600, recovery_tier="reversible"),
            consent=Consent(operator_approval_verbatim="yes", consent_sentence_shown="x",
                            approved_at="now", approval_bound_to=digest),
            evidence_policy={}, tranches=(), stored_ledger_window_id="")
        self.assertFalse(env.is_spendable(),
                         "an empty stored ledger_window_id must fail the tamper check (C1)")


# ===========================================================================
# D3 (F-80) — run-level consent bound to the operator utterance time, never
# a machine-minted default
# ===========================================================================

class TestRunLevelConsentUtteranceTime(unittest.TestCase):

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def test_mint_refuses_without_operator_utterance_timestamp(self):
        with tempfile.TemporaryDirectory() as d:
            res = mint_run_envelope(
                run_id="run-u", capability_id="c", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes go ahead",
                consent_sentence_shown="Apply 3 changes.",
                approved_at=None, envelope_dir=d)          # NO utterance time
            self.assertFalse(res.accepted)
            self.assertIn("approved_at", (res.reason or "").lower())

    def test_consent_records_the_operator_utterance_time_not_mint_time(self):
        with tempfile.TemporaryDirectory() as d:
            utterance_ts = "2026-07-19T22:45:48Z"
            res = mint_run_envelope(
                run_id="run-u2", capability_id="c", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes go ahead",
                consent_sentence_shown="Apply 3 changes.",
                approved_at=utterance_ts, envelope_dir=d)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(res.envelope.consent.approved_at, utterance_ts)
            self.assertNotEqual(res.envelope.minted_at, "")        # machine time captured separately
            self.assertNotEqual(res.envelope.minted_at, utterance_ts)
            # receipt carries the SAME single utterance time, plus a distinct minted_at
            rcpt = load_run_consent_receipt("run-u2", receipt_dir=d)
            self.assertEqual(rcpt["approved_at"], utterance_ts)
            self.assertIn("minted_at", rcpt)


class TestResumeRequiresFreshConsent(unittest.TestCase):
    """Task D4 (F-84): a resume is a FRESH operator decision at the process
    boundary. ``authorize_resume`` refuses fail-closed on a background resume
    with no fresh consent, a replayed verbatim/timestamp, a re-scope (digest
    or contract/implementation hash changed), or an expired consent — and
    authorizes only a genuinely fresh operator consent event over the
    (possibly-narrowed) remaining work."""

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def _mint_run(self, d, run_id="run-r"):
        return mint_run_envelope(
            run_id=run_id, capability_id="c", op_kind=FIELD_OP,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=_reviewed_set(3), population_count=100,
            stratification_summary={}, operator_approval_verbatim="yes go ahead",
            consent_sentence_shown="Apply 3 changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def test_background_resume_without_fresh_consent_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint_run(d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="",   # no fresh operator decision
                fresh_approved_at="", current_reviewed_set_digest=env.reviewed_set_digest,
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:00Z", envelope_dir=d)
            self.assertFalse(auth.authorized)
            self.assertIn("fresh", (auth.reason or "").lower())

    def test_replayed_verbatim_timestamp_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint_run(d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="yes go ahead",
                fresh_approved_at="2026-07-19T22:45:48Z",       # SAME as stored = replay
                current_reviewed_set_digest=env.reviewed_set_digest,
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:00Z", envelope_dir=d)
            self.assertFalse(auth.authorized)

    def test_rescope_refuses_even_with_fresh_consent(self):
        with tempfile.TemporaryDirectory() as d:
            self._mint_run(d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="yes again",
                fresh_approved_at="2026-07-19T22:50:00Z",
                current_reviewed_set_digest="a-different-digest",   # re-scoped
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:05Z", envelope_dir=d)
            self.assertFalse(auth.authorized)

    def test_fresh_consent_same_scope_authorizes(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint_run(d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="yes, continue",
                fresh_approved_at="2026-07-19T22:50:00Z",
                current_reviewed_set_digest=env.reviewed_set_digest,
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:05Z", envelope_dir=d)
            self.assertTrue(auth.authorized, auth.reason)
            self.assertIsNotNone(auth.envelope)

    def test_replayed_verbatim_with_fresh_timestamp_refuses(self):
        # D4 review Fix 1 (Critical): a caller holding the paused envelope
        # replays the STORED verbatim but supplies a genuinely fresh clock
        # timestamp. Before the fix this was authorized (only approved_at was
        # compared) -- reopening F-84. Must refuse: the verbatim alone
        # matching the paused run's stored verbatim is a replayed consent
        # event, even with a new timestamp.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint_run(d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="yes go ahead",  # STORED verbatim replayed
                fresh_approved_at="2026-07-19T22:50:00Z",                 # fresh timestamp
                current_reviewed_set_digest=env.reviewed_set_digest,
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:05Z", envelope_dir=d)
            self.assertFalse(auth.authorized)
            self.assertIn("reused", (auth.reason or "").lower())

    def test_finalized_run_returns_finalized_specific_message(self):
        # D4 review Fix 2 (Important): a genuinely FINALIZED run must get the
        # specific "already finished and is closed" message, not the generic
        # "cannot be found or is not in a resumable state" message that
        # is_spendable()'s FINALIZED short-circuit would otherwise always
        # produce first.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint_run(d)
            finalize_run("run-r", envelope_dir=d)
            auth = authorize_resume(
                "run-r", fresh_operator_approval_verbatim="yes, continue",
                fresh_approved_at="2026-07-19T22:50:00Z",
                current_reviewed_set_digest=env.reviewed_set_digest,
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:05Z", envelope_dir=d)
            self.assertFalse(auth.authorized)
            self.assertIn("already finished", (auth.reason or "").lower())

    def test_absent_run_still_returns_cannot_be_found_message(self):
        # Guard against a naive reorder of the FINALIZED check: an absent /
        # never-minted run_id loads as the fail-closed EMPTY envelope, which
        # also defaults run_state to FINALIZED internally (_empty_envelope) as
        # its own not-resumable signal. That case must NOT be mistaken for a
        # genuinely finalized real run -- it must keep the "cannot be found"
        # message, not "already finished".
        with tempfile.TemporaryDirectory() as d:
            auth = authorize_resume(
                "run-never-existed", fresh_operator_approval_verbatim="yes, continue",
                fresh_approved_at="2026-07-19T22:50:00Z",
                current_reviewed_set_digest="whatever",
                current_contract_hash="ch", current_implementation_hash="ih",
                now_iso="2026-07-19T22:50:05Z", envelope_dir=d)
            self.assertFalse(auth.authorized)
            self.assertIn("cannot be found", (auth.reason or "").lower())


# ===========================================================================
# Run path — threads read_only_client + records verification into tranches
# ===========================================================================

class _FieldWriteClient:
    def __init__(self, store):
        self._store = store
        self.write_calls = []

    def write_row(self, row_id, value):
        self.write_calls.append((row_id, value))
        self._store[row_id] = {"value": value}


class _FieldReadOnlyClient:
    def __init__(self, store):
        self._store = store
        self.read_calls = []

    def read_row(self, row_id):
        self.read_calls.append(row_id)
        return dict(self._store.get(row_id, {}))


class _FieldReadFacade(ReadFacade):
    read_methods = ("read_row",)

    def read_row(self, row_id):
        return self._read("read_row", row_id)


class _FieldAdapter:
    def plan(self, params):
        params = params or {}
        return [EffectUnit(unit_id=r["row_id"], target_ref=r)
                for r in params.get("rows", [])]

    def apply_one(self, raw_client, unit):
        raw_client.write_row(unit.unit_id, unit.target_ref["intended_value"])

    def undo_one(self, raw_client, unit):
        pass

    def verify_one(self, observer, unit):
        observed = observer.read_row(unit.unit_id)
        return {"value": observed.get("value"),
                "intended_value": unit.target_ref["intended_value"]}

    def verify_apply_landed(self, evidence):
        return evidence.poststate.get("value") == evidence.poststate.get("intended_value")


class TestTheEnvelopeSuppliesTheIdentityTheGateSelectsOn(unittest.TestCase):
    """The sanctioned run path authorizes a GATED live write against the descriptor of
    the capability the RUN ENVELOPE names — not against the operation's surface.

    `run_enveloped_operation` is the trusted producer: it reloads the envelope from disk
    before anything else runs, so the identity the gate joins on is the ceremony-minted
    one on disk rather than anything the caller holds in memory or anything derivable
    from the operation. Every fixture here keeps the entry's `id` DIFFERENT from
    `op.surface`, so a join that regressed to the surface would fail every one of them.
    """

    OP_KIND = "_env_identity_probe"
    SURFACE = "a_shared_place"
    CAP_ID = "envelope_capability"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="irreversible_external", requires_accepted_phase=True,
            blast_radius_cap=25, read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _FieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _op(self):
        return Operation(surface=self.SURFACE, op_kind=self.OP_KIND, batch_id="ident-1",
                         params={"rows": [{"row_id": "row1",
                                           "intended_value": "Complete"}]})

    def _entry(self, entry_id):
        # `blast_radius_cap` 2 is DELIBERATELY divergent from both the contract default
        # (25) and the aggregate approval ceiling this risk class resolves to (5). A
        # default that coincides with the correct answer masks the bug -- this cap used
        # to be 5, equal to that ceiling, and a test meant to prove the descriptor's
        # override reached the gate passed on the ceiling instead.
        return {"id": entry_id, "name": entry_id, "action_class": "delete",
                "risk_class": "irreversible_external", "recovery_profile_ref": None,
                "declared_test_target": "copy", "blast_radius_cap": 2,
                "accepted": True}

    def _mint(self, d, capability_id):
        return mint_run_envelope(
            run_id="run-ident", capability_id=capability_id, op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=[{"unit_id": "row1", "prestate_digest": "d",
                           "intended_mutation": {"value": "Complete"},
                           "category": "status", "protected_status": False}],
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes", consent_sentence_shown="Apply 1 change.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def _capability_module(self, d, *, capability_id, surface):
        """Write the capability module `capability_id` names, declaring `surface`.

        The run path resolves the surface it binds the ledger key to by loading THIS
        module -- the identity picks the file, and the constant is read off it -- so a
        test that wants a live write to land has to put a real one on disk, exactly as
        an operator project does. Each test uses its own capability id, so no two share
        a module name and none of them can be answered out of the import cache by a
        module a different test wrote.
        """
        caps = Path(d) / "agents" / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        stem = "{0}_capability".format(capability_id)
        (caps / (stem + ".py")).write_text(
            'OP_KIND = "{0}"\nSURFACE = "{1}"\n'.format(self.OP_KIND, surface),
            encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        self.addCleanup(
            lambda p=str(caps): sys.path.remove(p) if p in sys.path else None)
        return d

    def _run(self, d, env, descriptor_set, *, project_root=None):
        store = {"row1": {"value": "Open"}}
        return run_enveloped_operation(
            env, self._op(), _receipt(self._op()), _FieldWriteClient(store),
            read_only_client=_FieldReadOnlyClient(store),
            descriptor_set=descriptor_set, envelope_dir=d, ledger_dir=d,
            project_root=d if project_root is None else project_root)

    def test_the_envelopes_capability_is_what_the_accepted_entry_must_cover(self):
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID, surface=self.SURFACE)
            env = self._mint(d, self.CAP_ID)
            _updated, result = self._run(d, env, [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "written", result.detail)

    def test_another_capabilitys_acceptance_does_not_cover_this_run(self):
        # Same operation, same surface, same accepted entry shape — only the identity
        # the entry belongs to differs, and that alone must refuse.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d, self.CAP_ID)
            _updated, result = self._run(d, env, [self._entry("some_other_capability")])
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[write_gate_mod.REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)
            self.assertIn("no covering ACCEPTED descriptor phase",
                          result.detail["reason"])

    def test_the_identity_comes_from_the_DISK_envelope_not_the_passed_one(self):
        # The caller's in-memory envelope names a capability with no descriptor at all.
        # The disk one — which C1 reloads and substitutes before any lookup — names the
        # covered capability. The write must be authorized on the DISK identity.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d, self.CAP_ID)
            self._capability_module(d, capability_id=self.CAP_ID, surface=self.SURFACE)
            tampered = dataclasses.replace(env, capability_id="not_this_one")
            self.assertNotEqual(tampered.capability_id, self.CAP_ID)
            _updated, result = self._run(d, tampered, [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "written", result.detail)

    def _three_row_run(self, d, *, entry):
        """One three-row run through the real path, with the capability module on disk so
        the run reaches the gate rather than stopping before it.

        Three rows against an aggregate approval ceiling of 5 (the absolute cap for this
        risk class, and the bound the old version of this test was accidentally
        measuring) -- so the aggregate check passes and the descriptor's cap of 2 is the
        only thing left that can refuse."""
        self._capability_module(d, capability_id=self.CAP_ID, surface=self.SURFACE)
        env = mint_run_envelope(
            run_id="run-ident-cap", capability_id=self.CAP_ID, op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=[{"unit_id": f"row{i}", "prestate_digest": "d",
                           "intended_mutation": {"value": "Complete"},
                           "category": "status", "protected_status": False}
                          for i in range(3)],
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes",
            consent_sentence_shown="Apply 3 changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope
        op = Operation(surface=self.SURFACE, op_kind=self.OP_KIND, batch_id="ident-3",
                       params={"rows": [{"row_id": f"row{i}",
                                         "intended_value": "Complete"}
                                        for i in range(3)]})
        store = {f"row{i}": {"value": "Open"} for i in range(3)}
        _updated, result = run_enveloped_operation(
            env, op, _receipt(op), _FieldWriteClient(store),
            read_only_client=_FieldReadOnlyClient(store),
            descriptor_set=[entry], envelope_dir=d, ledger_dir=d, project_root=d)
        return result, store

    def test_the_descriptors_tighter_cap_reaches_the_adapter_through_this_path(self):
        """The per-capability descriptor cap of 2 is what refuses a three-row plan,
        against a contract default of 25.

        REWRITTEN, and the old version is why this docstring is long. It asserted
        `assertIn("5", result.detail["reason"])` and passed -- on the AGGREGATE APPROVAL
        CEILING, which `run_enveloped_operation` enforces BEFORE the gate this test names
        and which resolved to 5 for a population of 50. The run never reached the write
        gate at all: no capability module was on disk and no `project_root` was passed,
        so the surface could not be resolved either. A one-character anchor matched a
        coincidence, and the test had established nothing about the descriptor cap since
        the day it was written.

        Three things fix it, and the first two are structural rather than textual. (1) The
        plan is sized to pass the aggregate ceiling and cross only the descriptor's cap,
        so the two bounds can no longer be confused -- and a coincidence between them was
        the whole defect. (2) The control below differs in exactly one respect -- the
        entry carries no cap of its own -- and WRITES under the contract's 25, so the
        descriptor's cap is what flips the outcome. (3) The assertions are on the TYPED
        `gate`/`condition`/`blast_radius_cap` fields rather than on a digit in prose."""
        with tempfile.TemporaryDirectory() as d:
            result, store = self._three_row_run(d, entry=self._entry(self.CAP_ID))
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["gate"], "write_gate_v1")
            self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_BLAST_RADIUS_CAP_REACHED)
            self.assertEqual(result.detail["blast_radius_cap"], 2)
            self.assertEqual(result.detail["n_units"], 3)
            self.assertEqual([v["value"] for v in store.values()], ["Open"] * 3)

        # Control: the identical run with the per-capability cap removed. It differs in
        # exactly one respect and it writes, so the refusal above is produced by the
        # descriptor's cap and by nothing else in this setup.
        with tempfile.TemporaryDirectory() as d2:
            entry = dict(self._entry(self.CAP_ID))
            entry.pop("blast_radius_cap")
            control, store2 = self._three_row_run(d2, entry=entry)
            self.assertEqual(control.status, "written", control.detail)
            self.assertEqual([v["value"] for v in store2.values()], ["Complete"] * 3)


class TestTheRunPathBindsTheLedgerKeyToTheDeclaredSurface(unittest.TestCase):
    """The sanctioned run path -- ordinary AND bulk -- binds the blast-radius ledger key
    to the surface the RUNNING capability's own module declares.

    The ledger key is built from `op.surface`, and `op.surface` is whatever the code that
    built the operation put there. The run path therefore does not take that value on
    trust: it loads the module the DISK-reloaded envelope's `capability_id` names and
    reads the declared surface off it. These tests write real capability modules on disk
    and vary ONLY what those modules declare, so a resolution that quietly fell back to
    the operation would fail every one of them.

    Each test uses its OWN capability id, hence its own module name -- so no test can be
    answered out of the import cache by a module another test wrote.
    """

    OP_KIND = "_env_bound_surface_probe"
    SURFACE = "a_shared_place"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="irreversible_external", requires_accepted_phase=True,
            blast_radius_cap=25, read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _FieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _capability_module(self, d, *, capability_id, declares):
        caps = Path(d) / "agents" / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        stem = "{0}_capability".format(capability_id)
        (caps / (stem + ".py")).write_text(
            'OP_KIND = "{0}"\nSURFACE = "{1}"\n'.format(self.OP_KIND, declares),
            encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        self.addCleanup(
            lambda p=str(caps): sys.path.remove(p) if p in sys.path else None)

    def _op(self, rows=("row1",), surface=None):
        return Operation(
            surface=surface or self.SURFACE, op_kind=self.OP_KIND, batch_id="bs-1",
            params={"rows": [{"row_id": r, "intended_value": "Complete"} for r in rows]})

    def _entry(self, capability_id):
        return {"id": capability_id, "name": capability_id, "action_class": "delete",
                "risk_class": "irreversible_external", "recovery_profile_ref": None,
                "declared_test_target": "copy", "blast_radius_cap": 25,
                "accepted": True}

    def _mint(self, d, capability_id, rows=("row1",)):
        return mint_run_envelope(
            run_id="run-bs-" + capability_id, capability_id=capability_id,
            op_kind=self.OP_KIND, contract_hash="ch", implementation_hash="ih",
            reviewed_set=[{"unit_id": r, "prestate_digest": "d",
                           "intended_mutation": {"value": "Complete"},
                           "category": "status", "protected_status": False}
                          for r in rows],
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes", consent_sentence_shown="Apply.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def _run(self, d, cap_id, op, descriptor_set=None):
        store = {"row1": {"value": "Open"}, "row2": {"value": "Open"}}
        return run_enveloped_operation(
            self._mint(d, cap_id), op, _receipt(op), _FieldWriteClient(store),
            read_only_client=_FieldReadOnlyClient(store),
            descriptor_set=([self._entry(cap_id)] if descriptor_set is None
                            else descriptor_set),
            envelope_dir=d, ledger_dir=d,
            project_root=d)[1], store

    # -- ordinary envelope execution ------------------------------------------

    def test_a_capability_writing_where_it_declares_is_written(self):
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_match_cap"
            self._capability_module(d, capability_id=cap, declares=self.SURFACE)
            result, store = self._run(d, cap, self._op())
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(store["row1"]["value"], "Complete")

    def test_an_operation_naming_a_surface_the_module_does_not_declare_is_refused(self):
        # The bypass, driven through the real run path: the operation names a different
        # place, which would key a fresh ledger entry with nothing consumed in it.
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_mismatch_cap"
            self._capability_module(d, capability_id=cap, declares=self.SURFACE)
            result, store = self._run(d, cap, self._op(surface="somewhere_else"))
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[write_gate_mod.REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_BOUND_SURFACE_MISMATCH)
            # Pinned to THIS refusal, so the test cannot later pass on some other one.
            self.assertEqual(result.detail["surface"], "somewhere_else")
            self.assertEqual(result.detail["bound_surface"], self.SURFACE)
            self.assertEqual(store["row1"]["value"], "Open", "nothing may be applied")
            # RETARGETED: the record no longer holds a per-operation key map, so
            # there is no key to assert the absence of. What the refusal must not
            # have done is consume anything -- asserted directly, which is what
            # the two key-absence assertions were a proxy for. A window whose file
            # was never created is the strongest form of that.
            self.assertFalse(sorted(Path(d).glob("*.ledger.json")),
                             "a refused operation reserves nothing")

    def test_the_bound_value_is_the_modules_and_not_the_operations(self):
        # The discriminating case: the operation is internally consistent and the ONLY
        # thing that makes it wrong is what the capability's own module says. A
        # resolution that read `op.surface` would pass this; reading the module fails it.
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_module_wins_cap"
            self._capability_module(d, capability_id=cap, declares="what_the_module_says")
            result, _store = self._run(d, cap, self._op(surface="what_the_op_says"))
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[write_gate_mod.REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_BOUND_SURFACE_MISMATCH)
            self.assertIn("what_the_module_says", result.detail["reason"])
            self.assertIn("what_the_op_says", result.detail["reason"])

    def _silent_module_project(self, d, cap):
        """A capability module that exists and declares no SURFACE -- the second of the
        two ways the run path cannot resolve a bound surface."""
        caps = Path(d) / "agents" / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        stem = cap + "_capability"
        (caps / (stem + ".py")).write_text(
            'OP_KIND = "{0}"\n'.format(self.OP_KIND), encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        self.addCleanup(
            lambda p=str(caps): sys.path.remove(p) if p in sys.path else None)

    def test_a_capability_with_no_module_on_disk_refuses_rather_than_guessing(self):
        with tempfile.TemporaryDirectory() as d:
            result, store = self._run(d, "bs_absent_cap", self._op())
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                             CONDITION_BOUND_SURFACE_ABSENT)
            # The capability module's OWN sentence, carried rather than discarded: it
            # names the file this project would have had to contain. The gate's generic
            # sentence -- whose Fix step is addressed to the trusted caller, i.e. to code
            # an operator cannot write -- is what this replaced.
            self.assertIn("no capability called", result.detail["reason"])
            self.assertIn("bs_absent_cap", result.detail["reason"])
            self.assertEqual(store["row1"]["value"], "Open")

    def test_a_module_that_declares_no_surface_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_silent_cap"
            self._silent_module_project(d, cap)
            result, store = self._run(d, cap, self._op())
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                             CONDITION_BOUND_SURFACE_ABSENT)
            self.assertIn("does not say which outside system it writes to",
                          result.detail["reason"])
            self.assertEqual(store["row1"]["value"], "Open")

    def test_the_two_unresolvable_surfaces_do_not_read_the_same(self):
        """The discrimination proof for the carried diagnosis, and the reason it was
        worth carrying: these two refuse for different reasons and have different
        repairs -- write the capability, versus declare a SURFACE on the one that is
        already there -- and before the exception's message was kept they rendered the
        SAME sentence, byte for byte, because both arrived at the gate as an absent
        value with no record of why.

        The outcome half is asserted too: both still refuse, and neither writes. This is
        a diagnosis change, not an authorization change."""
        reasons = {}
        for name, cap, make in (("absent", "bs_diff_absent_cap", None),
                                ("silent", "bs_diff_silent_cap",
                                 self._silent_module_project)):
            with tempfile.TemporaryDirectory() as d:
                if make is not None:
                    make(d, cap)
                result, store = self._run(d, cap, self._op())
                self.assertEqual(result.status, "refused", name)
                self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                                 CONDITION_BOUND_SURFACE_ABSENT, name)
                self.assertEqual(store["row1"]["value"], "Open", name)
                reasons[name] = result.detail["reason"]
        self.assertNotEqual(reasons["absent"], reasons["silent"])
        # Each names the repair the OTHER one does not.
        self.assertIn("no capability called", reasons["absent"])
        self.assertNotIn("no capability called", reasons["silent"])
        self.assertIn("needs to be rebuilt", reasons["silent"])
        self.assertNotIn("needs to be rebuilt", reasons["absent"])

    def test_the_carried_sentence_reaches_only_the_refusal_its_absence_caused(self):
        """The bound on the enrichment. It is keyed on the gate's own typed condition, so
        a run whose surface DID resolve, and a run refused by some other condition, are
        untouched by it -- and it can neither create a refusal nor clear one, because it
        only ever rewrites a Result that is already refused."""
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_other_condition_cap"
            self._capability_module(d, capability_id=cap, declares=self.SURFACE)
            # The surface resolves fine; the descriptor set has no entry for this
            # capability, so a DIFFERENT condition refuses.
            result, store = self._run(d, cap, self._op(), descriptor_set=[])
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[write_gate_mod.REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)
            self.assertNotEqual(result.detail.get(REFUSAL_CONDITION_KEY),
                                CONDITION_BOUND_SURFACE_ABSENT)
            self.assertNotIn("capability_surface_unavailable", result.detail)
            self.assertEqual(store["row1"]["value"], "Open")

    def test_the_carried_sentence_is_withheld_when_another_condition_refuses_first(self):
        """The state that makes the condition test load-bearing rather than decorative,
        and it took a surviving mutation to find it: a run where the surface could NOT be
        resolved -- so a sentence is carried -- but a DIFFERENT condition refuses before
        the funnel is reached. Here the capability module is absent AND the descriptor set
        is empty, so the gate refuses at the descriptor lookup.

        Without the condition check the carried sentence would be pasted onto that
        refusal, telling an operator to write a capability module when what is actually
        missing is its descriptor entry -- a mis-route of exactly the kind this task
        exists to stop."""
        with tempfile.TemporaryDirectory() as d:
            result, store = self._run(d, "bs_no_module_no_entry", self._op(),
                                      descriptor_set=[])
            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                             CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)
            self.assertNotIn("capability_surface_unavailable", result.detail)
            self.assertNotIn("no capability called", result.detail["reason"])
            self.assertEqual(store["row1"]["value"], "Open")

    def test_an_ungated_op_kind_on_this_path_is_untouched_by_any_of_it(self):
        # No capability module anywhere, and the write still lands: the check is
        # quantified over the operations that reach the ledger, not over every run.
        with tempfile.TemporaryDirectory() as d:
            _register_field_contract()
            self.addCleanup(_unregister_field_contract)
            register_read_facade(FIELD_OP, _FieldReadFacade)
            self.addCleanup(unregister_read_facade, FIELD_OP)
            register_adapter(FIELD_OP, _FieldAdapter())
            self.addCleanup(unregister_adapter, FIELD_OP)
            store = {"row1": {"value": "Open"}}
            op = Operation(surface="anything_at_all", op_kind=FIELD_OP, batch_id="b",
                           params={"rows": [{"row_id": "row1",
                                             "intended_value": "Complete"}]})
            env = mint_run_envelope(
                run_id="run-bs-ungated", capability_id="bs_ungated_cap",
                op_kind=FIELD_OP, contract_hash="ch", implementation_hash="ih",
                reviewed_set=[{"unit_id": "row1", "prestate_digest": "d",
                               "intended_mutation": {"value": "Complete"},
                               "category": "status", "protected_status": False}],
                population_count=50, stratification_summary={},
                operator_approval_verbatim="yes", consent_sentence_shown="Apply.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope
            _updated, result = run_enveloped_operation(
                env, op, _receipt(op), _FieldWriteClient(store),
                read_only_client=_FieldReadOnlyClient(store),
                descriptor_set=[], envelope_dir=d, ledger_dir=d, project_root=d)
            self.assertEqual(result.status, "written", result.detail)

    # -- bulk execution -------------------------------------------------------

    def _bulk(self, d, cap_id, *, surface, store):
        # `run_sanctioned_bulk` takes no descriptor_set: the gate loads the project's
        # own set from disk. Point that at this tmpdir rather than at ambient state.
        set_path = Path(d) / "capability_descriptors.json"
        set_path.write_text(json.dumps([self._entry(cap_id)]), encoding="utf-8")
        patcher = mock.patch.object(write_gate_mod, "DESCRIPTOR_SET_PATH", str(set_path))
        patcher.start()
        self.addCleanup(patcher.stop)
        return run_sanctioned_bulk(
            op_builder=lambda ids: Operation(
                surface=surface, op_kind=self.OP_KIND, batch_id="bulk-bs",
                params={"rows": [{"row_id": u, "intended_value": "Complete"}
                                 for u in ids]}),
            client=_FieldWriteClient(store),
            read_only_client=_FieldReadOnlyClient(store),
            chunk_size=1, run_label="bs bulk", capability_id=cap_id,
            op_kind=self.OP_KIND, contract_hash="ch", implementation_hash="ih",
            reviewed_set=_reviewed_set(2), operator_approval_verbatim="yes apply these",
            consent_sentence_shown="Apply 2.", approved_at="2026-07-19T22:45:48Z",
            envelope_dir=d, ledger_dir=os.path.join(d, "ledger"), receipt_dir=d,
            project_root=d)

    def test_a_bulk_run_binds_every_chunk_to_the_declared_surface(self):
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_bulk_match_cap"
            self._capability_module(d, capability_id=cap, declares=self.SURFACE)
            store = {"row0": {"value": "Open"}, "row1": {"value": "Open"}}
            summary = self._bulk(d, cap, surface=self.SURFACE, store=store)
            self.assertTrue(summary.completed, summary.refusal_reason)
            self.assertEqual(set(summary.applied_unit_ids), {"row0", "row1"})

    def test_a_bulk_run_whose_chunks_name_another_surface_applies_nothing(self):
        # A bulk run is where a partitioned key does the most damage: every chunk would
        # reserve against the same fresh key and the cap would never arrive.
        with tempfile.TemporaryDirectory() as d:
            cap = "bs_bulk_mismatch_cap"
            self._capability_module(d, capability_id=cap, declares=self.SURFACE)
            store = {"row0": {"value": "Open"}, "row1": {"value": "Open"}}
            summary = self._bulk(d, cap, surface="somewhere_else", store=store)
            self.assertTrue(summary.refused)
            self.assertIn("somewhere_else", summary.refusal_reason)
            self.assertIn(self.SURFACE, summary.refusal_reason)
            self.assertEqual(summary.applied_unit_ids, ())
            self.assertEqual(store["row0"]["value"], "Open")
            self.assertEqual(store["row1"]["value"], "Open")


class TestEnvelopedRunPathRecordsTranches(unittest.TestCase):

    OP_KIND = "_env_run_field_probe"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="reversible_external",  # ungated: isolates the run-path wiring
            read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _FieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _op(self):
        return Operation(surface="fixture_surface", op_kind=self.OP_KIND,
                         batch_id="e2e-1",
                         params={"rows": [{"row_id": "row1", "intended_value": "Complete"}]})

    def _mint(self, d):
        return mint_run_envelope(
            run_id="run-e2e", capability_id="cap:test", op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=[{"unit_id": "row1", "prestate_digest": "d",
                           "intended_mutation": {"value": "Complete"},
                           "category": "status", "protected_status": False}],
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes", consent_sentence_shown="Apply 1 change.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def test_run_path_records_verification_into_a_tranche(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            write_client = _FieldWriteClient(store)
            read_only_client = _FieldReadOnlyClient(store)
            op = self._op()

            updated, result = run_enveloped_operation(
                env, op, _receipt(op), write_client,
                read_only_client=read_only_client, envelope_dir=d, ledger_dir=d)

            self.assertEqual(result.status, "written")
            # A tranche was appended recording the real-surface verification.
            self.assertEqual(len(updated.tranches), 1)
            tr = updated.tranches[0]
            self.assertIn("row1", tr.applied_unit_ids)
            self.assertEqual(tr.per_unit_result["row1"]["status"], "verified")
            self.assertEqual(tr.verification_status, "verified")
            # Credential isolation preserved: the verification read reached the
            # read-only client, the write reached the write client.
            self.assertEqual(write_client.write_calls, [("row1", "Complete")])
            self.assertEqual(read_only_client.read_calls, ["row1"])
            # The tranche was persisted to disk (reloadable).
            reloaded = load_run_envelope("run-e2e", envelope_dir=d)
            self.assertEqual(len(reloaded.tranches), 1)

    def test_run_path_threads_read_only_client_unverified_without_it(self):
        # Without a read-only client the run still applies, but the tranche is
        # honestly recorded as applied_not_verified (never verified) — proving
        # the read-only client is what the run path threads for verification.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            write_client = _FieldWriteClient(store)
            op = self._op()
            updated, result = run_enveloped_operation(
                env, op, _receipt(op), write_client, envelope_dir=d,
                ledger_dir=d)  # no ro client
            self.assertEqual(result.status, "written")
            tr = updated.tranches[0]
            self.assertEqual(tr.per_unit_result["row1"]["status"], "applied_not_verified")
            self.assertEqual(tr.verification_status, "applied_not_verified")

    def test_run_path_refuses_a_non_spendable_envelope(self):
        with tempfile.TemporaryDirectory() as d:
            empty = load_run_envelope("never-minted", envelope_dir=d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            updated, result = run_enveloped_operation(
                empty, op, _receipt(op), _FieldWriteClient(store),
                read_only_client=_FieldReadOnlyClient(store), envelope_dir=d, ledger_dir=d)
            self.assertEqual(result.status, "refused")
            # WHY it refused. Bare "it refused" cannot tell this cause from any
            # other the same call can produce. This refusal carries no gate
            # condition token -- no gate condition produced it -- so the reason
            # it does carry is what identifies it.
            self.assertIn('run envelope is not spendable', result.detail["reason"])
            self.assertEqual(len(updated.tranches), 0)

    def test_run_path_refuses_a_fabricated_in_memory_spendable_envelope(self):
        # C1: a hand-built in-memory envelope that PASSES is_spendable() in memory
        # (every field is caller-computable, INCLUDING the correctly-derived stored
        # ledger_window_id) but was NEVER minted to disk under this run_id must be
        # REFUSED by the disk-authoritative run path — a fresh fabricated run_id
        # has no persisted budget, so generated loop code cannot escape an
        # exhausted cap by fabricating a fresh approved window.
        with tempfile.TemporaryDirectory() as d:
            reviewed = [{"unit_id": "row1", "prestate_digest": "d",
                         "intended_mutation": {"value": "Complete"},
                         "category": "status", "protected_status": False}]
            digest = compute_reviewed_set_digest(reviewed)
            window = derive_ledger_window_id(
                run_id="fresh-fabricated-run-id", capability_id="cap:test",
                op_kind=self.OP_KIND, contract_hash="ch", implementation_hash="ih",
                reviewed_set_digest=digest)
            fabricated = RunEnvelope(
                run_id="fresh-fabricated-run-id", capability_id="cap:test",
                op_kind=self.OP_KIND, contract_hash="ch", implementation_hash="ih",
                reviewed_set=tuple(reviewed), reviewed_set_digest=digest,
                population_count=3, stratification_summary={},
                ceiling=Ceiling(granted_this_approval=999999, remaining_budget=999999,
                                absolute_cap=600, recovery_tier="reversible"),
                consent=Consent(operator_approval_verbatim="yes", consent_sentence_shown="x",
                                approved_at="now", approval_bound_to=digest),
                evidence_policy={}, tranches=(), stored_ledger_window_id=window)
            # The threat is real: in memory this LOOKS fully spendable.
            self.assertTrue(fabricated.is_spendable(),
                            "the fabricated envelope must look spendable in memory — "
                            "that is exactly the C1 threat the disk-authoritative path closes")
            store = {"row1": {"value": "Open"}}
            write_client = _FieldWriteClient(store)
            op = self._op()
            updated, result = run_enveloped_operation(
                fabricated, op, _receipt(op), write_client,
                read_only_client=_FieldReadOnlyClient(store), envelope_dir=d, ledger_dir=d)
            self.assertEqual(result.status, "refused",
                             "a fabricated in-memory envelope with a fresh run_id must be "
                             "refused — the run path reloads authority from disk (C1)")
            # WHY it refused. Bare "it refused" cannot tell this cause from any
            # other the same call can produce. This refusal carries no gate
            # condition token -- no gate condition produced it -- so the reason
            # it does carry is what identifies it.
            self.assertIn('run envelope is not spendable', result.detail["reason"])
            self.assertEqual(len(updated.tranches), 0)
            self.assertEqual(write_client.write_calls, [],
                             "nothing may be written for a fabricated envelope")
            self.assertEqual(store["row1"]["value"], "Open")


# ===========================================================================
# D5 — honest recoverability reporting from durable records (F-81): every
# queried id gets an explicit claim; an id with no durable applied-tranche
# entry is reported not_recoverable_by_system, never sampled-around.
# ===========================================================================

class TestHonestRecoverabilityReporting(unittest.TestCase):

    OP_KIND = "_env_recoverability_field_probe"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="reversible_external",  # reversible tier -> recoverable-eligible
            read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _FieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _op(self):
        return Operation(surface="fixture_surface", op_kind=self.OP_KIND,
                         batch_id="e2e-1",
                         params={"rows": [{"row_id": "row1", "intended_value": "Complete"}]})

    def _mint(self, d):
        return mint_run_envelope(
            run_id="run-e2e", capability_id="cap:test", op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=[{"unit_id": "row1", "prestate_digest": "d",
                           "intended_mutation": {"value": "Complete"},
                           "category": "status", "protected_status": False}],
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes", consent_sentence_shown="Apply 1 change.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def test_unmanifested_id_reported_not_recoverable(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            run_enveloped_operation(env, op, _receipt(op), _FieldWriteClient(store),
                                    read_only_client=_FieldReadOnlyClient(store),
                                    envelope_dir=d, ledger_dir=d)
            report = report_run_recoverability(
                "run-e2e", candidate_unit_ids=["row1", "ghost-never-applied"],
                envelope_dir=d)
            self.assertEqual(report["per_id"]["row1"], RECOVERABLE_BY_SYSTEM)
            self.assertEqual(report["per_id"]["ghost-never-applied"],
                             NOT_RECOVERABLE_BY_SYSTEM)
            self.assertEqual(report["counts"]["recoverable_by_system"], 1)
            self.assertEqual(report["counts"]["not_recoverable_by_system"], 1)

    def test_absent_envelope_reports_all_not_recoverable(self):
        with tempfile.TemporaryDirectory() as d:
            report = report_run_recoverability(
                "never-minted", candidate_unit_ids=["a", "b"], envelope_dir=d)
            self.assertEqual(report["per_id"]["a"], NOT_RECOVERABLE_BY_SYSTEM)
            self.assertEqual(report["per_id"]["b"], NOT_RECOVERABLE_BY_SYSTEM)
            self.assertEqual(report["counts"]["recoverable_by_system"], 0)

    def test_recoverability_does_not_gate_on_verification_status(self):
        # Controller decision Q2: recoverability and verification are separate
        # axes. Without a read-only client the tranche is honestly recorded
        # applied_not_verified (never verified) -- but the unit is still
        # recoverable_by_system (Gmail-Trash-style: prestate is the restore
        # basis regardless of whether the write was independently verified).
        # Gating recoverability on verified would report zero recoverable for
        # the estate's real evidence, which is exactly the F-81 failure mode.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            updated, result = run_enveloped_operation(
                env, op, _receipt(op), _FieldWriteClient(store),
                envelope_dir=d, ledger_dir=d)  # no read-only client
            self.assertEqual(result.status, "written")
            self.assertEqual(updated.tranches[0].verification_status,
                             "applied_not_verified")
            report = report_run_recoverability(
                "run-e2e", candidate_unit_ids=["row1"], envelope_dir=d)
            self.assertEqual(report["per_id"]["row1"], RECOVERABLE_BY_SYSTEM)

    def test_irreversible_op_reports_not_recoverable_even_when_applied(self):
        # Controller decision Q1(c): recoverability requires the op be
        # reversible (ceiling.recovery_tier) -- an applied, reviewed id under
        # an IRREVERSIBLE-tier run must never be reported recoverable_by_system.
        irr_kind = "_env_recoverability_irreversible_probe"
        contracts_mod.OPERATION_CONTRACTS[irr_kind] = OperationContract(
            op_kind=irr_kind, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="irreversible_external",
            read_only_scope="fixture.readonly")
        register_read_facade(irr_kind, _FieldReadFacade)
        register_adapter(irr_kind, _FieldAdapter())
        try:
            with tempfile.TemporaryDirectory() as d:
                mint = mint_run_envelope(
                    run_id="run-irr", capability_id="cap:test", op_kind=irr_kind,
                    contract_hash="ch", implementation_hash="ih",
                    reviewed_set=[{"unit_id": "row1", "prestate_digest": "d",
                                   "intended_mutation": {"value": "Complete"},
                                   "category": "status", "protected_status": False}],
                    population_count=50, stratification_summary={},
                    operator_approval_verbatim="yes", consent_sentence_shown="Apply 1 change.",
                    approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
                self.assertTrue(mint.accepted, mint.reason)
                self.assertEqual(mint.envelope.ceiling.recovery_tier, "irreversible")
                store = {"row1": {"value": "Open"}}
                op = Operation(surface="fixture_surface", op_kind=irr_kind,
                               batch_id="e2e-1",
                               params={"rows": [{"row_id": "row1", "intended_value": "Complete"}]})
                run_enveloped_operation(
                    mint.envelope, op, _receipt(op), _FieldWriteClient(store),
                    read_only_client=_FieldReadOnlyClient(store),
                    envelope_dir=d, ledger_dir=d)
                report = report_run_recoverability(
                    "run-irr", candidate_unit_ids=["row1"], envelope_dir=d)
                self.assertEqual(report["per_id"]["row1"], NOT_RECOVERABLE_BY_SYSTEM)
                self.assertEqual(report["counts"]["recoverable_by_system"], 0)
        finally:
            contracts_mod.OPERATION_CONTRACTS.pop(irr_kind, None)
            unregister_adapter(irr_kind)
            unregister_read_facade(irr_kind)

    def test_finalized_run_still_reports_honest_recoverability(self):
        # Recoverability must not gate on the WAL lifecycle state -- a
        # FINALIZED run's durable records are still reportable (this is
        # exactly when an operator would ask "what can still be undone?").
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            run_enveloped_operation(env, op, _receipt(op), _FieldWriteClient(store),
                                    read_only_client=_FieldReadOnlyClient(store),
                                    envelope_dir=d, ledger_dir=d)
            finalize_run("run-e2e", envelope_dir=d)
            report = report_run_recoverability(
                "run-e2e", candidate_unit_ids=["row1"], envelope_dir=d)
            self.assertEqual(report["run_state"], RUN_STATE_FINALIZED)
            self.assertEqual(report["per_id"]["row1"], RECOVERABLE_BY_SYSTEM)

    def test_default_candidate_set_is_reviewed_union_applied(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            run_enveloped_operation(env, op, _receipt(op), _FieldWriteClient(store),
                                    read_only_client=_FieldReadOnlyClient(store),
                                    envelope_dir=d, ledger_dir=d)
            report = report_run_recoverability("run-e2e", envelope_dir=d)
            self.assertEqual(report["per_id"], {"row1": RECOVERABLE_BY_SYSTEM})
            self.assertEqual(report["counts"]["reviewed"], 1)
            self.assertEqual(report["counts"]["applied"], 1)

    def test_partial_candidate_set_keeps_count_families_internally_consistent(self):
        # D5 review Fix 1 (Important): recoverable_by_system/
        # not_recoverable_by_system (and verified/applied_not_verified) must
        # be counted over the SAME query set as reviewed/applied -- never
        # over the whole envelope. Before the fix, `reviewed`/`applied` were
        # whole-envelope counts while the recoverability/verification counts
        # were query-scoped, so a partial `candidate_unit_ids` query produced
        # an internally-inconsistent counts object (e.g. reviewed=5 alongside
        # recoverable=1/not_recoverable=1 for a 2-id query) -- misleading for
        # a feature whose whole purpose is trustworthy reporting.
        with tempfile.TemporaryDirectory() as d:
            reviewed = [
                {"unit_id": f"row{i}", "prestate_digest": f"d{i}",
                 "intended_mutation": {"value": "Complete"},
                 "category": "status", "protected_status": False}
                for i in range(5)
            ]
            mint = mint_run_envelope(
                run_id="run-partial", capability_id="cap:test", op_kind=self.OP_KIND,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=reviewed, population_count=50, stratification_summary={},
                operator_approval_verbatim="yes", consent_sentence_shown="Apply changes.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
            self.assertTrue(mint.accepted, mint.reason)
            env = mint.envelope
            store = {f"row{i}": {"value": "Open"} for i in range(5)}
            # Apply only 3 of the 5 reviewed rows (row0, row1, row2).
            op = Operation(
                surface="fixture_surface", op_kind=self.OP_KIND, batch_id="e2e-1",
                params={"rows": [{"row_id": f"row{i}", "intended_value": "Complete"}
                                 for i in range(3)]})
            run_enveloped_operation(env, op, _receipt(op), _FieldWriteClient(store),
                                    read_only_client=_FieldReadOnlyClient(store),
                                    envelope_dir=d, ledger_dir=d)

            # Query a PARTIAL candidate set of 2 ids: row0 (reviewed + applied)
            # and row3 (reviewed but never applied) -- out of a whole envelope
            # that reviewed 5 and applied 3.
            report = report_run_recoverability(
                "run-partial", candidate_unit_ids=["row0", "row3"], envelope_dir=d)
            counts = report["counts"]
            # Invariant: recoverable + not_recoverable == the number of ids
            # actually classified in THIS query, regardless of the larger
            # whole-envelope sets.
            self.assertEqual(
                counts["recoverable_by_system"] + counts["not_recoverable_by_system"], 2)
            self.assertEqual(counts["recoverable_by_system"], 1)      # row0 only
            self.assertEqual(counts["not_recoverable_by_system"], 1)  # row3 never applied
            # reviewed/applied are now scoped to the SAME query set as the
            # recoverable/not_recoverable family above.
            self.assertEqual(counts["reviewed"], 2)   # row0 + row3 both reviewed
            self.assertEqual(counts["applied"], 1)    # only row0 was applied
            # Whole-envelope figures remain available as run-level context,
            # under visibly-distinct *_total names so no consumer can assume
            # cross-family summation.
            self.assertEqual(counts["reviewed_total"], 5)
            self.assertEqual(counts["applied_total"], 3)

    def test_tampered_envelope_reviewed_set_digest_reports_not_recoverable(self):
        # D5 review Fix 2 (Minor, cheap): _envelope_is_durable must treat a
        # mismatched reviewed_set_digest as non-durable, the same way
        # is_spendable() does -- a run whose on-disk envelope was tampered (or
        # corrupted) must never report its applied ids recoverable, even
        # though a tranche recorded a real apply.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            store = {"row1": {"value": "Open"}}
            op = self._op()
            run_enveloped_operation(env, op, _receipt(op), _FieldWriteClient(store),
                                    read_only_client=_FieldReadOnlyClient(store),
                                    envelope_dir=d, ledger_dir=d)
            env_path = Path(d) / "run-e2e.json"
            raw = json.loads(env_path.read_text())
            raw["reviewed_set_digest"] = "deadbeef_not_the_real_digest"
            env_path.write_text(json.dumps(raw), encoding="utf-8")

            report = report_run_recoverability(
                "run-e2e", candidate_unit_ids=["row1"], envelope_dir=d)
            self.assertEqual(report["per_id"]["row1"], NOT_RECOVERABLE_BY_SYSTEM)
            self.assertEqual(report["counts"]["recoverable_by_system"], 0)
            self.assertEqual(report["counts"]["not_recoverable_by_system"], 1)


# ===========================================================================
# I-3 — aggregate Knob B ceiling enforced in the run path, composing with the
# per-op cap, applying even to a REVERSIBLE op the write gate does not cap
# ===========================================================================

class _MultiRowFieldAdapter:
    """Plans one effect unit per row in params['rows'] — so a single op applies
    n_units = len(rows), exercising the aggregate ceiling across chunks."""

    def plan(self, params):
        params = params or {}
        return [EffectUnit(unit_id=r["row_id"], target_ref=r)
                for r in params.get("rows", [])]

    def apply_one(self, raw_client, unit):
        raw_client.write_row(unit.unit_id, unit.target_ref["intended_value"])

    def undo_one(self, raw_client, unit):
        pass

    def verify_one(self, observer, unit):
        observed = observer.read_row(unit.unit_id)
        return {"value": observed.get("value"),
                "intended_value": unit.target_ref["intended_value"]}

    def verify_apply_landed(self, evidence):
        return evidence.poststate.get("value") == evidence.poststate.get("intended_value")


class TestI3AggregateCeilingComposesWithPerOpCap(unittest.TestCase):

    OP_KIND = "_env_agg_field_probe"

    def setUp(self):
        # reversible_external -> the write gate does NOT cap it (not gated), so the
        # aggregate ceiling is the ONLY blast-radius bound: proves reversible bulk
        # is bounded by the envelope even though the per-op gate lets it through.
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="reversible_external", read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _MultiRowFieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _op_n_rows(self, n):
        rows = [{"row_id": f"row{i}", "intended_value": "Complete"} for i in range(n)]
        return Operation(surface="fixture_surface", op_kind=self.OP_KIND,
                         batch_id="agg-1", params={"rows": rows})

    def _mint(self, d):
        # population 50, reversible -> Knob B ceiling clamps to the floor (25).
        # The frozen reviewed_set carries every row id run_chunk() will ever
        # plan (row0..row9, applied repeatedly across chunks) — apply-by-id
        # (Task 5) requires every planned unit to be a member of this set, so
        # this fixture must name them all, not just one, to keep exercising
        # the aggregate-ceiling behavior this test targets.
        reviewed = [{"unit_id": f"row{i}", "prestate_digest": "d",
                    "intended_mutation": {"value": "Complete"},
                    "category": "status", "protected_status": False}
                   for i in range(10)]
        return mint_run_envelope(
            run_id="run-agg", capability_id="cap:test", op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=reviewed,
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes", consent_sentence_shown="Apply changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d).envelope

    def test_aggregate_ceiling_refuses_bulk_that_each_chunk_passes_per_op(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            self.assertEqual(env.ceiling.granted_this_approval, 25)
            store = {f"row{i}": {"value": "Open"} for i in range(10)}

            def run_chunk():
                # A fresh op + fresh clients each chunk (the F-39-shaped driver);
                # the aggregate persists on disk across chunks via the same window.
                op = self._op_n_rows(10)
                return run_enveloped_operation(
                    env, op, _receipt(op), _FieldWriteClient(store),
                    read_only_client=_FieldReadOnlyClient(store),
                    envelope_dir=d, ledger_dir=d)

            _, r1 = run_chunk()   # aggregate 0 -> 10
            _, r2 = run_chunk()   # aggregate 10 -> 20
            _, r3 = run_chunk()   # aggregate 20 + 10 = 30 > 25 -> refused
            self.assertEqual(r1.status, "written")
            self.assertEqual(r2.status, "written")
            self.assertEqual(r3.status, "refused",
                             "the aggregate approval ceiling must refuse the chunk that "
                             "would exceed granted_this_approval, even though the "
                             "reversible per-op gate passes every chunk (I-3)")
            self.assertEqual(r3.detail[write_gate_mod.REFUSAL_CONDITION_KEY],
                             write_gate_mod.CONDITION_BLAST_RADIUS_CAP_REACHED)
            # RETARGETED at a STRONGER pin. `gate` was one literal shared by
            # every refusal of this reservation; `ceiling_exceeded` says which of
            # the two limits stopped it, and only the run's approved budget can
            # here -- this op_kind is ungated, so it has no per-operation limit at
            # all, which is the property this test exists for.
            self.assertEqual(r3.detail.get("ceiling_exceeded"),
                             write_gate_mod.CEILING_RUN_APPROVAL)
            self.assertEqual(r3.detail.get("ceiling_limit"), 25)


# ===========================================================================
# THE RUN BUDGET'S OTHER TWO ANSWERS — an unreadable record, and a record whose
# own identity is incomplete
#
# (This section used to say "the aggregate reservation's". There is no reservation
# in the run path any more: the two reserves became ONE transition, in the write
# gate's tail, checking one counter against both named ceilings. The run's approved
# budget is still one of those ceilings and this path is still what names it, so the
# answers below are still reached through this path — but the site the old heading
# named does not exist.)
#
# The write gate has a twin of the first of these and it was tested there. This
# side of the same pair had no test at all, so neither branch had ever been red:
# a mutation removing either one left the whole suite green. What the first
# branch prevents is not a permit -- the run still refuses without it -- it is an
# INCOHERENT refusal: the operator is told how much of the budget is already
# spent, and by how much this operation would exceed it, about a record whose
# numbers could not be read at all. Arithmetic that cannot refuse. So the
# assertions below pin the SENTENCE, not merely that a refusal happened.
# ===========================================================================

class TestTheRunPathAnswersAnUnreadableRecordCoherently(unittest.TestCase):
    """The reservation made under this run's approved budget has three refusal
    answers and they must not be told apart by prose alone: the ceiling was reached,
    the lock is unavailable, and the record could not be read. Only the FIRST has
    arithmetic to report."""

    OP_KIND = "_env_undecodable_probe"
    SURFACE = "fixture_surface"
    CAP_ID = "cap:undecodable_probe"

    # The clauses that belong to the ceiling arm and to no other. A refusal about
    # a record that could not be read may not carry either of them.
    # RETARGETED, and at the same property. These are the clauses that belong to
    # the ceiling arm and to no other. The wording moved because the two copies of
    # this refusal -- the run path's and the write gate's -- became ONE, and the
    # one that survived says "reserved against it" rather than "applied under this
    # run": the count means RESERVED, and the sentence that said "applied" was a
    # separately-recorded false operator-facing claim. The property under test is
    # unchanged: a refusal about a record that could not be read may carry neither.
    _ARITHMETIC = ("have already been reserved against it",
                   "would bring the total to")

    def setUp(self):
        # reversible_external -> not gated by the write gate, so the run's approved
        # budget is the ONLY ceiling in force here and the sentence under test is
        # unambiguously the one answering for that ceiling.
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(), dependency_set=(),
            verifier_set=(), introduces_persistent_binding=False,
            risk_class="reversible_external", read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _FieldReadFacade)
        register_adapter(self.OP_KIND, _MultiRowFieldAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _op(self, n=1):
        rows = [{"row_id": f"row{i}", "intended_value": "Complete"} for i in range(n)]
        return Operation(surface=self.SURFACE, op_kind=self.OP_KIND,
                         batch_id="undec-1", params={"rows": rows})

    def _mint(self, d, run_id="run-undec"):
        reviewed = [{"unit_id": f"row{i}", "prestate_digest": "d",
                     "intended_mutation": {"value": "Complete"},
                     "category": "status", "protected_status": False}
                    for i in range(10)]
        res = mint_run_envelope(
            run_id=run_id, capability_id=self.CAP_ID, op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih", reviewed_set=reviewed,
            population_count=50, stratification_summary={},
            operator_approval_verbatim="yes",
            consent_sentence_shown="Apply changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
        self.assertTrue(res.accepted, res.reason)
        return res.envelope

    def _run(self, env, d, store, n=1):
        op = self._op(n)
        return run_enveloped_operation(
            env, op, _receipt(op), _FieldWriteClient(store),
            read_only_client=_FieldReadOnlyClient(store),
            envelope_dir=d, ledger_dir=d, project_root=d)

    def _ledger(self, env, d):
        return write_gate_mod.PersistentInvocationLedger(
            env.ledger_scope, ledger_dir=d)

    def _seed(self, led, document):
        os.makedirs(os.path.dirname(led.path), exist_ok=True)
        Path(led.path).write_text(json.dumps(document, indent=2) + "\n",
                                  encoding="utf-8")
        return Path(led.path).read_bytes()

    def test_an_unreadable_aggregate_record_refuses_without_inventing_arithmetic(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            self.assertEqual(env.ceiling.granted_this_approval, 25)
            led = self._ledger(env, d)
            # ONE thing wrong with an otherwise well-formed CURRENT-format
            # record: a negative stored amount, which is the corruption that
            # manufactures headroom rather than merely reading as zero.
            before = self._seed(led, {
                "schema": write_gate_mod.LEDGER_SCHEMA_V2,
                "ledger_window_id": env.ledger_scope.window_id,
                "scope": env.ledger_scope.as_payload_scope(),
                "reserved_units": -1000})
            store = {f"row{i}": {"value": "Open"} for i in range(10)}

            _updated, result = self._run(env, d, store)

            # Asserted before anything is indexed, so a guard that stops firing
            # fails on an assertion rather than on a KeyError.
            self.assertEqual(result.status, "refused")
            detail = result.detail
            # RETARGETED: the three arms are no longer emitted by this module.
            # The reservation is ONE transition in the gate's tail, so the refusal
            # comes back through the gate -- and the arms it used to mirror by
            # hand are the same three, in one implementation. `gate` is still a
            # single shared literal that discriminates nothing on its own.
            self.assertEqual(detail.get("gate"), "write_gate_v1")
            self.assertEqual(detail.get(REFUSAL_CONDITION_KEY),
                             write_gate_mod.CONDITION_LEDGER_UNDECODABLE)
            # WHICH of the three answers, as a typed value, over a population of
            # fourteen decoder conditions.
            self.assertEqual(detail.get("ledger_condition"),
                             write_gate_mod.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE)
            # THE SENTENCE HAS TO BE COHERENT. Without the branch under test the
            # run still refuses -- and tells the operator "0 already applied
            # under this run ... bringing the total to 1" against a granted
            # budget of 25, which is arithmetic that cannot refuse, about a
            # record whose numbers were never read.
            reason = detail.get("reason", "")
            for clause in self._ARITHMETIC:
                self.assertNotIn(
                    clause, reason,
                    "a refusal about a record that could not be read must not "
                    "report how much of the budget it says was used")
            self.assertIn("could not be", reason)
            # NOTHING WAS APPLIED and the evidence survives byte-for-byte.
            self.assertEqual(store, {f"row{i}": {"value": "Open"} for i in range(10)})
            self.assertEqual(Path(led.path).read_bytes(), before)
            # AND NO COUNT IS ASSERTED. The record was never read, so there is no
            # before-count to report; a structured 0 here reads as "nothing has
            # been spent" when the file may hold any amount at all.
            self.assertNotIn("units_consumed_before", detail)

    def test_the_ceiling_arm_is_the_only_one_that_reports_a_count(self):
        # THE IMPOSTORS, run against the pins above. All three arms carry the
        # same `gate` literal, so unless they differ in a typed field and in
        # which clauses their sentence carries, the test above is satisfied by
        # any of them.
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            led = self._ledger(env, d)
            store = {f"row{i}": {"value": "Open"} for i in range(10)}
            # A well-formed record already AT the granted budget -> the ceiling.
            self._seed(led, {
                "schema": write_gate_mod.LEDGER_SCHEMA_V2,
                "ledger_window_id": env.ledger_scope.window_id,
                "scope": env.ledger_scope.as_payload_scope(),
                "reserved_units": 25})
            _u, ceiling_result = self._run(env, d, store)
            # The same well-formed record, with no cross-process lock.
            original = write_gate_mod._fcntl
            write_gate_mod._fcntl = None
            try:
                _u, lock_result = self._run(env, d, store)
            finally:
                write_gate_mod._fcntl = original

        for name, res in (("ceiling", ceiling_result), ("lock", lock_result)):
            self.assertEqual(res.status, "refused", name)
            self.assertEqual(res.detail.get("gate"), "write_gate_v1", name)
            self.assertIsNone(res.detail.get("ledger_condition"), name)
        # Only the ceiling arm has a count to report, and only it reports one --
        # and it now also NAMES which ceiling refused, which the shared `gate`
        # literal cannot.
        self.assertEqual(ceiling_result.detail.get("units_consumed_before"), 25)
        self.assertEqual(ceiling_result.detail.get("ceiling_exceeded"),
                         write_gate_mod.CEILING_RUN_APPROVAL)
        self.assertIsNone(lock_result.detail.get("ceiling_exceeded"))
        for clause in self._ARITHMETIC:
            self.assertIn(clause, ceiling_result.detail["reason"])
        # The lock arm read no count at all, so it asserts none -- it used to
        # emit 0 while the file on disk held the real amount.
        self.assertNotIn("units_consumed_before", lock_result.detail)
        for clause in self._ARITHMETIC:
            self.assertNotIn(clause, lock_result.detail["reason"])
        # And the three sentences are three DIFFERENT sentences, so none of the
        # assertions above is quietly measuring one arm twice.
        self.assertEqual(len({ceiling_result.detail["reason"],
                              lock_result.detail["reason"]}), 2)

    def test_a_record_with_an_incomplete_identity_refuses_instead_of_raising(self):
        """The reachable shape: a hand-assembled approval record carrying a BLANK
        identity part whose stored window id agrees with it, so every earlier
        check passes and the window identity refuses to exist. That must reach a
        non-technical operator as a refusal, never as a traceback."""
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            path = Path(d) / "run-undec.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["contract_hash"] = ""
            # Recomputed so the record stays internally consistent: an envelope
            # whose stored window id disagreed with the derived one would be
            # refused earlier, by a different guard, and this test would then be
            # measuring that one instead.
            raw["ledger_window_id"] = derive_ledger_window_id(
                run_id=raw["run_id"], capability_id=raw["capability_id"],
                op_kind=raw["op_kind"], contract_hash="",
                implementation_hash=raw["implementation_hash"],
                reviewed_set_digest=raw["reviewed_set_digest"])
            path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            reloaded = load_run_envelope("run-undec", envelope_dir=d)
            # THE PRECONDITIONS, asserted -- otherwise this test could pass by
            # being refused for one of the earlier reasons instead.
            self.assertTrue(reloaded.is_spendable(),
                            "the fixture must clear every earlier check, or this "
                            "test measures one of those instead")
            self.assertEqual(reloaded.contract_hash, "")
            store = {f"row{i}": {"value": "Open"} for i in range(10)}

            _updated, result = self._run(reloaded, d, store)

            self.assertEqual(result.status, "refused")
            self.assertEqual(result.detail.get("gate"),
                             "run_envelope_ledger_scope")
            # NOTHING APPLIED, and no budget reserved: the refusal is placed
            # before the reservation, so no record was created either.
            self.assertEqual(store, {f"row{i}": {"value": "Open"} for i in range(10)})
            self.assertEqual(
                sorted(p.name for p in Path(d).glob("*.ledger.json")), [])

        # THE IMPOSTOR, differing in exactly one respect: the same fixture with
        # the identity part PRESENT. This gate is one of six the run path emits,
        # so a pin on it is only worth having if the run that should not produce
        # it does not.
        with tempfile.TemporaryDirectory() as d:
            intact = self._mint(d)
            store = {f"row{i}": {"value": "Open"} for i in range(10)}
            _updated, ok = self._run(intact, d, store)
            self.assertEqual(ok.status, "written")
            self.assertNotEqual(ok.detail.get("gate"), "run_envelope_ledger_scope")

    def test_no_refusal_sentence_from_this_path_names_an_internal_field(self):
        """Every sentence the run path hands an operator, checked against the
        module's OWN list of internal names rather than a hand-copied one.

        This is the assertion that was missing: the incomplete-identity refusal
        interpolated the raw construction error, so it printed an internal schema
        field name -- and all six of the identity fields are on that list, so
        every instance of that refusal leaked one."""
        forbidden = tuple(FORBIDDEN_INTERNAL_TERMS)
        # A zero from a scan is as suspect as a zero from a search, so the scan
        # is shown to be capable of seeing a leak, over the very terms at issue.
        self.assertGreaterEqual(len(forbidden), 30)
        planted = "the record's contract_hash is missing"
        self.assertEqual([t for t in forbidden if t in planted], ["contract_hash"])

        sentences = {}
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            led = self._ledger(env, d)
            store = {f"row{i}": {"value": "Open"} for i in range(10)}
            # (1) the unreadable-record arm, on the condition whose own text is
            # built from a construction error: a scope block with a blank field.
            scope_block = dict(env.ledger_scope.as_payload_scope())
            scope_block["contract_hash"] = ""
            self._seed(led, {
                "schema": write_gate_mod.LEDGER_SCHEMA_V2,
                "ledger_window_id": env.ledger_scope.window_id,
                "scope": scope_block,
                "counts": {run_envelope.AGGREGATE_LEDGER_KEY: 1}})
            _u, res = self._run(env, d, store)
            self.assertEqual(res.status, "refused")
            self.assertEqual(res.detail.get("ledger_condition"),
                             write_gate_mod.LEDGER_REFUSAL_SCOPE_MALFORMED)
            sentences["unreadable_record"] = res.detail["reason"]

        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            path = Path(d) / "run-undec.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["contract_hash"] = ""
            raw["ledger_window_id"] = derive_ledger_window_id(
                run_id=raw["run_id"], capability_id=raw["capability_id"],
                op_kind=raw["op_kind"], contract_hash="",
                implementation_hash=raw["implementation_hash"],
                reviewed_set_digest=raw["reviewed_set_digest"])
            path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            reloaded = load_run_envelope("run-undec", envelope_dir=d)
            self.assertTrue(reloaded.is_spendable())
            _u, res = self._run(reloaded, d, {})
            self.assertEqual(res.detail.get("gate"), "run_envelope_ledger_scope")
            sentences["incomplete_identity"] = res.detail["reason"]

        for name, sentence in sentences.items():
            leaked = [t for t in forbidden if t in sentence]
            self.assertEqual(
                leaked, [],
                f"the {name} refusal hands the operator internal schema "
                f"name(s) {leaked}: {sentence}")


# ===========================================================================
# Task 8 (A3 / F-48) — reviewed_set-v2 schema + consent-artifact binding
# (AC-T8a, AC-T8b)
# ===========================================================================

def _v2_reviewed_set(n=3, prefix="row", category="status_change", protected=False):
    """A reviewed_set-v2-shaped set: every entry carries the v2-only marker
    fields (reason_shown, source_snapshot_digest) alongside a unique unit_id."""
    return [
        {"unit_id": f"{prefix}{i}", "reason_shown": f"Change {prefix}{i} to Complete",
         "source_snapshot_digest": f"snap-{prefix}{i}", "category": category,
         "protected_status": protected}
        for i in range(n)
    ]


class TestReviewedSetV2AndArtifactBinding(unittest.TestCase):
    """AC-T8a (consent-artifact binding) + AC-T8b (reviewed_set-v2 versioning
    + anti-downgrade). See run_envelope.py's "reviewed_set schema versioning"
    section for the full rationale."""

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def _mint_v2(self, d, reviewed_set, *, artifact=None, run_id="run-v2",
                op_kind=FIELD_OP, schema=REVIEWED_SET_SCHEMA_V2):
        if artifact is None:
            artifact, _ = render_review_artifact(reviewed_set)
        return mint_run_envelope(
            run_id=run_id, capability_id="cap:test", op_kind=op_kind,
            contract_hash="ch-abc", implementation_hash="ih-abc",
            reviewed_set=reviewed_set, population_count=len(reviewed_set),
            stratification_summary={}, operator_approval_verbatim="yes, apply these",
            consent_sentence_shown="Apply the reviewed set.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d,
            reviewed_set_schema=schema, operator_approved_review_artifact=artifact)

    # --- AC-T8b: versioning ---------------------------------------------

    def test_legacy_v1_caller_without_v2_fields_still_accepted(self):
        # A genuinely legacy, non-triage v1 caller (existing shape: unit_id +
        # prestate_digest, no reason_shown / source_snapshot_digest at all)
        # must keep minting exactly as before -- no schema param at all.
        with tempfile.TemporaryDirectory() as d:
            res = mint_run_envelope(
                run_id="run-legacy", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=_reviewed_set(3), population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply 3 changes.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(res.envelope.reviewed_set_schema, REVIEWED_SET_SCHEMA_V1)

    def test_v2_shaped_set_declared_v1_refuses_anti_downgrade(self):
        # A triage-driven (v2-shaped) reviewed_set declared v1 (or the schema
        # param simply omitted) must REFUSE -- it may not downgrade to skip
        # the v2 checks.
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(3)
            res = mint_run_envelope(
                run_id="run-downgrade", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=reviewed, population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply 3 changes.", envelope_dir=d)
            self.assertFalse(res.accepted)
            self.assertIn("downgrade", res.reason)

            # Explicitly declaring v1 over v2-shaped entries refuses the same way.
            res2 = mint_run_envelope(
                run_id="run-downgrade2", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=reviewed, population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply 3 changes.", envelope_dir=d,
                reviewed_set_schema=REVIEWED_SET_SCHEMA_V1)
            self.assertFalse(res2.accepted)
            self.assertIn("downgrade", res2.reason)

    def test_v2_declared_applies_v2_checks_and_mints(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(3)
            res = self._mint_v2(d, reviewed)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(res.envelope.reviewed_set_schema, REVIEWED_SET_SCHEMA_V2)
            self.assertTrue(res.envelope.review_artifact_digest)

    def test_v2_duplicate_unit_id_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            reviewed[1]["unit_id"] = reviewed[0]["unit_id"]  # duplicate id
            res = self._mint_v2(d, reviewed)
            self.assertFalse(res.accepted)
            self.assertIn("duplicate", res.reason)

    def test_v2_missing_reason_shown_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            reviewed[0]["reason_shown"] = ""
            res = self._mint_v2(d, reviewed)
            self.assertFalse(res.accepted)
            self.assertIn("reason_shown", res.reason)

    def test_v2_missing_source_snapshot_digest_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            del reviewed[0]["source_snapshot_digest"]
            res = self._mint_v2(d, reviewed)
            self.assertFalse(res.accepted)
            self.assertIn("source_snapshot_digest", res.reason)

    # --- AC-T8a: consent-artifact binding --------------------------------

    def test_render_review_artifact_is_deterministic(self):
        reviewed = _v2_reviewed_set(3)
        a1, d1 = render_review_artifact(reviewed)
        a2, d2 = render_review_artifact(reviewed)
        self.assertEqual(a1, a2)
        self.assertEqual(d1, d2)

    def test_matching_artifact_and_reviewed_set_mints_and_records_both_digests(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(3)
            artifact, digest = render_review_artifact(reviewed)
            res = self._mint_v2(d, reviewed, artifact=artifact)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(res.envelope.review_artifact_digest, digest)
            self.assertEqual(res.envelope.reviewed_set_digest,
                             compute_reviewed_set_digest(reviewed))

    def test_mutated_artifact_alone_refuses(self):
        # The reviewed_set is untouched; the text the operator supposedly
        # approved was tampered with independently.
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(3)
            artifact, _ = render_review_artifact(reviewed)
            tampered_artifact = artifact + "\nTAMPERED LINE\n"
            res = self._mint_v2(d, reviewed, artifact=tampered_artifact)
            self.assertFalse(res.accepted)
            self.assertIn("mismatch", res.reason)

    def test_mutated_reviewed_set_alone_refuses(self):
        # The artifact text the operator approved is untouched; the
        # reviewed_set passed to mint was mutated independently (an extra
        # entry snuck in after the operator saw the artifact).
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(3)
            artifact, _ = render_review_artifact(reviewed)
            mutated_reviewed = reviewed + _v2_reviewed_set(1, prefix="sneaked-in-")
            res = self._mint_v2(d, mutated_reviewed, artifact=artifact)
            self.assertFalse(res.accepted)
            self.assertIn("mismatch", res.reason)

    def test_missing_operator_approved_artifact_refuses_for_v2(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            res = mint_run_envelope(
                run_id="run-noartifact", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=reviewed, population_count=100,
                stratification_summary={}, operator_approval_verbatim="yes",
                consent_sentence_shown="Apply.",
                approved_at="2026-07-19T22:45:48Z", envelope_dir=d,
                reviewed_set_schema=REVIEWED_SET_SCHEMA_V2)
            self.assertFalse(res.accepted)
            self.assertIn("operator_approved_review_artifact", res.reason)

    def test_load_round_trips_v2_schema_and_artifact_digest(self):
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            res = self._mint_v2(d, reviewed)
            loaded = load_run_envelope("run-v2", envelope_dir=d)
            self.assertEqual(loaded.reviewed_set_schema, REVIEWED_SET_SCHEMA_V2)
            self.assertEqual(loaded.review_artifact_digest, res.envelope.review_artifact_digest)
            self.assertTrue(loaded.is_spendable())

    def test_tampered_review_artifact_digest_on_disk_is_not_spendable(self):
        # AC-T8a "verify" half: is_spendable() recomputes the artifact digest
        # from the CURRENT on-disk reviewed_set and refuses a stored
        # review_artifact_digest that no longer matches.
        with tempfile.TemporaryDirectory() as d:
            reviewed = _v2_reviewed_set(2)
            self._mint_v2(d, reviewed, run_id="run-tamper")
            env_path = Path(d) / "run-tamper.json"
            raw = json.loads(env_path.read_text())
            raw["review_artifact_digest"] = "deadbeef_not_the_real_digest"
            env_path.write_text(json.dumps(raw), encoding="utf-8")
            tampered = load_run_envelope("run-tamper", envelope_dir=d)
            self.assertFalse(tampered.is_spendable())


# ===========================================================================
# Task D6a (Cut 1.1 Cluster D — F-79/F-80) — run_sanctioned_bulk: the helper
# OWNS the mint so the sanctioned bulk path exposes NO per-batch mint: one
# call = one mint = one run_id = one run-level consent = many tranches.
# ===========================================================================

def _bulk_op_builder(chunk_ids, value="Complete"):
    """The op_builder callback: (chunk_unit_ids) -> Operation. Op-kind-agnostic
    per Q3 — uses the existing FIELD_OP fixture, never a Gmail op."""
    return Operation(
        surface="fixture_surface", op_kind=FIELD_OP, batch_id="bulk-1",
        params={"rows": [{"row_id": uid, "intended_value": value} for uid in chunk_ids]})


class TestRunSanctionedBulk(unittest.TestCase):

    def setUp(self):
        _register_field_contract()
        register_read_facade(FIELD_OP, _FieldReadFacade)
        register_adapter(FIELD_OP, _FieldAdapter())

    def tearDown(self):
        _unregister_field_contract()
        unregister_adapter(FIELD_OP)
        unregister_read_facade(FIELD_OP)

    # -- Step 1 -------------------------------------------------------------

    def test_new_bulk_run_id_is_unique_and_label_prefixed(self):
        a = new_bulk_run_id("inbox promos sweep")
        b = new_bulk_run_id("inbox promos sweep")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("inbox_promos_sweep-"))
        self.assertNotIn("/", a)

    # -- Step 2 ---------------------------------------------------------

    def _fresh_kwargs(self, d, n=6, chunk_size=2, run_label="t2",
                      op_builder=_bulk_op_builder, approved_at="2026-07-19T22:45:48Z"):
        # ledger_dir is a SEPARATE subdirectory from envelope_dir so a test's
        # `glob("*.json")` over the envelope directory sees only the envelope
        # (+ consent-receipt) files, never the persistent ledger's own
        # `<window>.ledger.json`.
        return dict(
            op_builder=op_builder, run_label=run_label, capability_id="cap:test",
            op_kind=FIELD_OP, contract_hash="ch", implementation_hash="ih",
            reviewed_set=_reviewed_set(n), operator_approval_verbatim="yes apply these",
            consent_sentence_shown=f"Apply {n}.", approved_at=approved_at,
            chunk_size=chunk_size, envelope_dir=d,
            ledger_dir=os.path.join(d, "ledger"), receipt_dir=d)

    def test_fresh_bulk_mints_once_applies_all_chunks_and_finalizes(self):
        with tempfile.TemporaryDirectory() as d:
            store = {f"row{i}": {"value": "Open"} for i in range(6)}
            summary = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=6, chunk_size=2),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(summary.completed, summary.refusal_reason)
            self.assertTrue(summary.finalized)
            self.assertEqual(set(summary.applied_unit_ids), {f"row{i}" for i in range(6)})
            # exactly ONE envelope file on disk (glob minus the consent-receipt file).
            json_files = [p for p in Path(d).glob("*.json")
                         if not p.name.endswith(".consent_receipt.json")]
            self.assertEqual(len(json_files), 1)
            self.assertEqual(json_files[0].stem, summary.run_id)
            env = load_run_envelope(summary.run_id, envelope_dir=d)
            self.assertEqual(env.run_state, RUN_STATE_FINALIZED)
            self.assertEqual(len(env.tranches), 3)   # 6 rows / chunk_size 2

    def test_fresh_bulk_refuses_when_approved_at_absent(self):
        # F-80/D3 guard survives the helper: never default to a machine time.
        with tempfile.TemporaryDirectory() as d:
            kwargs = self._fresh_kwargs(d, n=6, chunk_size=2)
            kwargs["approved_at"] = None
            summary = run_sanctioned_bulk(**kwargs)
            self.assertTrue(summary.refused)
            self.assertIn("operator-utterance", (summary.refusal_reason or "").lower())
            self.assertEqual(list(Path(d).glob("*.json")), [])  # nothing minted

    # -- Step 3 -----------------------------------------------------------

    def test_bulk_run_has_exactly_one_consent_receipt_and_no_per_chunk_consent(self):
        with tempfile.TemporaryDirectory() as d:
            store = {f"row{i}": {"value": "Open"} for i in range(6)}
            summary = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=6, chunk_size=2),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(summary.completed, summary.refusal_reason)
            # ONE consent artifact for the whole run -- never a per-chunk consent.
            receipt_files = list(Path(d).glob("*.consent_receipt.json"))
            self.assertEqual(len(receipt_files), 1)

            op = _bulk_op_builder(("row0", "row1"))
            receipt = _op_receipt(op)
            self.assertEqual(set(receipt.keys()), {"approved_operation_digest", "expires_at"})
            self.assertNotIn("operator_confirmation", receipt)
            self.assertEqual(receipt["approved_operation_digest"], op.digest())

    # -- Step 4 -------------------------------------------------------------

    def test_resume_without_fresh_consent_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            n = 30  # > the Knob B floor (25) -> the aggregate ceiling refuses a later chunk.
            store = {f"row{i}": {"value": "Open"} for i in range(n)}
            summary = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=n, chunk_size=5),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(summary.refused)
            self.assertFalse(summary.finalized)
            env_before = load_run_envelope(summary.run_id, envelope_dir=d)
            tranche_count_before = len(env_before.tranches)
            self.assertGreaterEqual(tranche_count_before, 1)

            resumed = run_sanctioned_bulk(
                op_builder=_bulk_op_builder, resume_run_id=summary.run_id, chunk_size=5,
                envelope_dir=d, ledger_dir=os.path.join(d, "ledger"), receipt_dir=d,
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(resumed.refused)
            self.assertIn("fresh", (resumed.refusal_reason or "").lower())
            env_after = load_run_envelope(summary.run_id, envelope_dir=d)
            self.assertEqual(len(env_after.tranches), tranche_count_before)

    def test_resume_with_fresh_consent_skips_applied_and_completes(self):
        with tempfile.TemporaryDirectory() as d:
            store = {f"row{i}": {"value": "Open"} for i in range(4)}
            calls = {"n": 0}

            def flaky_builder(chunk_ids):
                # Simulate a crash-like interruption: the SECOND chunk this
                # process attempts diverges from the frozen reviewed set (as
                # a killed-and-regenerated loop might), so the first chunk's
                # tranche lands durably but the run stops without finalizing.
                calls["n"] += 1
                if calls["n"] == 2:
                    return Operation(
                        surface="fixture_surface", op_kind=FIELD_OP, batch_id="bulk-1",
                        params={"rows": [{"row_id": "not-a-reviewed-row",
                                          "intended_value": "Complete"}]})
                return _bulk_op_builder(chunk_ids)

            first = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=4, chunk_size=2, run_label="t4b",
                                     op_builder=flaky_builder),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(first.refused)
            self.assertFalse(first.finalized)
            self.assertEqual(set(first.applied_unit_ids), {"row0", "row1"})

            resumed = run_sanctioned_bulk(
                op_builder=_bulk_op_builder, resume_run_id=first.run_id, chunk_size=2,
                fresh_operator_approval_verbatim="yes, continue for real",
                fresh_approved_at="2026-07-19T23:10:00Z", now_iso="2026-07-19T23:10:00Z",
                envelope_dir=d, ledger_dir=os.path.join(d, "ledger"), receipt_dir=d,
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(resumed.completed, resumed.refusal_reason)
            self.assertIn("row0", resumed.skipped_already_applied)
            self.assertIn("row1", resumed.skipped_already_applied)
            self.assertEqual(set(resumed.applied_unit_ids), {"row2", "row3"})

    # -- Step 5 -------------------------------------------------------------

    def test_chunk_refusal_stops_and_does_not_finalize(self):
        with tempfile.TemporaryDirectory() as d:
            store = {}

            def divergent_builder(chunk_ids):
                return Operation(
                    surface="fixture_surface", op_kind=FIELD_OP, batch_id="bulk-1",
                    params={"rows": [{"row_id": "not-reviewed", "intended_value": "Complete"}]})

            summary = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=3, chunk_size=3, run_label="t5a",
                                     op_builder=divergent_builder),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(summary.refused)
            self.assertFalse(summary.finalized)
            self.assertFalse(summary.completed)
            env = load_run_envelope(summary.run_id, envelope_dir=d)
            self.assertNotEqual(env.run_state, RUN_STATE_FINALIZED)
            self.assertTrue(summary.recoverability)

    def test_resume_of_finalized_run_is_idempotent_noop(self):
        with tempfile.TemporaryDirectory() as d:
            store = {f"row{i}": {"value": "Open"} for i in range(3)}
            first = run_sanctioned_bulk(
                **self._fresh_kwargs(d, n=3, chunk_size=3, run_label="t5b"),
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(first.completed, first.refusal_reason)
            self.assertTrue(first.finalized)
            tranche_count = len(load_run_envelope(first.run_id, envelope_dir=d).tranches)

            resumed = run_sanctioned_bulk(
                op_builder=_bulk_op_builder, resume_run_id=first.run_id, chunk_size=3,
                envelope_dir=d, ledger_dir=os.path.join(d, "ledger"), receipt_dir=d,
                client=_FieldWriteClient(store), read_only_client=_FieldReadOnlyClient(store))
            self.assertTrue(resumed.completed)
            self.assertTrue(resumed.finalized)
            self.assertFalse(resumed.refused)
            self.assertEqual(
                len(load_run_envelope(first.run_id, envelope_dir=d).tranches), tranche_count)
            self.assertTrue(resumed.recoverability)

    # -- D6a review fixes ----------------------------------------------------

    def test_completed_agrees_with_finalized_even_when_finalize_fails(self):
        # Fix 1: `completed` must be DERIVED from the run's ACTUAL finalized
        # state, never hardcoded True on the full-completion path.
        # `finalize_run` genuinely returns a NON-finalized envelope when the
        # loaded envelope turns out non-spendable -- simulate exactly that by
        # patching `finalize_run` to return an EXECUTING (not FINALIZED)
        # envelope, and assert `completed` never disagrees with `finalized`.
        with tempfile.TemporaryDirectory() as d:
            store = {f"row{i}": {"value": "Open"} for i in range(3)}
            kwargs = self._fresh_kwargs(d, n=3, chunk_size=3, run_label="t6a")
            non_finalized = RunEnvelope(
                run_id="placeholder", capability_id="cap:test", op_kind=FIELD_OP,
                contract_hash="ch", implementation_hash="ih",
                reviewed_set=(), reviewed_set_digest="", population_count=0,
                stratification_summary={}, ceiling=None, consent=None,
                evidence_policy={}, tranches=(), run_state=RUN_STATE_EXECUTING)
            with mock.patch("external_write.run_envelope.finalize_run",
                             return_value=non_finalized):
                summary = run_sanctioned_bulk(
                    **kwargs, client=_FieldWriteClient(store),
                    read_only_client=_FieldReadOnlyClient(store))
            self.assertFalse(summary.finalized)
            self.assertEqual(summary.completed, summary.finalized)
            self.assertFalse(summary.completed)

    def test_applied_unit_ids_reflect_tranche_ground_truth_not_requested_ids(self):
        # Fix 2: `applied_unit_ids` must be read back from the envelope's
        # DURABLE tranche records (ground truth), never assumed from the
        # requested chunk_ids -- consistent with D5's "durable-records-only"
        # principle. Simulate a `run_enveloped_operation` that reports
        # "written" for the whole chunk but whose durable tranche covers
        # FEWER ids than were requested -- the summary must report the
        # ground-truth id, not the full requested chunk.
        def _partial_landing(env, op, receipt, client, **kw):
            requested_ids = tuple(r["row_id"] for r in op.params["rows"])
            landed_id = requested_ids[0]
            tranche = Tranche(
                applied_unit_ids=(landed_id,),
                per_unit_result={landed_id: {"status": "verified"}},
                verification_status="verified")
            updated = append_tranche(env, tranche, envelope_dir=kw.get("envelope_dir"))
            return updated, Result(status="written", detail={})

        with tempfile.TemporaryDirectory() as d:
            kwargs = self._fresh_kwargs(d, n=2, chunk_size=2, run_label="t6b")
            with mock.patch("external_write.run_envelope.run_enveloped_operation",
                             side_effect=_partial_landing):
                summary = run_sanctioned_bulk(**kwargs)
            self.assertTrue(summary.completed, summary.refusal_reason)
            self.assertEqual(set(summary.applied_unit_ids), {"row0"})


# ===========================================================================
# Orphaned-run enumerator (V15-3c) — read-only survey of run-envelope files
# on disk, feeding a later aggregate health-status object + a future cleanup
# feature. Purely additive.
# ===========================================================================

class TestEnumerateRunEnvelopes(unittest.TestCase):
    def test_enumerator_lists_nonfinalized_and_flags_old_format(self):
        with tempfile.TemporaryDirectory() as d:
            env_dir = os.path.join(d, "security", "run_envelopes")
            os.makedirs(env_dir)
            # a finalized run (must be excluded from nonfinalized_runs)
            self._write_raw(env_dir, "run-final", {
                "schema": "run_envelope-v1", "run_id": "run-final",
                "capability_id": "cap_a", "run_state": "finalized",
                "minted_at": "2026-07-20T00:00:00Z", "tranches": []})
            # an executing run (nonfinalized)
            self._write_raw(env_dir, "run-exec", {
                "schema": "run_envelope-v1", "run_id": "run-exec",
                "capability_id": "cap_a", "run_state": "executing",
                "minted_at": "2026-07-21T00:00:00Z",
                "tranches": [{"tranche_id": 1}]})
            # an old-format run: no run_state key, has tranches -> resolves executing
            self._write_raw(env_dir, "run-old", {
                "schema": "run_envelope-v1", "run_id": "run-old",
                "capability_id": "cap_b",
                "minted_at": "2026-07-19T00:00:00Z",
                "tranches": [{"tranche_id": 1}]})
            # a consent receipt sharing the dir MUST be ignored
            self._write_raw(env_dir, "run-exec.consent_receipt", {"any": "thing"})

            summaries = run_envelope.nonfinalized_runs(d)
            by_id = {s.run_id: s for s in summaries}
            self.assertEqual(set(by_id), {"run-exec", "run-old"})
            self.assertEqual(by_id["run-exec"].run_state, "executing")
            self.assertTrue(by_id["run-exec"].raw_had_run_state)
            self.assertEqual(by_id["run-old"].run_state, "executing")
            self.assertFalse(by_id["run-old"].raw_had_run_state)
            self.assertEqual(by_id["run-old"].capability_id, "cap_b")

    def test_missing_envelope_dir_returns_empty(self):
        # Common fresh-project case: no security/run_envelopes subdir has
        # ever been created. Must fail-soft to [] rather than raise.
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_envelope.nonfinalized_runs(d), [])

    def _write_raw(self, env_dir, safe_id, obj):
        with open(os.path.join(env_dir, f"{safe_id}.json"), "w", encoding="utf-8") as fh:
            json.dump(obj, fh)


class TestTheEnvelopesIdentityIsBoundToTheOperationItRuns(unittest.TestCase):
    """The approval record's own identity is bound to the operation actually being
    carried out, before any of the approved budget is reserved.

    An approval record names ONE capability and ONE kind of change -- the two the
    operator was shown and the ceremony recorded. Both are inputs to the derived
    window the blast-radius count is kept under, so both are tamper-evident on the
    record itself; neither was ever compared against the operation the run then
    carried out. The two harms that opens are different:

      * A DIFFERENT KIND OF CHANGE, applied to the very units the operator
        reviewed. Everything downstream keys the classification off the
        operation's own kind -- which contract applies, which risk class, whether
        the write is gated at all -- so an approval given for one change could
        carry out another, harsher one on the same reviewed items and spend the
        budget the operator granted for the first.
      * A RECORD IN ANOTHER CAPABILITY'S NAME. The write gate selects the
        descriptor that authorizes a live write by capability identity, so a run
        recorded under a capability with a more permissive record borrows that
        record's acceptance and its limit.

    The second check compares the recorded identity against what THAT identity's
    own module declares it does -- an operation carries no capability identity of
    its own, so the kind of change the capability declares is the only join
    available. Which module answers is chosen by the record on disk, never by the
    operation, which is what stops it being a value compared against itself.
    """

    OP_KIND = "_env_identity_binding_probe"
    OTHER_OP_KIND = "_env_identity_binding_other_probe"
    SURFACE = "a_shared_place"
    CAP_ID = "binding_capability"

    def setUp(self):
        for op_kind in (self.OP_KIND, self.OTHER_OP_KIND):
            contracts_mod.OPERATION_CONTRACTS[op_kind] = OperationContract(
                op_kind=op_kind, writes=("Status",), produces=(), dependency_set=(),
                verifier_set=(), introduces_persistent_binding=False,
                risk_class="irreversible_external", requires_accepted_phase=True,
                blast_radius_cap=25, read_only_scope="fixture.readonly")
            register_read_facade(op_kind, _FieldReadFacade)
            register_adapter(op_kind, _FieldAdapter())

    def tearDown(self):
        for op_kind in (self.OP_KIND, self.OTHER_OP_KIND):
            contracts_mod.OPERATION_CONTRACTS.pop(op_kind, None)
            unregister_adapter(op_kind)
            unregister_read_facade(op_kind)

    # -- fixtures ---------------------------------------------------------

    def _capability_module(self, d, *, capability_id, op_kind, surface=None,
                           declare_op_kind=True):
        """Write the capability module `capability_id` names, on disk, as a real
        operator project has it. Its own id gives it its own module name, so no
        test here can be answered out of the import cache by a module another
        test wrote."""
        caps = Path(d) / "agents" / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        stem = "{0}_capability".format(capability_id)
        body = 'SURFACE = "{0}"\n'.format(
            self.SURFACE if surface is None else surface)
        if declare_op_kind:
            body = 'OP_KIND = "{0}"\n'.format(op_kind) + body
        (caps / (stem + ".py")).write_text(body, encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        self.addCleanup(
            lambda p=str(caps): sys.path.remove(p) if p in sys.path else None)

    def _units(self, n=2):
        return [{"unit_id": f"row{i}", "prestate_digest": "d",
                 "intended_mutation": {"value": "Complete"},
                 "category": "status", "protected_status": False}
                for i in range(n)]

    def _mint(self, d, *, capability_id, op_kind, run_id="run-binding", n=2):
        result = mint_run_envelope(
            run_id=run_id, capability_id=capability_id, op_kind=op_kind,
            contract_hash="ch", implementation_hash="ih",
            reviewed_set=self._units(n), population_count=n,
            stratification_summary={}, operator_approval_verbatim="yes",
            consent_sentence_shown=f"Apply {n} changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d, floor=n)
        self.assertIsNotNone(result.envelope, result.reason)
        return result.envelope

    def _op(self, op_kind, *, n=2, surface=None, batch_id="binding"):
        return Operation(
            surface=self.SURFACE if surface is None else surface,
            op_kind=op_kind, batch_id=batch_id,
            params={"rows": [{"row_id": f"row{i}", "intended_value": "Complete"}
                             for i in range(n)]})

    def _entry(self, entry_id):
        return {"id": entry_id, "name": entry_id, "action_class": "delete",
                "risk_class": "irreversible_external", "recovery_profile_ref": None,
                "declared_test_target": "copy", "blast_radius_cap": 25,
                "accepted": True}

    def _run(self, d, env, op, descriptor_set, *, store=None):
        store = {f"row{i}": {"value": "Open"} for i in range(2)} \
            if store is None else store
        client = _FieldWriteClient(store)
        updated, result = run_enveloped_operation(
            env, op, _receipt(op), client,
            read_only_client=_FieldReadOnlyClient(store),
            descriptor_set=descriptor_set, envelope_dir=d, ledger_dir=d,
            project_root=d)
        return updated, result, client

    def _aggregate_consumed(self, d, env):
        led = write_gate_mod.PersistentInvocationLedger(
            env.ledger_scope, ledger_dir=d)
        return led.reserved_units

    # -- the operation's KIND, against the record on disk ------------------

    def test_an_operation_of_a_kind_the_record_never_approved_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OTHER_OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["gate"],
                             run_envelope.OPERATION_IDENTITY_GATE)
            self.assertEqual(result.detail["binding"], "op_kind_mismatch")
            self.assertEqual(result.detail["approved_op_kind"], self.OP_KIND)
            self.assertEqual(result.detail["running_op_kind"], self.OTHER_OP_KIND)
            self.assertEqual(client.write_calls, [])

    def test_the_positive_control_writes_when_the_kind_is_the_approved_one(self):
        # Same fixture in every respect but the operation's kind -- so the refusal
        # above cannot be coming from anything else in the fixture.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(len(client.write_calls), 2)

    def test_the_kind_is_read_from_the_DISK_record_not_the_passed_one(self):
        # The caller's in-memory record says this run was approved for the kind
        # the operation names. The record on disk says otherwise, and that is the
        # one the ceremony wrote.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND)
            passed = dataclasses.replace(env, op_kind=self.OTHER_OP_KIND)
            self.assertEqual(passed.op_kind, self.OTHER_OP_KIND)
            _u, result, client = self._run(
                d, passed, self._op(self.OTHER_OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["binding"], "op_kind_mismatch")
            self.assertEqual(result.detail["approved_op_kind"], self.OP_KIND)
            self.assertEqual(client.write_calls, [])

    def test_the_refusal_spends_none_of_the_approved_budget(self):
        # The budget is exactly the size of one legitimate run. The mismatched
        # run is attempted FIRST; if it had reserved before refusing, the
        # legitimate run that follows would have nothing left and would refuse on
        # the aggregate ceiling instead of writing.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND)
            self.assertEqual(env.ceiling.granted_this_approval, 2)
            _u, refused, _c = self._run(
                d, env, self._op(self.OTHER_OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(refused.status, "refused", refused.detail)
            # WHY it refused. Bare "it refused" cannot tell this cause from any
            # other the same call can produce. This refusal carries no gate
            # condition token -- no gate condition produced it -- so the reason
            # it does carry is what identifies it.
            self.assertIn('this run was approved for', refused.detail["reason"])
            self.assertEqual(self._aggregate_consumed(d, env), 0)
            _u2, result, client = self._run(
                d, env, self._op(self.OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(len(client.write_calls), 2)
            self.assertEqual(self._aggregate_consumed(d, env), 2)

    # -- the recorded CAPABILITY, against what that capability declares ----

    def test_a_run_recorded_under_a_capability_that_makes_another_change_refuses(self):
        # The record names `identity_borrowed`, whose accepted descriptor would
        # authorize this write -- but that capability declares it makes a
        # DIFFERENT kind of change, so this operation is not its.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id="identity_borrowed",
                                    op_kind=self.OTHER_OP_KIND)
            env = self._mint(d, capability_id="identity_borrowed",
                             op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND),
                [self._entry("identity_borrowed")])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["gate"],
                             run_envelope.OPERATION_IDENTITY_GATE)
            self.assertEqual(result.detail["binding"],
                             "capability_op_kind_mismatch")
            self.assertEqual(result.detail["capability_id"], "identity_borrowed")
            self.assertEqual(result.detail["declared_op_kind"], self.OTHER_OP_KIND)
            self.assertEqual(result.detail["running_op_kind"], self.OP_KIND)
            self.assertEqual(client.write_calls, [])
            self.assertEqual(self._aggregate_consumed(d, env), 0)

    def test_the_same_run_writes_when_that_capability_declares_this_change(self):
        # Byte-for-byte the fixture above except for the ONE line the capability
        # module declares -- the counterfactual that shows the refusal is this
        # check's and not the descriptor lookup's or the surface binding's.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id="identity_borrowed",
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id="identity_borrowed",
                             op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND),
                [self._entry("identity_borrowed")])
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(len(client.write_calls), 2)

    def test_the_capability_compared_against_is_the_one_the_DISK_record_names(self):
        # Two real capability modules, both with an accepted descriptor. The one
        # the caller's in-memory record names declares this operation's kind; the
        # one the record ON DISK names does not.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id="disk_named_cap",
                                    op_kind=self.OTHER_OP_KIND)
            self._capability_module(d, capability_id="passed_named_cap",
                                    op_kind=self.OP_KIND)
            env = self._mint(d, capability_id="disk_named_cap",
                             op_kind=self.OP_KIND)
            passed = dataclasses.replace(env, capability_id="passed_named_cap")
            _u, result, client = self._run(
                d, passed, self._op(self.OP_KIND),
                [self._entry("disk_named_cap"), self._entry("passed_named_cap")])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["binding"],
                             "capability_op_kind_mismatch")
            self.assertEqual(result.detail["capability_id"], "disk_named_cap")
            self.assertEqual(client.write_calls, [])

    def test_a_capability_that_declares_no_kind_of_change_refuses(self):
        # The capability IS in this project and is silent about what it does.
        # Silence inside the declared set refuses; it does not pass.
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND, declare_op_kind=False)
            env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["gate"],
                             run_envelope.OPERATION_IDENTITY_GATE)
            self.assertEqual(result.detail["binding"],
                             "capability_declares_no_op_kind")
            # The module's own plain-language sentence is CARRIED, not replaced
            # by a generic one -- it names the repair the operator can act on.
            self.assertIn("does not declare what kind of operation it performs",
                          result.detail["reason"])
            self.assertEqual(client.write_calls, [])

    # -- the record's own identity fields must be present ------------------

    def _spendable_with(self, d, *, run_id, capability_id, op_kind):
        """Mint normally, then rewrite the record's identity field on disk and
        re-derive the stored window id so the record is STILL spendable. Without
        the re-derivation the existing tamper check would refuse first and this
        would prove nothing about the binding."""
        env = self._mint(d, capability_id=self.CAP_ID, op_kind=self.OP_KIND,
                         run_id=run_id)
        p = Path(d) / f"{run_id}.json"
        raw = json.loads(p.read_text(encoding="utf-8"))
        raw["capability_id"] = capability_id
        raw["op_kind"] = op_kind
        raw["ledger_window_id"] = derive_ledger_window_id(
            run_id=run_id, capability_id=capability_id, op_kind=op_kind,
            contract_hash=raw["contract_hash"],
            implementation_hash=raw["implementation_hash"],
            reviewed_set_digest=raw["reviewed_set_digest"])
        p.write_text(json.dumps(raw), encoding="utf-8")
        reloaded = load_run_envelope(run_id, envelope_dir=d)
        self.assertTrue(reloaded.is_spendable(),
                        "the rewritten record must still be spendable, or this "
                        "test measures the tamper check rather than the binding")
        return env

    def test_a_record_that_names_no_kind_of_change_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._spendable_with(d, run_id="run-blank-kind",
                                       capability_id=self.CAP_ID, op_kind="")
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["binding"], "record_op_kind_absent")
            self.assertEqual(client.write_calls, [])

    def test_a_record_that_names_no_capability_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            self._capability_module(d, capability_id=self.CAP_ID,
                                    op_kind=self.OP_KIND)
            env = self._spendable_with(d, run_id="run-blank-cap",
                                       capability_id="", op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND), [self._entry(self.CAP_ID)])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["binding"],
                             "record_capability_absent")
            self.assertEqual(client.write_calls, [])

    # -- the scope of the capability half, recorded rather than implied ----

    def test_a_record_naming_no_capability_of_this_project_still_refuses_live(self):
        """RECORDED SCOPE, not an oversight. The capability half of the binding is
        quantified over the capabilities this project actually declares: when the
        record names one that is not here, there is no declaration to compare
        against and this check makes none. Nothing is thereby permitted that a
        live write needed -- the same missing module is what the write gate reads
        the running capability's declared surface from, so the live and
        live-bounded branches refuse there instead. This test exists so that
        second refusal is a pinned property rather than a coincidence.

        HOW IT IS PINNED, AND WHY IT TAKES TWO HALVES. Status + gate + absent
        `binding` establish only that SOME write-gate refusal fired: `gate` is
        one hardcoded literal shared by every refusal this module emits, so it
        carries no discriminating power at all, and an unrelated refusal -- an
        emptied descriptor set, say -- satisfies all three of those assertions
        just as well. A typed field is not automatically a discriminator; what
        matters is how many outcomes could have produced the value asserted.
        So the refusal is anchored to the one condition claimed above, AND the
        control below differs from it in exactly one respect -- the capability
        module is on disk -- and writes. The module's presence is therefore what
        flips the outcome, which is the claim being made.

        The anchor is the write gate's own typed condition key. It replaced a
        reason-text one, which was marked INTERIM in place because at the time no
        typed key told these two refusals apart -- both carried exactly
        `gate`/`op_kind`/`reason`/`risk_class`, and `gate` is one hardcoded
        literal. Every refusal the gate emits now names the condition that
        produced it, so the pin is on that: one token, emitted at one site.
        """
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d, capability_id="absent_from_this_project",
                             op_kind=self.OP_KIND)
            _u, result, client = self._run(
                d, env, self._op(self.OP_KIND),
                [self._entry("absent_from_this_project")])
            self.assertEqual(result.status, "refused", result.detail)
            self.assertIsNone(result.detail.get("binding"),
                              "this refusal is the write gate's, not the "
                              "identity binding's")
            self.assertEqual(result.detail["gate"], "write_gate_v1")
            self.assertEqual(result.detail[REFUSAL_CONDITION_KEY],
                             CONDITION_BOUND_SURFACE_ABSENT,
                             "must be the refusal caused by the missing capability "
                             "module, not any other write-gate refusal")
            self.assertEqual(client.write_calls, [])

        # Control: the identical call with the capability module PRESENT. It
        # differs in exactly one respect and it writes, so the refusal above is
        # produced by the module's absence and by nothing else in this setup.
        with tempfile.TemporaryDirectory() as d2:
            self._capability_module(d2,
                                    capability_id="absent_from_this_project",
                                    op_kind=self.OP_KIND)
            env2 = self._mint(d2, capability_id="absent_from_this_project",
                              op_kind=self.OP_KIND)
            _u2, control, client2 = self._run(
                d2, env2, self._op(self.OP_KIND),
                [self._entry("absent_from_this_project")])
            self.assertEqual(control.status, "written", control.detail)
            self.assertEqual(len(client2.write_calls), 2)


class TestRunStateSpendabilityIsAPositiveAllowlist(unittest.TestCase):
    """`is_spendable`'s run_state test must be a POSITIVE allowlist, not a
    denylist on FINALIZED.

    Its docstring says "Every check defaults to refuse", and that is true of
    every field it reads EXCEPT run_state: the shipped form is
    ``if self.run_state == RUN_STATE_FINALIZED: return False``, so any state
    that is not literally FINALIZED falls through to spendable. A terminal
    state added later is therefore spendable the moment it exists, silently --
    which is why both vendors made the allowlist a condition of adding one, and
    not a tidy-up to follow it.

    The flip is BEHAVIOUR-PRESERVING over the three shipped states, and the
    first test pins that so the change cannot be mistaken for a narrowing.
    """

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def _spendable(self, d):
        res = mint_run_envelope(
            run_id="run-allowlist", capability_id="cap:test", op_kind=FIELD_OP,
            contract_hash="ch-abc", implementation_hash="ih-abc",
            reviewed_set=_reviewed_set(3), population_count=15000,
            stratification_summary={"status_change": 3},
            operator_approval_verbatim="yes, apply these three changes",
            consent_sentence_shown="Apply 3 reversible status changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
        self.assertTrue(res.accepted, res.reason)
        return res.envelope

    def test_the_three_shipped_states_keep_their_current_verdicts(self):
        """Behaviour-preserving control. If any of these three moves, the
        allowlist was written with the wrong membership."""
        with tempfile.TemporaryDirectory() as d:
            env = self._spendable(d)
            for state, expected in ((RUN_STATE_PENDING, True),
                                    (RUN_STATE_EXECUTING, True),
                                    (RUN_STATE_FINALIZED, False)):
                with self.subTest(run_state=state):
                    self.assertIs(
                        dataclasses.replace(env, run_state=state).is_spendable(),
                        expected)

    def test_an_unrecognised_run_state_is_NOT_spendable(self):
        """The property the denylist cannot hold. Constructed by `replace` on
        purpose: `_from_disk_dict` would coerce an unknown value through
        `_resolve_run_state`, so going through disk would test the coercion
        rather than `is_spendable`'s own default."""
        with tempfile.TemporaryDirectory() as d:
            env = self._spendable(d)
            self.assertTrue(env.is_spendable(), "fixture premise")
            unknown = dataclasses.replace(
                env, run_state="a_state_this_release_does_not_know")
            self.assertFalse(
                unknown.is_spendable(),
                "an unrecognised run_state must default to NOT spendable -- "
                "otherwise every future terminal state is spendable on arrival")


class TestAbandonRunIsATerminalConsentWithdrawal(unittest.TestCase):
    """A run that cannot be finished must have a sanctioned close-out, and it
    must NOT be `finalize_run`.

    `finalize_run`'s only non-test caller sits inside `run_sanctioned_bulk` and
    is reached only on a fully completed run, so an unfinishable run previously
    had no exit at all -- while a pre-apply fence can hold an upgrade until an
    open run is finished. Exposing `finalize_run` was the register's own named
    remedy and is refused: it would record an abandoned run as COMPLETED,
    making an aborted run indistinguishable from a successful one.
    """

    def setUp(self):
        _register_field_contract()

    def tearDown(self):
        _unregister_field_contract()

    def _mint(self, d, run_id="run-ab"):
        res = mint_run_envelope(
            run_id=run_id, capability_id="cap:test", op_kind=FIELD_OP,
            contract_hash="ch-abc", implementation_hash="ih-abc",
            reviewed_set=_reviewed_set(3), population_count=15000,
            stratification_summary={"status_change": 3},
            operator_approval_verbatim="yes, apply these three changes",
            consent_sentence_shown="Apply 3 reversible status changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
        self.assertTrue(res.accepted, res.reason)
        return res.envelope

    def test_an_abandoned_run_is_not_spendable(self):
        """The property the positive allowlist exists to guarantee. If
        `is_spendable` were still a denylist on FINALIZED this would pass as
        spendable, which is why the allowlist landed first."""
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            self.assertFalse(
                dataclasses.replace(env, run_state=RUN_STATE_ABANDONED)
                .is_spendable())

    def test_abandoning_records_the_operators_own_words_and_a_time(self):
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            res = abandon_run(
                "run-ab", operator_confirmation="I'm stopping this one.",
                envelope_dir=d)
            self.assertTrue(res.accepted, res.reason)
            reloaded = load_run_envelope("run-ab", envelope_dir=d)
            self.assertEqual(reloaded.run_state, RUN_STATE_ABANDONED)
            self.assertEqual(reloaded.abandonment_confirmation,
                             "I'm stopping this one.")
            self.assertTrue(reloaded.abandoned_at, "must record WHEN")
            self.assertFalse(reloaded.is_spendable())

    def test_an_abandoned_run_can_never_be_finalized(self):
        """`finalize_run` requires `is_spendable()`, so the allowlist makes this
        hold without a second check -- an abandoned run can never be recorded
        as completed."""
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            abandon_run("run-ab", operator_confirmation="stop", envelope_dir=d)
            finalize_run("run-ab", envelope_dir=d)
            self.assertEqual(
                load_run_envelope("run-ab", envelope_dir=d).run_state,
                RUN_STATE_ABANDONED,
                "finalize_run must not be able to overwrite an abandonment")

    def test_a_blank_confirmation_refuses_and_writes_nothing(self):
        """A machine must never write an affirmative a human owes."""
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            for blank in ("", "   ", None):
                with self.subTest(confirmation=blank):
                    res = abandon_run("run-ab", operator_confirmation=blank,
                                      envelope_dir=d)
                    self.assertFalse(res.accepted)
                    self.assertEqual(
                        load_run_envelope("run-ab", envelope_dir=d).run_state,
                        RUN_STATE_PENDING, "nothing may be written")

    def test_an_absent_run_is_told_it_does_not_EXIST_not_that_it_FINISHED(self):
        """`load_run_envelope` fails closed to an empty envelope carrying
        run_state FINALIZED, so an absence checked on the loaded state would
        tell the operator their nonexistent run 'finished'."""
        with tempfile.TemporaryDirectory() as d:
            res = abandon_run("no-such-run", operator_confirmation="stop",
                              envelope_dir=d)
            self.assertFalse(res.accepted)
            self.assertIn("no run on record", res.reason)
            self.assertNotIn("finished", res.reason)

    def test_an_unreadable_record_refuses_and_is_not_overwritten(self):
        """PRESENT-but-unreadable is a third fact, distinct from absent and from
        finished, and it must not share their sentences. A record we cannot read
        is a record we must not overwrite."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "run-ab.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json at all")
            before = open(path, encoding="utf-8").read()
            res = abandon_run("run-ab", operator_confirmation="stop",
                              envelope_dir=d)
            self.assertFalse(res.accepted)
            self.assertIn("cannot be read", res.reason)
            self.assertNotIn("no run on record", res.reason)
            self.assertEqual(open(path, encoding="utf-8").read(), before,
                             "the unreadable record must be left untouched")

    def test_a_second_abandon_refuses_and_preserves_the_first_record(self):
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            first = abandon_run("run-ab", operator_confirmation="first words",
                                envelope_dir=d)
            self.assertTrue(first.accepted)
            stamped = load_run_envelope("run-ab", envelope_dir=d).abandoned_at
            second = abandon_run("run-ab", operator_confirmation="second words",
                                 envelope_dir=d)
            self.assertFalse(second.accepted)
            reloaded = load_run_envelope("run-ab", envelope_dir=d)
            self.assertEqual(reloaded.abandonment_confirmation, "first words")
            self.assertEqual(reloaded.abandoned_at, stamped)

    def test_a_finished_run_cannot_be_abandoned(self):
        with tempfile.TemporaryDirectory() as d:
            self._mint(d)
            finalize_run("run-ab", envelope_dir=d)
            res = abandon_run("run-ab", operator_confirmation="stop",
                              envelope_dir=d)
            self.assertFalse(res.accepted)
            self.assertEqual(
                load_run_envelope("run-ab", envelope_dir=d).run_state,
                RUN_STATE_FINALIZED)

    def test_a_HUSK_can_be_abandoned_which_is_the_whole_point(self):
        """The population this exit exists for: a run that can neither be spent
        nor finished. Requiring `is_spendable()` here would leave exactly that
        population with no exit."""
        with tempfile.TemporaryDirectory() as d:
            env = self._mint(d)
            # Zero the granted budget on disk -> unspendable, unfinishable.
            husk = dataclasses.replace(
                env, ceiling=Ceiling(0, 0, env.ceiling.absolute_cap,
                                     env.ceiling.recovery_tier))
            path = os.path.join(d, "run-ab.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(run_envelope._to_disk_dict(husk), f)
            self.assertFalse(
                load_run_envelope("run-ab", envelope_dir=d).is_spendable(),
                "fixture premise: the husk must be unspendable")
            res = abandon_run("run-ab", operator_confirmation="giving up on it",
                              envelope_dir=d)
            self.assertTrue(res.accepted, res.reason)
            self.assertEqual(
                load_run_envelope("run-ab", envelope_dir=d).run_state,
                RUN_STATE_ABANDONED)


if __name__ == "__main__":
    unittest.main()
