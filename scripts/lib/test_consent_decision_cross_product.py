"""THE CROSS-PRODUCT of the two operator consent decisions -- the test set whose ABSENCE was
named as the root cause of a machine reporting "everything is running normally" about a
capability it simultaneously reported as switched off.

Why this file exists
--------------------
Each decision module tested its OWN record in isolation, and both were green. Neither suite
ever recorded BOTH decisions for one capability and then asked reconcile and health what they
made of it. The two records live in two separate stores with two disjoint readers, so both
could bind at once and each surface answered from its own half.

The invariant this file holds
-----------------------------
**A capability with an open migration keeps its pause marker, whatever the operator has
recorded.** Recording a decision is not a release. Nothing here asserts that a decision is
ignored -- only that no combination of recorded decisions makes a held capability read as
running normally.

The population is deliberately the full cross-product: {nothing, keep-disabled only,
reapproval only, BOTH} x {reconcile, health}. A partial matrix is how the original defect
survived two green suites.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health  # noqa: E402
from external_write import capability_keep_disabled as keep_disabled  # noqa: E402
from external_write import capability_reapproval as reapproval  # noqa: E402
from external_write import contracts as contracts_mod  # noqa: E402
from external_write import hold_ledger  # noqa: E402
from external_write import lifecycle_state  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402

from test_capability_keep_disabled import (  # noqa: E402
    CAP_ID, DESCRIPTOR_REL, OP_KIND, PAUSED_DIR_REL, _descriptor, _project, _write,
)

WORDS_OFF = "Yes, leave it switched off."
WORDS_BACK = "Yes, I want this back on. Start the test run."


class ConsentDecisionCrossProduct(unittest.TestCase):

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _project(self._tmp.name)

    # -- helpers ---------------------------------------------------------

    def _ref(self):
        return keep_disabled.snapshot_digest(
            keep_disabled.authorization_snapshot(str(self.root), CAP_ID))

    def _record_keep_disabled(self):
        keep_disabled.keep_capability_disabled(
            str(self.root), CAP_ID, decision_ref=self._ref(),
            operator_confirmation=WORDS_OFF)

    def _record_reapproval(self):
        reapproval.begin_reapproval(
            str(self.root), CAP_ID, decision_ref=self._ref(),
            operator_confirmation=WORDS_BACK)

    def _markers(self):
        d = self.root / PAUSED_DIR_REL
        return sorted(p.name for p in d.glob("*.json")) if d.exists() else []

    def _reconcile(self):
        return lifecycle_state.reconcile_state(str(self.root), CAP_ID)

    # -- the premise, asserted rather than assumed ------------------------

    def test_PREMISE_the_fixture_starts_held_with_an_open_migration(self):
        """Without this, every assertion below could pass for the wrong reason."""
        self.assertTrue(self._markers(), "fixture is not paused -- nothing below means anything")
        res = self._reconcile()
        self.assertTrue(res.migration_open, "fixture has no open migration")

    # -- the cross-product, on RECONCILE ---------------------------------

    def test_reconcile_nothing_recorded_keeps_the_marker(self):
        self._reconcile()
        self.assertTrue(self._markers(), "the marker vanished with no decision recorded")

    def test_reconcile_keep_disabled_only_keeps_the_marker(self):
        self._record_keep_disabled()
        self._reconcile()
        self.assertTrue(self._markers(), "a keep-disabled decision cleared the marker")

    def test_reconcile_reapproval_only_keeps_the_marker(self):
        """A REQUEST to earn approval back is not a release. This is the half that cleared it."""
        self._record_reapproval()
        self._reconcile()
        self.assertTrue(
            self._markers(),
            "a reapproval REQUEST cleared the pause marker -- recording a request is not a "
            "release, and the trial it asks for has not run")

    def test_reconcile_BOTH_decisions_keeps_the_marker(self):
        """THE REPRODUCED DEFECT. Both records bind; the marker must still stand."""
        self._record_reapproval()
        self._record_keep_disabled()
        self._reconcile()
        self.assertTrue(
            self._markers(),
            "both decisions recorded and the marker was cleared -- this is the state that "
            "reported green while also reporting the capability switched off")

    # -- the cross-product, on HEALTH ------------------------------------

    def test_health_BOTH_decisions_does_not_report_normal(self):
        """The machine must not say 'running normally' about a held capability."""
        self._record_reapproval()
        self._record_keep_disabled()
        status = capability_health.overall_status(str(self.root))
        self.assertNotEqual(
            status.get("overall"), "green",
            "overall went GREEN with both decisions recorded against a held capability")
        self.assertIsNot(
            status.get("normal_status_allowed"), True,
            "normal_status_allowed was True for a held capability")

    def test_health_reapproval_only_does_not_report_normal(self):
        self._record_reapproval()
        status = capability_health.overall_status(str(self.root))
        self.assertNotEqual(status.get("overall"), "green",
                            "overall went GREEN on a reapproval request alone")


if __name__ == "__main__":
    unittest.main()


class TheReconcileNOWPROJECTSTheHoldIntoTheLedger(ConsentDecisionCrossProduct):
    """★ THE LEDGER GETS WRITTEN, and by the flow that already owns the pause.

    Inherits the fixture above deliberately: the same held capability, so these assertions are
    about the same state the cross-product covers rather than a second world."""

    def _view(self):
        return hold_ledger.active_holds(str(self.root))

    def test_PREMISE_no_ledger_exists_before_a_reconcile(self):
        self.assertEqual(self._view().status, hold_ledger.STATUS_ABSENT)

    def test_reconcile_OPENS_a_hold_with_its_class_and_its_evidence(self):
        self._reconcile()
        v = self._view()
        self.assertEqual(v.status, hold_ledger.STATUS_OK, v.reason)
        self.assertEqual(len(v.holds), 1, "reconcile did not open exactly one hold")
        h = v.holds[0]
        self.assertEqual(h.capability_id, CAP_ID)
        self.assertEqual(h.hold_class, hold_ledger.HOLD_CONSENT)
        self.assertIn(OP_KIND, h.op_kinds)
        self.assertTrue(h.cause_evidence, "a hold was opened with no evidence behind it")

    def test_reconciling_TWICE_does_not_open_a_second_hold(self):
        """IDEMPOTENT BY DERIVATION. Reconcile runs on every status read, so a non-idempotent
        recorder would append a hold per read and the reducer would then refuse the whole log
        for opening one hold twice -- a brick this project would have inflicted on itself."""
        self._reconcile()
        after_one = len(json.loads(
            (self.root / hold_ledger.LEDGER_REL).read_text(encoding="utf-8"))["events"])
        self._reconcile()
        self._reconcile()
        v = self._view()
        self.assertEqual(v.status, hold_ledger.STATUS_OK, v.reason)
        self.assertEqual(len(v.holds), 1, "repeated reconciles opened more than one hold")
        # ★ THE LOG ITSELF, not just its reduction. A mutation removing the already-open check
        # SURVIVED an assertion on the reduced state, because resolve-then-reopen of the same id
        # nets out to one hold -- the churn is invisible downstream and visible only here. An
        # append-only log that grows on every status read is a log that eventually cannot be read.
        after_three = len(json.loads(
            (self.root / hold_ledger.LEDGER_REL).read_text(encoding="utf-8"))["events"])
        self.assertEqual(after_three, after_one,
                         "the log GREW on repeated reconciles -- two extra events per status "
                         "read, invisible in the reduced state")

    def test_the_hold_the_ledger_records_REFUSES_through_the_gate(self):
        """End to end: reconcile writes the hold, and the gate's union sees it. Asserted through
        the ledger's own coarse union, which is what the gate consults."""
        self._reconcile()
        v = self._view()
        self.assertIn(OP_KIND, hold_ledger.union_op_kinds(v),
                      "the recorded hold does not appear in the union the gate reads")

    def test_a_BROKEN_ledger_does_not_break_reconcile(self):
        """The staged posture, asserted rather than assumed: the ledger is ADDITIVE today, so one
        that cannot be written must not be able to break a reconcile that has always worked.
        This inverts when the ledger becomes authoritative, and this test moves with it."""
        p = self.root / hold_ledger.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        result = self._reconcile()
        self.assertTrue(result.marker_present, "a broken ledger stopped the marker being written")
        self.assertTrue(self._markers(), "a broken ledger cost the project its pause marker")


