"""Tests for B2-T5 capability_registration — the operate-time deterministic writer that lands a
newly-declared (accepted:false) capability descriptor in security/capability_descriptors.json AND,
in the SAME fail-safe operation, regenerates the QA-visible co-protected-workflows.md table so a
gated capability can never be landed while the guard stays blind to it.

Trust-critical. The OVERRIDING properties under test:
  * fail-safe: any missing / malformed / ambiguous input REFUSES and writes NOTHING;
  * accepted:false only — this helper is NEVER a path to accepted:true (that is the ceremony's
    sole job);
  * mandatory-by-construction co-protected registration for a GATED capability: if the co-protected
    table cannot be regenerated, the descriptor is NOT landed (no half-registration);
  * phase_id round-trips: a descriptor this helper lands is accepted-eligible by the ceremony.

Placed in wizard/scripts/lib (not agents/lib) so it can import BOTH trees for the cross-tree
drift pins, exactly as test_external_write_acceptance_ceremony.py does.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from external_write import capability_registration as cr  # noqa: E402
from external_write.capability_registration import (  # noqa: E402
    register_declared_capability,
    RegistrationResult,
    REGISTERED_ENTRY_KEYS,
    CO_PROTECTED_RISK_CLASSES,
)
from external_write import write_gate  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    GATED_RISK_CLASSES,
    load_descriptor_set,
    evaluate_write_gate,
    InvocationLedger,
    LIVE_TARGET,
)
from external_write.coverage_gate import evaluate_coverage_gate  # noqa: E402
from external_write.operations import Operation  # noqa: E402

# Build-side modules (cross-tree pins — this test lives in scripts/lib and may import agents/lib).
import capability_descriptor_registry as cdr  # noqa: E402
import co_protected_workflows as cpw  # noqa: E402


PHASE = "phase_07"

# A minimal but structurally-faithful rendered co-protected-workflows.md — the header/separator/
# blank/section-rule shape the emit produces (placeholder already substituted to empty).
CO_PROTECTED_MD = """# Co-Protected Workflows

## Registered capability workflows

*Per-capability high-risk workflows.*

| Capability | Action class | Risk class | What's protected |
|-----------|-------------|-----------|------------------|


---

## How protection works

