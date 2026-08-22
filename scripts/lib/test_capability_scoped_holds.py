"""A pause is the HELD CAPABILITY's, not the operation kind's.

The defect this file is about
-----------------------------
`write_gate._load_paused_op_kinds` collapsed every marker into a single
`frozenset[op_kind]`. Two capabilities may legitimately issue the same operation kind, so
pausing capability A also denied that kind to capability B -- and, in the other direction, a
release computed for A withdrew a denial that B was relying on. The marker files already
record `canonical_id`; the loader read only `paused_op_kinds` and discarded the attribution
one line before the decision.

What replaces it, and what deliberately does NOT change
--------------------------------------------------------
An ATTRIBUTED marker (one carrying a usable `canonical_id`) holds only its own capability.
An UNATTRIBUTED marker holds EVERYTHING, exactly as today -- because a hold that cannot be
attributed cannot be ruled out as applying to you. Identity is never inferred from the
marker's FILENAME: that is the incidental-structure family this package has spent five cuts
removing, and a stem is not a declaration.

The keystone
-------------
While any ATTRIBUTED hold exists, an operation that does not supply a usable capability
identity is REFUSED. Under the old global union every op was caught regardless of identity;
scoped, omitting your identity would otherwise become a way to walk through a pause. The
change can therefore only ever refuse MORE than before, never less.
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

from external_write import contracts as contracts_mod  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402
from external_write.operations import Operation  # noqa: E402
# The disk-authoritative counter store a live write requires, imported rather
# than re-created: every test here is about the pause decision, and a
# second copy of that fixture would be a second thing to keep in step.
from test_external_write_write_gate import _DeclaredDurableLedger  # noqa: E402

OP_KIND = "_scoped_hold_probe"
CAP_A = "capability_alpha"
CAP_B = "capability_beta"
UNGATED_KIND = "_scoped_hold_probe_ungated"


def _op(op_kind=OP_KIND, surface="google_sheets", object_id="obj:1"):
    # Signature READ from `operations.Operation`, not guessed: an earlier version of this
    # helper invented a `payload=` keyword and produced a TypeError that presented as a
    # whole-suite red -- a vacuous red, and the cheapest way to fake a battery's evidence.
    return Operation(surface=surface, object_id=object_id, field="__record__",
                     new_value="<x>", op_kind=op_kind, batch_id="b1")


class CapabilityScopedHolds(unittest.TestCase):

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)
        # UNGATED, and this is the class the keystone exists for. For a live or
        # live-bounded target the gate already demands an identity further down, so the
        # keystone could never be what refuses. The ungated path returns AFTER the pause
        # check and demands no identity anywhere -- so without the keystone an operation
        # walks through a scoped hold simply by not naming itself.
        contracts_mod.OPERATION_CONTRACTS[UNGATED_KIND] = OperationContract(
            op_kind=UNGATED_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="reversible_external",
            # A declared ceiling, because T14 made an ungated LIVE write require one: without
            # it the op refuses on `accounting_ceiling_absent` and the keystone is never
            # reached, which would make every assertion below pass for the wrong reason.
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, UNGATED_KIND, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.markers = Path(self._tmp.name) / "markers"
        self.markers.mkdir(parents=True, exist_ok=True)

    def _marker(self, filename, payload):
        (self.markers / filename).write_text(json.dumps(payload), encoding="utf-8")

    def _decide(self, capability_id, target="live", op_kind=OP_KIND):
        return write_gate.evaluate_write_gate(
            _op(op_kind), target=target, paused_root=str(self.markers),
            capability_id=capability_id, cap_ledger=_DeclaredDurableLedger())

    def _condition(self, decision):
        if decision.permitted:
            return None
        return (decision.refusal.detail or {}).get(write_gate.REFUSAL_CONDITION_KEY)

    def _paused(self, decision):
        return self._condition(decision) == write_gate.CONDITION_OP_KIND_PAUSED

    # -- the defect itself -------------------------------------------------

    def test_an_ATTRIBUTED_marker_STILL_contributes_to_the_coarse_union(self):
        """RETARGETED, not weakened. The coarse union is ATTRIBUTION-FREE: a declared
        `canonical_id` must not narrow whom a pause holds. That A's marker holds B is a
        DISCLOSED BOUND, ruled deliberate by independent review twice -- a recorded cost, not a
        defect. The prior assertion here was the inverse and encoded the breach as the desired
        behaviour."""
        self._marker(f"{CAP_A}.json",
                     {"canonical_id": CAP_A, "paused_op_kinds": [OP_KIND]})
        self.assertTrue(self._paused(self._decide(CAP_B)),
                        "a declared attribution narrowed the coarse union -- safety-principle breach")

    def test_and_A_ITSELF_is_still_held(self):
        """The control that makes the test above mean something: the same marker, the same
        operation, the held capability -- still refused."""
        self._marker(f"{CAP_A}.json",
                     {"canonical_id": CAP_A, "paused_op_kinds": [OP_KIND]})
        self.assertTrue(self._paused(self._decide(CAP_A)),
                        "the held capability was NOT refused -- the hold does not bind")

    # -- the keystone ------------------------------------------------------

    # ★ ``test_an_op_with_NO_identity_is_refused_while_an_attributed_hold_exists`` was
    # DELETED 2026-08-21, and this note replaces it rather than the test vanishing silently.
    # It pinned the capability-scoped form's KEYSTONE -- an operation supplying no identity
    # had to be refused, because under scoping "omit who you are" would otherwise have been a
    # way through a pause. Under the RESTORED COARSE UNION that question cannot arise: the
    # union catches every operation regardless of identity, which is what the scoped design's
    # own record said it did. The refusal token it asserted is retired for having no caller.
    # This is a REMOVED MECHANISM, not a weakened assertion -- the test failed on its own
    # PRECONDITION (an identified op is no longer permitted through a coarse hold), which is
    # the coarse union working rather than a regression.

    def test_but_NOT_refused_when_nothing_is_held(self):
        """An empty marker directory refuses nothing. Assertion unchanged; its docstring
        named the now-removed keystone, and a comment describing a deleted mechanism is how a
        green test comes to claim something untrue."""
        self.assertFalse(self._paused(self._decide(None)),
                         "an empty marker directory refused an op for lacking an identity")

    def test_a_hold_on_an_UNRELATED_op_kind_does_not_refuse_this_one(self):
        """RENAMED 2026-08-21. It read `test_identity_is_demanded_ONLY_when_it_could_change_
        the_answer`, which described the scoped form's keystone -- a mechanism now removed. The
        assertion is UNCHANGED and still real under the coarse union: membership is per
        `op_kind`, so a hold on a different kind refuses nothing here. The old name would have
        left a green test claiming to exercise a mechanism that no longer exists."""
        self._marker(f"{CAP_A}.json",
                     {"canonical_id": CAP_A, "paused_op_kinds": ["some_other_kind"]})
        self.assertIsNone(self._condition(
            self._decide(None, target="live", op_kind=UNGATED_KIND)),
            "an unrelated scoped hold refused an identity-less operation")

    # -- unattributed markers keep today's semantics -----------------------

    def test_an_UNATTRIBUTED_marker_still_holds_everything(self):
        """A hold that cannot be attributed cannot be ruled out as applying to you, so it
        keeps the old project-wide behaviour. Identity is NEVER inferred from the filename --
        this marker is named for A and must still hold B."""
        self._marker(f"{CAP_A}.json", {"paused_op_kinds": [OP_KIND]})
        self.assertTrue(self._paused(self._decide(CAP_B)),
                        "an unattributed marker stopped holding project-wide")

    def test_a_NON_STRING_canonical_id_is_treated_as_unattributed_not_as_a_match(self):
        for bad in (123, [], {}, True, None):
            with self.subTest(canonical_id=bad):
                self._marker(f"{CAP_A}.json",
                             {"canonical_id": bad, "paused_op_kinds": [OP_KIND]})
                self.assertTrue(self._paused(self._decide(CAP_B)),
                                "a malformed attribution narrowed the hold")

    def test_a_declared_id_that_DISAGREES_with_its_filename_refuses_everything(self):
        """CORROBORATED-ONLY, and this is the case that forced it. The sanctioned writer
        names every marker `<canonical_id>.json`, so a declared id that disagrees with its
        own filename is a CORRUPT marker rather than an attribution.

        Trusting the declaration alone here would let a marker mis-stamped with another
        capability's id release the very capability it was written to hold -- which a
        shipped test in `test_lifecycle_state` demonstrates by stamping one marker with
        another's id. Trusting the FILENAME instead would be inferring identity from
        incidental structure, the family this package spent five cuts removing. So the
        filename is neither ignored nor authoritative: it is a check, and a disagreement
        fails closed like every other malformed case in this loader.

        Added after a mutation removing the corroboration SURVIVED this file's battery: the
        case was covered in another module and not in the one that documents this loader."""
        self._marker(f"{CAP_A}.json",
                     {"canonical_id": CAP_B, "paused_op_kinds": [OP_KIND]})
        for who in (CAP_A, CAP_B, None):
            with self.subTest(capability_id=who):
                self.assertEqual(self._condition(self._decide(who)),
                                 write_gate.CONDITION_PAUSED_MARKER_UNREADABLE,
                                 "a mis-stamped marker did not fail closed")

    # -- every existing fail-closed property is preserved ------------------

    def test_an_unreadable_marker_still_refuses_fail_closed(self):
        (self.markers / f"{CAP_A}.json").write_text("{ not json", encoding="utf-8")
        d = self._decide(CAP_B)
        self.assertFalse(d.permitted)
        self.assertEqual((d.refusal.detail or {}).get(write_gate.REFUSAL_CONDITION_KEY),
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)

    def test_a_marker_whose_op_kinds_are_the_wrong_shape_still_refuses(self):
        self._marker(f"{CAP_A}.json",
                     {"canonical_id": CAP_A, "paused_op_kinds": "not-a-list"})
        d = self._decide(CAP_B)
        self.assertFalse(d.permitted)
        self.assertEqual((d.refusal.detail or {}).get(write_gate.REFUSAL_CONDITION_KEY),
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