class TheResolveSideOfTheProjection(unittest.TestCase):
    """★ THE OTHER HALF OF THE WIRING. The recorder is exercised above; without this the RESOLVE
    call sits on two clear paths that no test drives, and a mutant deleting it would survive --
    which is how a wiring comes to be believed rather than known."""

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _project(self._tmp.name)

    def _view(self):
        return hold_ledger.active_holds(str(self.root))

    def _markers(self):
        d = self.root / PAUSED_DIR_REL
        return sorted(p.name for p in d.glob("*.json")) if d.exists() else []

    def test_ACCEPTING_the_capability_clears_the_marker_AND_resolves_the_ledger_hold(self):
        # 1. reconcile while held -- the hold is opened.
        lifecycle_state.reconcile_state(str(self.root), CAP_ID)
        opened = self._view()
        self.assertEqual(len(opened.holds), 1, "PRECONDITION: no hold was opened to resolve")

        # 2. accept the capability, which is one of the two paths that clears a marker.
        accepted = _descriptor()
        for entry in (accepted if isinstance(accepted, list) else [accepted]):
            if isinstance(entry, dict):
                entry["accepted"] = True
        _write(self.root, DESCRIPTOR_REL, json.dumps(accepted, indent=2) + "\n")

        lifecycle_state.reconcile_state(str(self.root), CAP_ID)

        after = self._view()
        self.assertEqual(after.status, hold_ledger.STATUS_OK, after.reason)
        self.assertEqual(after.holds, (),
                         "the marker cleared but the ledger still reports the hold open -- the "
                         "two authorities disagree, which is the whole defect this replaces")
        self.assertEqual(self._markers(), [], "PRECONDITION: the marker was not cleared")


class TheALIASASYMMETRYIsWhyTheUnheldGuardExists(unittest.TestCase):
    """★ FOUND BY DIAGNOSING A SURVIVING MUTANT, and it is a real asymmetry in the product.

    ``_migration_open`` matches every resolved ALIAS of a capability; ``capability_hold_facts``
    matches the EXACT ``mechanism_id``. So a queue can hold migration open for this capability
    while no entry is about it under that exact name -- and the recorder is then asked to open a
    hold whose class is ``None``.

    It must open NOTHING. A hold with no class is a hold the reducer would refuse the whole log
    for, so guessing a class here would let one ambiguous queue entry brick every hold decision
    in the project."""

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # An entry that is NOT about CAP_ID under its exact name.
        self.root = _project(self._tmp.name, entries=[
            {"mechanism_id": "a_different_name", "kind": "acceptance_stale", "status": "pending"}])

    def test_no_hold_is_opened_when_no_entry_is_about_this_capability(self):
        lifecycle_state.reconcile_state(str(self.root), CAP_ID)
        v = hold_ledger.active_holds(str(self.root))
        self.assertIn(v.status, (hold_ledger.STATUS_ABSENT, hold_ledger.STATUS_OK), v.reason)
        self.assertEqual(v.holds, (),
                         "a hold was opened for a capability no queue entry is about -- its "
                         "class could only have been guessed")