1. The QA agent reads this file at every security audit invocation.
"""


def _declared(id="mailbox_cleanup", *, name=None, action_class="delete",
              risk_class="irreversible_external", recovery_profile_ref="rp-1",
              declared_test_target="copy", blast_radius_cap=5, phase_id=PHASE,
              accepted=False):
    d = {
        "id": id,
        "name": name if name is not None else id,
        "action_class": action_class,
        "risk_class": risk_class,
        "recovery_profile_ref": recovery_profile_ref,
        "declared_test_target": declared_test_target,
        "blast_radius_cap": blast_radius_cap,
        "phase_id": phase_id,
        "accepted": accepted,
    }
    return d


class _Project:
    """A materialised operator project on disk: security/ descriptor set + a co-protected md."""

    def __init__(self, tmp, *, descriptors, co_protected_text=CO_PROTECTED_MD):
        self.tmp = Path(tmp)
        self.security = self.tmp / "security"
        self.security.mkdir(parents=True, exist_ok=True)
        self.quality = self.tmp / "quality"
        self.quality.mkdir(parents=True, exist_ok=True)
        self.set_path = self.security / "capability_descriptors.json"
        self.co_path = self.quality / "co-protected-workflows.md"
        self.set_path.write_text(json.dumps(descriptors, indent=2, ensure_ascii=False) + "\n",
                                 encoding="utf-8")
        if co_protected_text is not None:
            self.co_path.write_text(co_protected_text, encoding="utf-8")

    def set_bytes(self):
        return self.set_path.read_bytes()

    def co_bytes(self):
        return self.co_path.read_bytes() if self.co_path.exists() else None

    def entries(self):
        return json.loads(self.set_path.read_text(encoding="utf-8"))

    def call(self, declared, **kw):
        return register_declared_capability(
            declared,
            descriptor_set_path=str(self.set_path),
            co_protected_path=str(self.co_path),
            **kw)


def _base():
    """The base declared descriptor set every writes-back system carries (build-side producer)."""
    return cdr.base_declared_descriptors()


class DriftPinTest(unittest.TestCase):
    """Cross-tree pins: the operate-time helper duplicates build-side constants (D-B1-a — it may
    not import the build tree) and MUST stay equal to them, exactly as write_gate pins its
    vocabulary."""

    def test_registered_entry_keys_equal_build_side_entry_keys(self):
        self.assertEqual(set(REGISTERED_ENTRY_KEYS), set(cdr.ENTRY_KEYS))

    def test_entry_key_order_matches_build_side(self):
        self.assertEqual(tuple(REGISTERED_ENTRY_KEYS), tuple(cdr.ENTRY_KEYS))

    def test_co_protected_risk_classes_equal_gated_and_protected(self):
        self.assertEqual(set(CO_PROTECTED_RISK_CLASSES), set(GATED_RISK_CLASSES))
        self.assertEqual(set(CO_PROTECTED_RISK_CLASSES), set(cpw.PROTECTED_RISK_CLASSES))

    def test_base_prefix_matches_build_side(self):
        self.assertEqual(cr.BASE_DESCRIPTOR_ID_PREFIX, cdr.BASE_DESCRIPTOR_ID_PREFIX)

    def test_protection_notes_match_build_side(self):
        self.assertEqual(cr._PROTECTION_NOTE, cpw._PROTECTION_NOTE)
        self.assertEqual(cr.STANDING_AUTOMATION_FLOOR_NOTE, cpw.STANDING_AUTOMATION_FLOOR_NOTE)

    def test_table_header_matches_real_template_file(self):
        # CO_PROTECTED_TABLE_HEADER is the anchor _rewrite_co_protected_table locates the table by.
        # It is a literal duplicate of the emitted template's header row; if a future template
        # reword changes that row without this constant following, every GATED registration would
        # hit "no table header" and refuse forever. Read the REAL template file (not a fixture) so
        # a reword can't silently drift past this test.
        template_path = (Path(__file__).resolve().parents[3] / "wizard" / "templates" /
                         "quality" / "co-protected-workflows.md")
        self.assertTrue(template_path.is_file(), f"template not found at {template_path}")
        template_text = template_path.read_text(encoding="utf-8")
        header_lines = [line for line in template_text.split("\n")
                        if line.strip() == cr.CO_PROTECTED_TABLE_HEADER]
        self.assertEqual(
            len(header_lines), 1,
            "CO_PROTECTED_TABLE_HEADER must match exactly one line in the real template — a "
            "template reword has drifted from the duplicated constant in capability_registration.py")


class HappyPathTest(unittest.TestCase):
    def setUp(self):
        self._td = TemporaryDirectory()
        self.tmp = self._td.name

    def tearDown(self):
        self._td.cleanup()

    def test_gated_capability_lands_and_registers_co_protected(self):
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        self.assertIsInstance(res, RegistrationResult)
        self.assertTrue(res.registered, res.reason)
        self.assertTrue(res.co_protected_updated)
        # descriptor set now carries the new entry, accepted:false, phase_id populated.
        by_id = {e["id"]: e for e in p.entries()}
        self.assertIn("mailbox_cleanup", by_id)
        e = by_id["mailbox_cleanup"]
        self.assertIs(e["accepted"], False)
        self.assertEqual(e["phase_id"], PHASE)
        self.assertEqual(set(e.keys()), set(REGISTERED_ENTRY_KEYS))
        # co-protected table now names the capability (guard is no longer blind).
        co = p.co_path.read_text(encoding="utf-8")
        self.assertIn("Mailbox cleanup", co)
        self.assertIn("irreversible_external", co)

    def test_base_builtin_entries_never_appear_in_co_protected(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        co = p.co_path.read_text(encoding="utf-8")
        self.assertNotIn(cr.BASE_DESCRIPTOR_ID_PREFIX, co)

    def test_standing_automation_row_states_non_graduating_floor(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="auto_filter", name="Auto filter", action_class="route",
                         risk_class="standing_automation"))
        co = p.co_path.read_text(encoding="utf-8")
        self.assertIn("Auto filter", co)
        self.assertIn("NON-GRADUATING", co)

    def test_non_gated_capability_lands_without_co_protected_row(self):
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(id="status_sync", name="Status sync", action_class="mutate",
                               risk_class="reversible_external"))
        self.assertTrue(res.registered, res.reason)
        self.assertIn("status_sync", {e["id"] for e in p.entries()})
        co = p.co_path.read_text(encoding="utf-8")
        self.assertNotIn("Status sync", co)

    def test_co_protected_regeneration_is_idempotent_in_shape(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        first = p.co_path.read_text(encoding="utf-8")
        # A second, different capability regenerates from the full set; the first row survives.
        p.call(_declared(id="purge_records", name="Purge records"))
        second = p.co_path.read_text(encoding="utf-8")
        self.assertIn("Mailbox cleanup", second)
        self.assertIn("Purge records", second)
        # The static prose + section rule are preserved across regenerations.
        self.assertIn("## How protection works", second)
        self.assertIn("## Registered capability workflows", first)

    def test_coverage_gate_stays_green_after_registration(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        ds = load_descriptor_set(str(p.set_path))
        decision = evaluate_coverage_gate(scan_violations=[], descriptor_set=ds)
        self.assertTrue(decision.passed, decision.failures)


class FailSafeTest(unittest.TestCase):
    def setUp(self):
        self._td = TemporaryDirectory()
        self.tmp = self._td.name

    def tearDown(self):
        self._td.cleanup()

    def test_missing_descriptor_set_refuses_and_writes_nothing(self):
        p = _Project(self.tmp, descriptors=_base())
        p.set_path.unlink()
        res = p.call(_declared())
        self.assertFalse(res.registered)
        self.assertFalse(p.set_path.exists())

    def test_malformed_descriptor_set_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        p.set_path.write_text("{not json", encoding="utf-8")
        orig = p.set_bytes()
        res = p.call(_declared())
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)

    def test_non_list_descriptor_set_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        p.set_path.write_text(json.dumps({"id": "x"}), encoding="utf-8")
        orig = p.set_bytes()
        res = p.call(_declared())
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)

    def test_missing_phase_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        orig = p.set_bytes()
        res = p.call(_declared(phase_id=None))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)

    def test_empty_phase_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(phase_id="   "))
        self.assertFalse(res.registered)

    def test_accepted_true_input_refuses(self):
        # The helper is NEVER a path to accepted:true.
        p = _Project(self.tmp, descriptors=_base())
        orig = p.set_bytes()
        res = p.call(_declared(accepted=True))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)

    def test_missing_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(id=""))
        self.assertFalse(res.registered)

    def test_reserved_builtin_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(id="__builtin__:irreversible_external"))
        self.assertFalse(res.registered)

    def test_duplicate_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        set_after_first = p.set_bytes()
        res = p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        self.assertFalse(res.registered)
        # No duplicate appended.
        self.assertEqual(p.set_bytes(), set_after_first)

    def test_normalized_hyphen_twin_of_existing_underscore_id_refuses(self):
        # (Task A4 / F-72) The write-time collision guard: writing "cap-alpha" (hyphen) when
        # "cap_alpha" (underscore) already exists must refuse, even though the two strings are
        # not byte-identical -- op-kind-agnostic generic ids, not the real inbox names.
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="cap_alpha", name="Cap Alpha"))
        set_after_first = p.set_bytes()
        res = p.call(_declared(id="cap-alpha", name="Cap Alpha (hyphen)"))
        self.assertFalse(res.registered)
        self.assertIn("cap-alpha", res.reason)
        self.assertIn("cap_alpha", res.reason)
        # No twin appended -- the descriptor set is byte-identical to before the refused call.
        self.assertEqual(p.set_bytes(), set_after_first)
        self.assertNotIn("cap-alpha", {e["id"] for e in p.entries()})

    def test_normalized_underscore_twin_of_existing_hyphen_id_refuses_the_other_direction(self):
        # Same guard, the other write order: "cap-alpha" registered first, then "cap_alpha".
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="cap-alpha", name="Cap Alpha (hyphen)"))
        set_after_first = p.set_bytes()
        res = p.call(_declared(id="cap_alpha", name="Cap Alpha"))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), set_after_first)
        self.assertNotIn("cap_alpha", {e["id"] for e in p.entries()})

    def test_case_twin_of_existing_id_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="cap_alpha", name="Cap Alpha"))
        set_after_first = p.set_bytes()
        res = p.call(_declared(id="Cap_Alpha", name="Cap Alpha (recased)"))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), set_after_first)

    def test_distinct_id_is_not_treated_as_a_twin(self):
        # Anti-vacuous contrast: a genuinely distinct id must still register normally -- the
        # guard must not over-fire on every write.
        p = _Project(self.tmp, descriptors=_base())
        p.call(_declared(id="cap_alpha", name="Cap Alpha"))
        res = p.call(_declared(id="cap_beta", name="Cap Beta"))
        self.assertTrue(res.registered, res.reason)
        self.assertIn("cap_beta", {e["id"] for e in p.entries()})

    def test_gated_with_unlocatable_co_protected_table_refuses_and_does_not_land(self):
        # Mandatory-by-construction: if the guard-visibility table cannot be found/regenerated,
        # a GATED descriptor is NOT landed (no half-registration).
        p = _Project(self.tmp, descriptors=_base(),
                     co_protected_text="# Co-Protected Workflows\n\n(no table here)\n")
        orig = p.set_bytes()
        res = p.call(_declared(id="mailbox_cleanup"))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)
        self.assertNotIn("mailbox_cleanup", {e["id"] for e in p.entries()})

    def test_gated_with_missing_co_protected_file_refuses(self):
        p = _Project(self.tmp, descriptors=_base())
        p.co_path.unlink()
        orig = p.set_bytes()
        res = p.call(_declared(id="mailbox_cleanup"))
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig)

    def test_unknown_risk_class_resolves_fail_safe_and_registers_protected(self):
        # F-28: an out-of-vocabulary/absent risk_class is resolved to the most-protected class,
        # never silently treated as safe — so it lands gated AND co-protected-registered.
        p = _Project(self.tmp, descriptors=_base())
        res = p.call(_declared(id="mystery", name="Mystery", risk_class=None))
        self.assertTrue(res.registered, res.reason)
        e = {x["id"]: x for x in p.entries()}["mystery"]
        self.assertIn(e["risk_class"], GATED_RISK_CLASSES)
        self.assertTrue(res.co_protected_updated)

    def test_co_protected_rolled_back_if_descriptor_set_write_fails(self):
        # All-or-nothing, REVERSED order: the co-protected table is written FIRST; if the
        # descriptor-set write (SECOND) then fails, the co-protected table is rolled back to its
        # exact prior text — never left with a phantom row for an unregistered capability.
        p = _Project(self.tmp, descriptors=_base())
        orig_set = p.set_bytes()
        orig_co = p.co_bytes()
        real_replace = os.replace
        calls = {"n": 0}

        def _second_replace_boom(src, dst):
            calls["n"] += 1
            if calls["n"] >= 2:  # first replace = co-protected table; second = descriptor set
                raise OSError("simulated descriptor-set write failure")
            return real_replace(src, dst)

        cr.os.replace = _second_replace_boom
        try:
            res = p.call(_declared(id="mailbox_cleanup"))
        finally:
            cr.os.replace = real_replace
        self.assertFalse(res.registered)
        self.assertEqual(p.set_bytes(), orig_set,
                         "descriptor set must be untouched when its own write fails")
        self.assertEqual(p.co_bytes(), orig_co,
                         "co-protected table must be rolled back on descriptor-set failure")
        self.assertNotIn("mailbox_cleanup", {e["id"] for e in p.entries()})
        self.assertNotIn("Mailbox cleanup", p.co_path.read_text(encoding="utf-8"))

    def test_co_protected_is_written_before_descriptor_set_for_gated_capability(self):
        # Crash-window proof: for a GATED capability the co-protected table's write MUST be
        # ordered before the descriptor set's write, so a crash between the two leaves at worst a
        # harmless phantom guard row (fail-safe) rather than a live descriptor with no guard row
        # (fail-open / blind). Monkeypatch the atomic writer to record call order by path.
        p = _Project(self.tmp, descriptors=_base())
        order = []
        real_atomic_write = cr._atomic_write_text

        def _recording_write(path, text):
            order.append(path)
            return real_atomic_write(path, text)

        cr._atomic_write_text = _recording_write
        try:
            res = p.call(_declared(id="mailbox_cleanup"))
        finally:
            cr._atomic_write_text = real_atomic_write
        self.assertTrue(res.registered, res.reason)
        self.assertEqual(len(order), 2)
        self.assertEqual(order[0], str(p.co_path),
                         "co-protected table must be written before the descriptor set")
        self.assertEqual(order[1], str(p.set_path))

    def test_retry_after_phantom_guard_row_self_heals(self):
        # Self-healing property: if a phantom guard row exists (as it would after a crash in the
        # window between the two writes) but the descriptor was never landed, a retry is NOT
        # blocked by the duplicate-id refusal (the descriptor doesn't exist yet) and regenerates
        # the co-protected table from the full set, reconciling the phantom row.
        p = _Project(self.tmp, descriptors=_base())
        phantom_co_text = cr._rewrite_co_protected_table(
            p.co_path.read_text(encoding="utf-8"),
            cr.co_protected_rows_from_entries([_declared(id="mailbox_cleanup",
                                                          name="Mailbox cleanup")]))
        p.co_path.write_text(phantom_co_text, encoding="utf-8")
        self.assertNotIn("mailbox_cleanup", {e["id"] for e in p.entries()})

        retry = p.call(_declared(id="mailbox_cleanup", name="Mailbox cleanup"))
        self.assertTrue(retry.registered, retry.reason)
        self.assertIn("mailbox_cleanup", {e["id"] for e in p.entries()})
        self.assertIn("Mailbox cleanup", p.co_path.read_text(encoding="utf-8"))


class CeremonyRoundTripTest(unittest.TestCase):
    """Integration: a descriptor this helper lands (with phase_id) is accepted-eligible by the
    B2-T3 acceptance ceremony — the phase_id obligation is satisfied end-to-end."""

    def setUp(self):
        self._td = TemporaryDirectory()
        self.tmp = self._td.name

    def tearDown(self):
        self._td.cleanup()

    def _proof(self):
        from external_write.copy_run_proof import COPY_RUN_PROOF_SCHEMA
        from external_write.verifiers import POSTWRITE_VERIFICATION_SCHEMA
        from external_write.proof_hash import compute_contract_hash, compute_implementation_hash
        verification = {
            "schema": POSTWRITE_VERIFICATION_SCHEMA,
            "verification_mode": "prestate_snapshot_diff",
            "claim_strength": "verified",
            "verifier_id": "prestate_snapshot_diff_v1",
            "source_lineage": {
                "pre_write_sources": ["prewrite_csv_backup"],
                "post_write_sources": ["live_surface_read"],
                "forbidden_sources": ["writer_generated_id_map", "live_id_column_as_truth",
                                      "apply_report"],
            },
            "invariant_checked": "record absent after delete",
            "evidence_ref": "agents/handoffs/.ev.txt",
        }
        return {
            "schema": COPY_RUN_PROOF_SCHEMA,
            "operation_id": "op-001",
            "op_kind": "delete_record",
            "capability_id": "google_sheets",
            "data_class": "rows",
            "copy_source_ref": "copies/copy.csv",
            "prestate_snapshot_ref": "copies/copy.prestate.csv",
            "copy_apply_proof": {"apply_receipt_ref": "agents/handoffs/.a.json",
                                 "apply_verification": verification},
            "copy_undo_proof": {"undo_receipt_ref": "agents/handoffs/.u.json",
                                "undo_verification": verification},
            "durability_checks": [],
            "accepted_for_live_use": True,
            "implementation_hash": compute_implementation_hash("delete_record"),
            "contract_hash": compute_contract_hash("delete_record"),
            # Task 6 (F-34 wire-verification): a real, clean, on-disk capability module — the
            # SAME fixture the Task-5 scanner test suite proves scans to zero violations.
            "capability_module_paths": [str(
                Path(__file__).resolve().parents[2] / "test_fixtures" / "external_write_scan"
                / "legal_through_adapter.py"
            )],
        }

    def test_registered_descriptor_is_accepted_by_ceremony(self):
        from external_write.acceptance_ceremony import (
            accept_capability_for_live_use, OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA)
        p = _Project(self.tmp, descriptors=_base())
        reg = p.call(_declared(id="google_sheets", name="google_sheets",
                               risk_class="irreversible_external", blast_radius_cap=5))
        self.assertTrue(reg.registered, reg.reason)

        proof_path = self.tmp + "/proof.json"
        Path(proof_path).write_text(json.dumps(self._proof()), encoding="utf-8")
        receipt_path = self.tmp + "/receipt.json"
        Path(receipt_path).write_text(json.dumps({
            "schema": OPERATOR_ACCEPTANCE_RECEIPT_SCHEMA,
            "capability_id": "google_sheets",
            "phase_id": PHASE,
            "copy_run_proof_ref": proof_path,
            "operator_confirmation": "Yes, accept for live use.",
            "accepted_at": "2026-07-04T12:00:00Z",
        }), encoding="utf-8")

        res = accept_capability_for_live_use(
            "google_sheets", PHASE, proof_path, receipt_path,
            descriptor_set_path=str(p.set_path),
            audit_log_path=str(p.security / "acc.jsonl"))
        self.assertTrue(res.accepted, res.reason)
        # The ceremony flipped exactly this descriptor.
        flipped = {e["id"]: e for e in p.entries()}["google_sheets"]
        self.assertIs(flipped["accepted"], True)


APPROVAL = "That's an exact restore. Record it as such."


class RecordTrialDeclarationTest(unittest.TestCase):
    """The RE-declaration path: a capability that is already registered gains the additional
    declaration that it may be trialled, WITHOUT losing the test target its operator chose.

    Byte assertions here read `read_bytes()`, not `read_text()`: a refusal that "wrote nothing"
    is a claim about bytes, and text reads normalise line endings on both sides."""

    def setUp(self):
        self._td = TemporaryDirectory()
        self.tmp = self._td.name
        self.p = _Project(self.tmp, descriptors=_base())
        reg = self.p.call(_declared(id="inbox_management", name="Dad's inbox",
                                    risk_class="sensitive_data",
                                    declared_test_target="bounded_sample",
                                    blast_radius_cap=25))
        self.assertTrue(reg.registered, reg.reason)

    def tearDown(self):
        self._td.cleanup()

    def _record(self, cap_id="inbox_management", *, approval=APPROVAL, **kw):
        return cr.record_trial_declaration(
            cap_id, operator_approval=approval,
            descriptor_set_path=str(self.p.set_path),
            co_protected_path=str(self.p.co_path), **kw)

    def _entry(self, cap_id="inbox_management"):
        return {e["id"]: e for e in self.p.entries()}[cap_id]

    # -- the property the whole task exists for ---------------------------------------

    def test_the_existing_choice_is_kept_and_the_trial_declaration_is_added_beside_it(self):
        before = self._entry()
        self.assertEqual(before["declared_test_target"], "bounded_sample")
        res = self._record()
        self.assertTrue(res.registered, res.reason)
        after = self._entry()
        # The operator's existing declaration is untouched — value AND the rest of the entry.
        self.assertEqual(after["declared_test_target"], "bounded_sample")
        for key in REGISTERED_ENTRY_KEYS:
            self.assertEqual(after[key], before[key], f"{key} must be carried through unchanged")
        # ... and the trial declaration now sits beside it, with the operator's own words.
        self.assertEqual(after[write_gate.TRIAL_DECLARATION_KEY], write_gate.TRIAL_TARGET)
        self.assertEqual(after[write_gate.TRIAL_DECLARATION_APPROVAL_KEY], APPROVAL)

    def test_the_gate_refuses_the_trial_before_and_permits_it_after(self):
        # The claim A2 makes, measured through the REAL gate rather than by inspecting a dict:
        # the same call, on the same descriptor set, differing only in whether the declaration
        # has been recorded. An unrelated refusal would refuse both arms and this would fail.
        # The join is (declared id AND effective risk class), so the op_kind driving the gate
        # must carry the descriptor's own risk class — recording a declaration does not, and
        # must not, make a capability selectable at a risk level it never declared.
        from external_write import contracts as contracts_mod
        from external_write.contracts import OperationContract
        contracts_mod.OPERATION_CONTRACTS["_trial_decl_probe"] = OperationContract(
            op_kind="_trial_decl_probe", writes=("Labels",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="sensitive_data",
            blast_radius_cap=25)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, "_trial_decl_probe", None)

        def gate():
            op = Operation(surface="inbox-labels", object_id="msg:1", field="__record__",
                           new_value="<x>", op_kind="_trial_decl_probe", batch_id="b1")
            return evaluate_write_gate(
                op, target=write_gate.TRIAL_TARGET,
                descriptor_set=load_descriptor_set(str(self.p.set_path)),
                cap_ledger=InvocationLedger(), capability_id="inbox_management",
                bound_surface="inbox-labels")

        before = gate()
        self.assertFalse(before.permitted)
        self.assertEqual(before.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)
        self.assertTrue(self._record().registered)
        after = gate()
        self.assertTrue(after.permitted, after.refusal.detail if after.refusal else None)

    def test_recording_is_never_a_path_to_accepted_true(self):
        self.assertTrue(self._record().registered)
        self.assertIs(self._entry()["accepted"], False)

    def test_other_entries_are_carried_through_untouched(self):
        before = [e for e in self.p.entries() if e["id"] != "inbox_management"]
        self.assertTrue(self._record().registered)
        after = [e for e in self.p.entries() if e["id"] != "inbox_management"]
        self.assertEqual(before, after)

    def test_a_gated_capability_regenerates_the_co_protected_table_in_the_same_operation(self):
        res = self._record()
        self.assertTrue(res.registered, res.reason)
        self.assertTrue(res.co_protected_updated)
        self.assertIn("Dad's inbox", self.p.co_path.read_text(encoding="utf-8"))

    # -- the operator's token is the ONLY thing that authorizes the write ---------------

    def test_no_operator_words_means_no_write(self):
        # Paired against the accepted case below, so "it refused" cannot be some other
        # condition refusing everything: the ONLY difference between the arms is the token.
        for bad in (None, "", "   ", 0, True, ["yes"], {"words": "yes"},
                    cr.TRIAL_APPROVAL_PLACEHOLDER,
                    "  " + cr.TRIAL_APPROVAL_PLACEHOLDER + "  "):
            with self.subTest(bad=bad):
                set_before, co_before = self.p.set_bytes(), self.p.co_bytes()
                res = self._record(approval=bad)
                self.assertFalse(res.registered)
                self.assertIsNotNone(res.reason)
                self.assertEqual(self.p.set_bytes(), set_before, "refusal must write nothing")
                self.assertEqual(self.p.co_bytes(), co_before, "refusal must write nothing")
                self.assertNotIn(write_gate.TRIAL_DECLARATION_KEY, self._entry())
        good = self._record(approval="I approve one trial label change, put straight back.")
        self.assertTrue(good.registered, good.reason)
        self.assertEqual(self._entry()[write_gate.TRIAL_DECLARATION_APPROVAL_KEY],
                         "I approve one trial label change, put straight back.")

    def test_operator_words_that_merely_contain_the_placeholder_are_accepted(self):
        # Only the placeholder ITSELF is refused. An operator who quotes it while saying
        # something real is not blocked — over-firing here would be a state they cannot leave.
        words = f"Yes — replace {cr.TRIAL_APPROVAL_PLACEHOLDER} with mine: go."
        self.assertTrue(self._record(approval=words).registered)
        self.assertEqual(self._entry()[write_gate.TRIAL_DECLARATION_APPROVAL_KEY], words)

    # -- selection: join on the declared id, refuse on zero and on ambiguity -------------

    #: The three refusals below, and the phrase that belongs to ONE of them only.
    #:
    #: Why this shape. All three used to be pinned by `assertIn("Repair:", …)` alone.
    #: Measured over this module's own refusal population with `ast`: 25 distinct refusal
    #: texts, 4 of which contain "Repair:" — so the assertion established "one of four
    #: refusals fired", never which. The question to ask of an assertion is how many of
    #: the outcomes it could have received would satisfy it; for that anchor the answer
    #: was four, and three of those four are the very branches these tests separate.
    #:
    #: Each phrase is asserted present in its own branch AND absent from the other two,
    #: so a swap of two branch conditions fails in two directions rather than none.
    _DIAGNOSIS = {
        "unknown_id": "no descriptor entry has id",
        "ambiguous": "the set cannot say which one",
        "foreign_value": "is not a value this command writes",
    }

    def _pin_diagnosis(self, reason, expected):
        self.assertIn("Repair:", reason)
        self.assertIn(self._DIAGNOSIS[expected], reason,
                      f"this branch must give the {expected!r} diagnosis")
        for other, phrase in self._DIAGNOSIS.items():
            if other != expected:
                self.assertNotIn(
                    phrase, reason,
                    f"the {expected!r} branch must not give the {other!r} diagnosis")

    def test_the_three_diagnoses_share_no_anchor(self):
        """The anchors above are only worth their cost if they are disjoint over the
        three outcomes. Measured here rather than assumed."""
        reasons = {}
        before = self.p.set_bytes()
        reasons["unknown_id"] = self._record("not_a_capability").reason
        entries = self.p.entries()
        entries.append(dict(self._entry()))
        self.p.set_path.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        reasons["ambiguous"] = self._record().reason
        entries = [e for e in self.p.entries() if e["id"] != "inbox_management"]
        foreign = dict(self._entry())
        foreign[write_gate.TRIAL_DECLARATION_KEY] = "bounded_sample"
        entries.append(foreign)
        self.p.set_path.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        reasons["foreign_value"] = self._record().reason
        self.assertEqual(len(set(reasons.values())), 3, reasons)
        for name, reason in reasons.items():
            self._pin_diagnosis(reason, name)
        del before

    def test_an_unknown_id_refuses_and_names_a_repair(self):
        before = self.p.set_bytes()
        res = self._record("not_a_capability")
        self.assertFalse(res.registered)
        self._pin_diagnosis(res.reason, "unknown_id")
        self.assertEqual(self.p.set_bytes(), before)

    def test_a_surface_is_not_an_id(self):
        # The real estate's inbox capability declares SURFACE "inbox-labels" and id
        # "inbox_management". Naming the surface selects nothing — never a fuzzy match.
        res = self._record("inbox-labels")
        self.assertFalse(res.registered)

    def test_two_entries_claiming_one_id_refuse_rather_than_picking_one(self):
        entries = self.p.entries()
        twin = dict(self._entry())
        entries.append(twin)
        self.p.set_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
        before = self.p.set_bytes()
        res = self._record()
        self.assertFalse(res.registered)
        self._pin_diagnosis(res.reason, "ambiguous")
        self.assertEqual(self.p.set_bytes(), before)

    def test_a_builtin_placeholder_is_never_declarable_for_a_trial(self):
        base_id = [e["id"] for e in self.p.entries()
                   if str(e["id"]).startswith(cr.BASE_DESCRIPTOR_ID_PREFIX)][0]
        before = self.p.set_bytes()
        res = self._record(base_id)
        self.assertFalse(res.registered)
        self.assertEqual(self.p.set_bytes(), before)

    # -- idempotence and non-destruction ------------------------------------------------

    def test_recording_twice_writes_nothing_the_second_time(self):
        self.assertTrue(self._record().registered)
        after_first = self.p.set_bytes()
        second = self._record(approval="different words entirely")
        self.assertTrue(second.registered, second.reason)
        self.assertIsNotNone(second.note)
        self.assertEqual(self.p.set_bytes(), after_first,
                         "a re-run must not overwrite the approval already on file")
        self.assertEqual(self._entry()[write_gate.TRIAL_DECLARATION_APPROVAL_KEY], APPROVAL)

    def test_a_capability_already_declaring_the_trial_target_gains_no_second_key(self):
        entries = self.p.entries()
        for e in entries:
            if e["id"] == "inbox_management":
                e["declared_test_target"] = write_gate.TRIAL_TARGET
        self.p.set_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
        before = self.p.set_bytes()
        res = self._record()
        self.assertTrue(res.registered, res.reason)
        self.assertIsNotNone(res.note)
        self.assertEqual(self.p.set_bytes(), before)
        self.assertNotIn(write_gate.TRIAL_DECLARATION_KEY, self._entry())

    def test_a_foreign_value_in_the_declaration_slot_is_refused_not_overwritten(self):
        entries = self.p.entries()
        for e in entries:
            if e["id"] == "inbox_management":
                e[write_gate.TRIAL_DECLARATION_KEY] = "bounded_sample"
        self.p.set_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
        before = self.p.set_bytes()
        res = self._record()
        self.assertFalse(res.registered)
        self._pin_diagnosis(res.reason, "foreign_value")
        self.assertEqual(self.p.set_bytes(), before)
        self.assertEqual(self._entry()[write_gate.TRIAL_DECLARATION_KEY], "bounded_sample")

    # -- the fail-safe landing sequence is INHERITED, not re-implemented -----------------

    def test_a_missing_co_protected_table_refuses_and_leaves_the_descriptor_set_alone(self):
        self.p.co_path.unlink()
        before = self.p.set_bytes()
        res = self._record()
        self.assertFalse(res.registered)
        self.assertEqual(self.p.set_bytes(), before)
        self.assertNotIn(write_gate.TRIAL_DECLARATION_KEY, self._entry())

    def test_one_landing_sequence_serves_both_writers(self):
        # Not a second copy: both entry points reach the descriptor set through the same
        # function. Pinned structurally (the call graph), not by reading the code's shape.
        import ast as _ast
        source = Path(cr.__file__).read_text(encoding="utf-8")
        tree = _ast.parse(source)
        callers = set()
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.FunctionDef):
                continue
            for sub in _ast.walk(node):
                if (isinstance(sub, _ast.Call) and isinstance(sub.func, _ast.Name)
                        and sub.func.id == "_land_descriptor_set"):
                    callers.add(node.name)
        self.assertEqual(callers, {"register_declared_capability", "record_trial_declaration"})
        # And nothing else writes the descriptor set behind its back.
        writers = set()
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.FunctionDef):
                continue
            for sub in _ast.walk(node):
                if (isinstance(sub, _ast.Call) and isinstance(sub.func, _ast.Name)
                        and sub.func.id == "_atomic_write_text"):
                    writers.add(node.name)
        self.assertEqual(writers, {"_land_descriptor_set"})


class RecordTrialDeclarationCliTest(unittest.TestCase):
    """The command is the operator's reach. A mechanism nothing can invoke is not reachable, so
    this drives the real CLI in a subprocess rather than the function behind it."""

    def setUp(self):
        self._td = TemporaryDirectory()
        self.tmp = self._td.name
        self.p = _Project(self.tmp, descriptors=_base())
        self.assertTrue(self.p.call(_declared(id="inbox_management", name="Dad's inbox",
                                              risk_class="sensitive_data",
                                              declared_test_target="bounded_sample",
                                              blast_radius_cap=25)).registered)

    def tearDown(self):
        self._td.cleanup()

    def _cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(Path(cr.__file__)), *args,
             "--descriptor-set", str(self.p.set_path),
             "--co-protected", str(self.p.co_path),
             "--project-root", str(self.tmp)],
            capture_output=True, text=True)

    def test_the_command_in_the_gates_repair_text_records_the_declaration(self):
        r = self._cli(cr.FLAG_RECORD_TRIAL_DECLARATION, "inbox_management",
                      cr.FLAG_APPROVAL, APPROVAL)
        self.assertEqual(r.returncode, 0, r.stderr)
        entry = {e["id"]: e for e in self.p.entries()}["inbox_management"]
        self.assertEqual(entry[write_gate.TRIAL_DECLARATION_KEY], write_gate.TRIAL_TARGET)
        self.assertEqual(entry["declared_test_target"], "bounded_sample")

    def test_the_rendered_placeholder_is_refused_by_the_command_that_renders_it(self):
        before = self.p.set_bytes()
        r = self._cli(cr.FLAG_RECORD_TRIAL_DECLARATION, "inbox_management",
                      cr.FLAG_APPROVAL,
                      cr.TRIAL_APPROVAL_PLACEHOLDER)
        # Exit 2 — the strict parser refuses before the writer is ever reached, the same shape
        # the other three confirmation entrypoints use. Paired with the accepting case above,
        # so this is the blank being refused and not the command being broken.
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("replace it with your own words", (r.stderr or "").lower())
        self.assertEqual(self.p.set_bytes(), before)

    def test_the_two_modes_are_mutually_exclusive(self):
        before = self.p.set_bytes()
        r = self._cli(cr.FLAG_RECORD_TRIAL_DECLARATION, "inbox_management",
                      cr.FLAG_APPROVAL, APPROVAL, "--descriptor", "/nonexistent.json")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.p.set_bytes(), before)

    def test_the_gates_repair_text_names_this_exact_command(self):
        # Pins the refusal's prose to the flags it tells an operator to type. A rename on
        # either side fails here rather than stranding an operator on a dead command.
        op = Operation(surface="inbox-labels", object_id="msg:1", field="__record__",
                       new_value="<x>", op_kind="delete_record", batch_id="b1")
        # (any gated op_kind reaches the trial branch; the descriptor need not match, because
        # the refusal under test is the one that fires when NO entry is selected.)
        decision = evaluate_write_gate(
            op, target=write_gate.TRIAL_TARGET,
            descriptor_set=load_descriptor_set(str(self.p.set_path)),
            cap_ledger=InvocationLedger(), capability_id="inbox_management",
            bound_surface="inbox-labels")
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH)
        reason = decision.refusal.detail["reason"]
        self.assertIn(cr.FLAG_RECORD_TRIAL_DECLARATION, reason)
        self.assertIn(cr.FLAG_APPROVAL, reason)
        self.assertIn(Path(cr.__file__).name, reason)


if __name__ == "__main__":
    unittest.main()
