"""The one authority for what is holding a capability back.

The premise these tests hold: a hold has its OWN identity, and every question about holds is
answered by replaying one log. Nothing infers a hold from a filename or from the absence of a
record, and no refusal is reported as "nothing is holding anything".
"""

import builtins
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
from external_write import hold_ledger as hl  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402
from external_write.operations import Operation  # noqa: E402

from test_external_write_write_gate import _DeclaredDurableLedger  # noqa: E402

LEDGER_PROBE_KIND = "_hold_ledger_probe"


def _write(root: Path, events, schema=hl.SCHEMA):
    p = root / hl.LEDGER_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": schema, "events": events}), encoding="utf-8")
    return p


def _opened(eid, prev, hold_id, cap="A", cls=hl.HOLD_CONSENT, kinds=("k1",), cycle="c1"):
    return {"kind": hl.EVENT_HOLD_OPENED, "event_id": eid, "prev_event_id": prev,
            "hold_id": hold_id, "capability_id": cap, "hold_class": cls,
            "op_kinds": list(kinds), "cycle_id": cycle, "cause_evidence": [], "at": "z"}


def _resolved(eid, prev, hold_id):
    return {"kind": hl.EVENT_HOLD_RESOLVED, "event_id": eid, "prev_event_id": prev,
            "hold_id": hold_id, "at": "z"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)


class EstablishedBase(Base):
    """A project whose ledger EXISTS and holds nothing.

    ★ THIS BASE EXISTS BECAUSE APPENDING STOPPED CREATING. These classes are about commit
    semantics -- chaining, batching, compare-and-swap, append-only-ness -- and every one of them
    used to reach its first append against a project that had no ledger at all, which SILENTLY
    CREATED one. That was the defect: a log could come into existence as a side effect of
    recording a single hold, so a derivation that had deliberately aborted rather than understate
    could be completed one statement later by a different writer.

    An established-and-empty ledger has a ``None`` head, exactly as an absent one reduced to, so
    every first append in these classes still passes ``expected_head_event_id=None`` unchanged.
    What changed is that the project now legitimately HAS the authority these tests append to.

    ``Base`` itself is deliberately NOT changed: its own subclasses assert that an ABSENT ledger
    is not OK and not trustworthy, and establishing one in the shared fixture would delete the
    distinction those tests exist to hold.
    """

    def setUp(self):
        super().setUp()
        hl.establish_ledger(str(self.root), initial_holds=[])
        self._established_bytes = (self.root / hl.LEDGER_REL).read_bytes()

    def assertLedgerUnchanged(self, why="a refused write changed the log"):
        """★ THE ASSERTION THAT REPLACED "the file does not exist", AND IT IS STRICTLY STRONGER.

        These tests assert that a REFUSED write wrote nothing. While appending could create the
        log, "nothing was written" and "no file exists" were the same observation, so the weaker
        one was what got asserted. Now that the fixture legitimately HAS a ledger, absence can no
        longer stand in -- and the honest form turns out to be better: BYTE-IDENTICAL to what was
        there before the refusal. A file that exists and was rewritten with the same holds would
        have passed the old check trivially and fails this one.
        """
        self.assertEqual((self.root / hl.LEDGER_REL).read_bytes(),
                         self._established_bytes, why)


class TheFourStatusesAreDistinct(Base):

    def test_ABSENT_is_not_ok_and_is_not_trustworthy(self):
        """An absent authority is NOT 'nothing is holding anything'. This is the inversion the
        status field exists to make un-writable by accident."""
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_ABSENT)
        self.assertFalse(v.trustworthy)
        self.assertEqual(v.holds, ())

    def test_UNREADABLE_when_the_file_is_not_json(self):
        p = self.root / hl.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_UNREADABLE)
        self.assertFalse(v.trustworthy)

    def test_MALFORMED_on_a_foreign_schema(self):
        _write(self.root, [], schema="something-else/v9")
        self.assertEqual(hl.active_holds(str(self.root)).status, hl.STATUS_MALFORMED)

    def test_OK_and_empty_is_a_REAL_answer_distinct_from_absent(self):
        _write(self.root, [])
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_OK)
        self.assertTrue(v.trustworthy)
        self.assertEqual(v.holds, ())


class TheReducer(Base):

    def test_one_open_hold_is_reported_with_its_identity(self):
        _write(self.root, [_opened("e1", None, "h1", cap="A", kinds=("k1", "k2"))])
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_OK)
        self.assertEqual(len(v.holds), 1)
        h = v.holds[0]
        self.assertEqual((h.hold_id, h.capability_id, h.hold_class), ("h1", "A", hl.HOLD_CONSENT))
        self.assertEqual(h.op_kinds, frozenset({"k1", "k2"}))
        self.assertEqual(v.head_event_id, "e1")

    def test_a_resolved_hold_is_gone(self):
        _write(self.root, [_opened("e1", None, "h1"), _resolved("e2", "e1", "h1")])
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_OK)
        self.assertEqual(v.holds, ())

    def test_reopening_after_resolve_is_a_NEW_hold_and_is_active(self):
        _write(self.root, [_opened("e1", None, "h1"), _resolved("e2", "e1", "h1"),
                           _opened("e3", "e2", "h2")])
        v = hl.active_holds(str(self.root))
        self.assertEqual([h.hold_id for h in v.holds], ["h2"])


class MalformedSequencesREFUSE(Base):
    """Every one of these is a log that cannot be trusted to say what is open. None of them may
    read as OK-with-no-holds."""

    def _malformed(self, events, because):
        _write(self.root, events)
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_MALFORMED, because)
        self.assertEqual(v.holds, (), "a refusal reported holds")

    def test_a_broken_chain(self):
        self._malformed([_opened("e1", None, "h1"), _opened("e2", "WRONG", "h2")],
                        "an event that does not chain was accepted")

    def test_resolve_without_open(self):
        self._malformed([_resolved("e1", None, "ghost")],
                        "a hold was resolved that was never open")

    def test_double_open_of_one_hold(self):
        self._malformed([_opened("e1", None, "h1"), _opened("e2", "e1", "h1")],
                        "one hold was opened twice")

    def test_unknown_event_kind(self):
        self._malformed([{"kind": "invented", "event_id": "e1", "prev_event_id": None,
                          "hold_id": "h1"}],
                        "an unreadable transition was ignored instead of refusing")

    def test_unknown_hold_class(self):
        self._malformed([_opened("e1", None, "h1", cls="brand_new_class")],
                        "a class this build cannot read was guessed at")

    def test_no_op_kinds(self):
        self._malformed([_opened("e1", None, "h1", kinds=())],
                        "a hold holding nothing was accepted")

    def test_no_capability(self):
        self._malformed([_opened("e1", None, "h1", cap="  ")],
                        "a hold naming nobody was accepted")

    def test_no_cycle(self):
        self._malformed([_opened("e1", None, "h1", cycle="")],
                        "a hold with no cycle was accepted")

    def test_an_event_that_is_not_an_object(self):
        self._malformed(["nope"], "a non-object event was accepted")

    def test_events_not_a_list(self):
        p = self.root / hl.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"schema": hl.SCHEMA, "events": {"a": 1}}), encoding="utf-8")
        self.assertEqual(hl.active_holds(str(self.root)).status, hl.STATUS_MALFORMED)


class TheTwoQUESTIONSAreTwoFUNCTIONS(Base):
    """The ordinary path must not be able to reach an attributed answer. That is enforced by the
    union function taking no capability and returning no attribution, not by a convention."""

    def setUp(self):
        super().setUp()
        # ★ FIXTURE STRENGTHENED after a mutation SURVIVED. B originally declared only
        # ``shared``, which A already declared -- so a mutant unioning just the FIRST hold
        # produced the identical answer and the test could not see it. B now carries a kind
        # nobody else has, which is what makes "every hold contributes" falsifiable.
        _write(self.root, [_opened("e1", None, "h1", cap="A", kinds=("shared", "onlyA")),
                           _opened("e2", "e1", "h2", cap="B", kinds=("shared", "onlyB"),
                                   cls=hl.HOLD_INTEGRITY)])
        self.view = hl.active_holds(str(self.root))

    def test_the_union_is_coarse_and_carries_no_attribution(self):
        self.assertEqual(hl.union_op_kinds(self.view),
                         frozenset({"shared", "onlyA", "onlyB"}),
                         "the union dropped a hold's kinds")

    def test_union_op_kinds_accepts_no_capability_argument(self):
        """Asserted over the SIGNATURE, so the coarse question cannot acquire an attributed
        answer through a parameter later."""
        import inspect
        params = list(inspect.signature(hl.union_op_kinds).parameters)
        self.assertEqual(params, ["view"], f"union_op_kinds grew a parameter: {params}")

    def test_contributing_holds_names_every_contributor(self):
        got = {(h.capability_id, h.hold_class) for h in hl.contributing_holds(self.view, "shared")}
        self.assertEqual(got, {("A", hl.HOLD_CONSENT), ("B", hl.HOLD_INTEGRITY)})

    def test_contributing_holds_for_a_single_owner_kind(self):
        got = [h.capability_id for h in hl.contributing_holds(self.view, "onlyA")]
        self.assertEqual(got, ["A"])

    def test_contributing_holds_is_empty_for_an_unheld_kind(self):
        self.assertEqual(hl.contributing_holds(self.view, "unheld"), ())


class Appending(EstablishedBase):

    def test_it_appends_and_chains(self):
        first = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                                expected_head_event_id=None, capability_id="A",
                                hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1")
        v = hl.active_holds(str(self.root))
        self.assertEqual(v.status, hl.STATUS_OK)
        self.assertEqual(v.head_event_id, first)
        second = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="h1",
                                 expected_head_event_id=first)
        v2 = hl.active_holds(str(self.root))
        self.assertEqual(v2.holds, ())
        self.assertEqual(v2.head_event_id, second)

    def test_a_STALE_head_is_REFUSED_and_writes_nothing(self):
        """Compare-and-swap: a caller that did not see the current head does not get to append."""
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1")
        before = (self.root / hl.LEDGER_REL).read_text(encoding="utf-8")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h2",
                            expected_head_event_id=None, capability_id="B",
                            hold_class=hl.HOLD_CONSENT, op_kinds=["k2"], cycle_id="c2")
        self.assertEqual((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"), before,
                         "a refused append still wrote")

    def test_a_RETRY_with_the_same_event_id_is_idempotent(self):
        """A lost success message must not become a second transition, and must not be reported
        as nothing-recorded."""
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                        event_id="fixed-1")
        again = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                               expected_head_event_id=None, capability_id="A",
                               hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                               event_id="fixed-1")
        self.assertEqual(again, "fixed-1")
        raw = json.loads((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"))
        self.assertEqual(len(raw["events"]), 1, "the retry appended a duplicate")

    def test_it_REFUSES_to_append_onto_an_untrustworthy_log(self):
        p = self.root / hl.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1")

    def test_it_REFUSES_a_transition_that_would_break_the_log(self):
        """Validated BEFORE the write: a resolve for a hold that is not open never lands."""
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="ghost",
                            expected_head_event_id=None)
        self.assertLedgerUnchanged("a refused append created the log")

    def test_an_unknown_kind_is_refused_before_any_lock_or_write(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind="invented", hold_id="h1",
                            expected_head_event_id=None)



class ACauseThatMOVEDIsONETransaction(EstablishedBase):
    """Resolving the old hold and opening its replacement is ONE commit, not two.

    THE FAIL-OPEN THIS FORBIDS. When a cause moves, the recorder resolves the prior hold and
    opens a new one. Done as two separately-locked appends, a crash or a competing writer between
    them leaves the old hold resolved and the new one never opened -- so the ledger reports NO
    active hold for a capability that is genuinely held. Today the marker union masks that; the
    moment the ledger is authoritative it is a fail-open at a write-authorizing surface.
    """

    Q1 = [{"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending"}]
    Q2 = [{"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending",
           "recorded_at": "2026-01-01T00:00:00Z"}]

    def _record(self, queue):
        from external_write import lifecycle_state as ls
        ls._record_hold_in_ledger(self.root, "alpha", queue, ["k1"])

    def _active(self):
        return hl.active_holds(str(self.root))

    def test_PRECONDITION_a_moved_cause_resolves_the_old_hold_and_opens_a_NEW_one(self):
        """POSITIVE CONTROL, run first: it proves the cause-moved branch is actually reached.

        Without this the injection test below could pass for the wrong reason -- a branch that
        never executes cannot leave a capability unheld either.
        """
        self._record(self.Q1)
        first = self._active()
        self.assertEqual(first.status, hl.STATUS_OK, first.reason)
        self.assertEqual(len(first.holds), 1, "the first record did not open a hold")
        first_id = first.holds[0].hold_id

        self._record(self.Q2)
        second = self._active()
        self.assertEqual(len(second.holds), 1,
                         "a moved cause should leave exactly one active hold")
        self.assertNotEqual(second.holds[0].hold_id, first_id,
                            "the hold id did not move, so the cause-moved branch was NOT "
                            "reached and the injection test below would be vacuous")

    def test_a_failure_DURING_the_moved_cause_commit_leaves_the_ORIGINAL_hold_intact(self):
        """The atomicity property, asserted against the ONE commit the fix actually performs.

        ★ THIS TEST REPLACES A VACUOUS ONE, and the reason is worth keeping. Its first version
        installed the failure on the SECOND ledger write, because the defect it was written
        against performed two. The fix collapsed those into one commit -- so after the fix the
        injection never fired at all, the commit simply succeeded, and the assertion "the
        capability still has one active hold" was satisfied by success rather than by atomicity.
        It went from a real red to a green that established nothing, which is the precise shape
        this project keeps catching: a test that passes for the wrong reason once the code it
        describes has changed under it.

        The property that actually matters: if the single commit fails, NEITHER half lands -- the
        prior hold is still open and un-resolved, rather than resolved with no replacement.
        """
        self._record(self.Q1)
        first = self._active()
        self.assertEqual(len(first.holds), 1)
        original_id = first.holds[0].hold_id

        real = hl._atomic_write
        attempts = {"n": 0}

        def fail_every_write(path, text):
            attempts["n"] += 1
            raise OSError("injected failure during the moved-cause commit")

        hl._atomic_write = fail_every_write
        self.addCleanup(lambda: setattr(hl, "_atomic_write", real))
        self._record(self.Q2)          # the recorder swallows exceptions by design
        hl._atomic_write = real

        self.assertEqual(attempts["n"], 1,
                         "the injection did not fire, so this test proves nothing about "
                         "atomicity (it fired %d times)" % attempts["n"])
        view = self._active()
        self.assertEqual(len(view.holds), 1,
                         "a failed moved-cause commit left %d active holds; neither half of the "
                         "transition may land" % len(view.holds))
        self.assertEqual(view.holds[0].hold_id, original_id,
                         "the ORIGINAL hold must survive untouched -- a resolve that landed "
                         "without its replacement is the fail-open this transaction prevents")


class TheBatchCommitIsONEWrite(EstablishedBase):
    """``append_events`` -- the one commit implementation, exercised directly.

    First red here is "the symbol does not exist", which is the correct first red for a function
    being introduced and is stated rather than dressed up as a behavioural failure.
    """

    def _open(self, hold_id, cycle):
        return {"kind": hl.EVENT_HOLD_OPENED, "hold_id": hold_id, "capability_id": "A",
                "hold_class": hl.HOLD_CONSENT, "op_kinds": ["k1"], "cycle_id": cycle,
                "cause_evidence": []}

    def test_a_batch_of_two_is_committed_in_exactly_ONE_write(self):
        real = hl._atomic_write
        state = {"calls": 0}

        def counting(path, text):
            state["calls"] += 1
            return real(path, text)

        hl._atomic_write = counting
        self.addCleanup(lambda: setattr(hl, "_atomic_write", real))

        hl.append_events(str(self.root), transitions=[self._open("h1", "c1"),
                                                     self._open("h2", "c2")],
                         expected_head_event_id=None)
        self.assertEqual(state["calls"], 1,
                         "a batch of two transitions performed %d writes" % state["calls"])
        self.assertEqual(len(hl.active_holds(str(self.root)).holds), 2)

    def test_an_EMPTY_batch_is_REFUSED_rather_than_silently_succeeding(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_events(str(self.root), transitions=[], expected_head_event_id=None)
        self.assertLedgerUnchanged()

    def test_a_batch_whose_END_STATE_would_be_malformed_is_refused_ENTIRELY(self):
        """The second transition is illegal, so the FIRST must not land either."""
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_events(
                str(self.root),
                transitions=[self._open("h1", "c1"), self._open("h1", "c1")],
                expected_head_event_id=None)
        self.assertLedgerUnchanged("a refused batch created the ledger")

    def test_a_STALE_head_refuses_the_WHOLE_batch(self):
        hl.append_events(str(self.root), transitions=[self._open("h1", "c1")],
                         expected_head_event_id=None)
        before = (self.root / hl.LEDGER_REL).read_text(encoding="utf-8")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_events(str(self.root), transitions=[self._open("h2", "c2")],
                             expected_head_event_id="hev-not-the-head")
        self.assertEqual((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"), before)

    def test_append_event_still_behaves_as_before_through_the_shared_commit(self):
        """``append_event`` delegates now; its contract must be unchanged."""
        eid = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                              expected_head_event_id=None, capability_id="A",
                              hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                              cause_evidence=[])
        self.assertTrue(eid.startswith("hev-"))
        again = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                                expected_head_event_id=None, capability_id="A",
                                hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                                cause_evidence=[], event_id=eid)
        self.assertEqual(again, eid, "the idempotent-retry contract changed")
        self.assertEqual(len(hl.active_holds(str(self.root)).holds), 1)



# ---------------------------------------------------------------------------------------------
# RESTORED 2026-08-22. These three classes were destroyed by an append that rebuilt the file as
# head + new + the ``if __name__`` block, when the original file carried these classes AFTER that
# block -- so everything past it was dropped. The file is untracked, so git held no copy; they
# were recovered from the pre-edit bytecode in the interpreter's cache (docstrings, constants,
# assertion messages and call shapes all came back verbatim) and are reinstated here BEFORE the
# ``if __name__`` block so the same append cannot drop them again.
# ---------------------------------------------------------------------------------------------


class TheLedgerACTUALLYREFUSESThroughTheRealGate(EstablishedBase):

    def setUp(self):
        super().setUp()
        contracts_mod.OPERATION_CONTRACTS[LEDGER_PROBE_KIND] = OperationContract(
            op_kind=LEDGER_PROBE_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, LEDGER_PROBE_KIND, None)
        self.markers = self.root / "markers"
        self.markers.mkdir(parents=True, exist_ok=True)

    def _decide(self):
        return write_gate.evaluate_write_gate(
            Operation(surface="google_sheets", op_kind=LEDGER_PROBE_KIND, batch_id="b1"),
            target="live", paused_root=str(self.markers), capability_id="A",
            cap_ledger=_DeclaredDurableLedger(), project_root=str(self.root))

    def _condition(self, d):
        return None if d.permitted else (d.refusal.detail or {}).get(
            write_gate.REFUSAL_CONDITION_KEY)

    def test_PRECONDITION_with_no_ledger_and_no_marker_the_pause_does_not_refuse(self):
        """Without this the refusal below could be any other gate condition."""
        self.assertNotEqual(self._condition(self._decide()),
                            write_gate.CONDITION_OP_KIND_PAUSED,
                            "precondition failed -- something already reports this op paused")

    def test_an_OPEN_LEDGER_HOLD_refuses_the_op_with_NO_marker_present(self):
        """The wiring. No marker exists; the ledger alone produces the refusal."""
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=[LEDGER_PROBE_KIND],
                        cycle_id="c1")
        self.assertEqual(sorted(p.name for p in self.markers.glob("*.json")), [],
                         "a marker existed -- this test would not isolate the ledger")
        self.assertEqual(self._condition(self._decide()),
                         write_gate.CONDITION_OP_KIND_PAUSED,
                         "an open ledger hold did not refuse the operation")

    def test_a_RESOLVED_ledger_hold_no_longer_refuses(self):
        first = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                                expected_head_event_id=None, capability_id="A",
                                hold_class=hl.HOLD_CONSENT, op_kinds=[LEDGER_PROBE_KIND],
                                cycle_id="c1")
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="h1",
                        expected_head_event_id=first)
        self.assertNotEqual(self._condition(self._decide()),
                            write_gate.CONDITION_OP_KIND_PAUSED,
                            "a resolved hold still refused")

    def test_a_hold_on_ANOTHER_op_kind_does_not_refuse_this_one(self):
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["some_other_kind"],
                        cycle_id="c1")
        self.assertNotEqual(self._condition(self._decide()),
                            write_gate.CONDITION_OP_KIND_PAUSED,
                            "a hold on an unrelated kind refused this one")

    def test_an_UNTRUSTWORTHY_ledger_does_not_brick_the_project(self):
        """Deliberate at this stage: the ledger is not yet the authority, so a broken one must
        not refuse everything for a project whose real holds are still in its markers. This will
        become a refusal when the ledger BECOMES the authority, and the test moves with it."""
        p = self.root / hl.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        self.assertEqual(hl.active_holds(str(self.root)).status, hl.STATUS_UNREADABLE)
        self.assertNotEqual(self._condition(self._decide()),
                            write_gate.CONDITION_OP_KIND_PAUSED,
                            "an unreadable ledger refused everything")

    def test_a_project_with_NO_LEDGER_MODULE_is_not_bricked_and_is_not_refused(self):
        """The import route -- a project whose emitted library predates the ledger entirely.

        This was the one route to an empty ledger contribution with NO test at all. It matters
        because it is the version-skew case: the module ships in the emitted set, so any project
        that has not taken that release simply does not have it, and the gate must fall back to
        the markers rather than fault.

        The positive control is built into the test: with the module importable the gate REFUSES,
        and only then is the module removed. Without that first assertion, a test that merely
        observed "not refused" could be passing because the fixture never held anything.
        """
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=[LEDGER_PROBE_KIND],
                        cycle_id="c1")
        self.assertEqual(self._condition(self._decide()),
                         write_gate.CONDITION_OP_KIND_PAUSED,
                         "PRECONDITION: the ledger hold must refuse while the module is present, "
                         "or removing the module proves nothing")

        real_import = builtins.__import__

        def _module_absent(name, *args, **kwargs):
            fromlist = args[2] if len(args) > 2 else kwargs.get("fromlist")
            if name == "external_write" and fromlist and "hold_ledger" in fromlist:
                raise ImportError("simulated project whose emitted library predates the ledger")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = _module_absent
        try:
            self.assertNotEqual(self._condition(self._decide()),
                                write_gate.CONDITION_OP_KIND_PAUSED,
                                "a project with no ledger module was refused by the ledger route "
                                "-- version skew must fall back to the markers, not fault")
        finally:
            builtins.__import__ = real_import

    def test_the_ledger_refusal_is_ATTRIBUTION_FREE(self):
        """A hold owned by capability B refuses capability A's operation, because the union the
        gate reads carries no attribution. That is the coarse rule, deliberately."""
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="SOMEONE_ELSE",
                        hold_class=hl.HOLD_CONSENT, op_kinds=[LEDGER_PROBE_KIND],
                        cycle_id="c1")
        self.assertEqual(self._condition(self._decide()),
                         write_gate.CONDITION_OP_KIND_PAUSED,
                         "attribution narrowed the ledger union -- it must be coarse")


class WhyTheGatesTrustworthyGuardIsBeltAndBraces(Base):

    def test_no_untrustworthy_status_ever_carries_holds(self):
        cases = {}
        cases[hl.active_holds(str(self.root))] = hl.STATUS_ABSENT
        p = self.root / hl.LEDGER_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        cases[hl.active_holds(str(self.root))] = hl.STATUS_UNREADABLE
        _write(self.root, [_resolved("e1", None, "ghost")])
        cases[hl.active_holds(str(self.root))] = hl.STATUS_MALFORMED
        for view, expected in cases.items():
            with self.subTest(status=expected):
                self.assertEqual(view.status, expected,
                                 "the fixture did not reach that status")
                self.assertFalse(view.trustworthy)
                self.assertEqual(view.holds, (),
                                 "an untrustworthy view carried holds -- the gate's guard is no "
                                 "longer redundant and must now be proven to fire")


class TheLedgerItselfRefusesAClasslessHold(EstablishedBase):

    def test_appending_an_open_event_with_NO_class_is_refused_and_writes_nothing(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=None, op_kinds=["k1"], cycle_id="c1")
        self.assertLedgerUnchanged("a classless hold created the log")

    def test_appending_an_open_event_with_an_UNRECOGNISED_class_is_refused(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class="a_class_from_a_newer_build", op_kinds=["k1"],
                            cycle_id="c1")

    def test_appending_an_open_event_with_NO_op_kinds_is_refused(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=hl.HOLD_CONSENT, op_kinds=[], cycle_id="c1")


class TheLedgerREFUSESWhatItCannotFaithfullyRecord(EstablishedBase):
    """Payload validation and event identity. Every case here was found by external review.

    The shape common to all of them: the log accepted something it could not faithfully mean,
    and a consumer then read a hold that was not the hold anybody asked for. Two of these
    SHRINK the refusal set, which is the fail-open direction.
    """

    def test_a_STRING_op_kinds_is_REFUSED_rather_than_exploded_into_characters(self):
        """The fail-open both reviewers found independently.

        ``list("gmail.labels.modify")`` is a list of non-empty strings, so the reducer's own
        shape check passes and the log reports OK -- while the operation actually named is NOT
        held. A caller type error silently shrank the refusal set.
        """
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=hl.HOLD_INTEGRITY,
                            op_kinds="gmail.labels.modify",
                            cycle_id="c1")
        self.assertLedgerUnchanged("a string op_kinds created the log")

    def test_a_NON_LIST_cause_evidence_is_REFUSED_rather_than_reduced_to_its_keys(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                            cause_evidence={"cause": "x"})
        self.assertLedgerUnchanged()

    def test_a_BLANK_op_kind_inside_the_list_is_REFUSED(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None, capability_id="A",
                            hold_class=hl.HOLD_CONSENT, op_kinds=["k1", "  "], cycle_id="c1")

    def test_a_RETRY_id_reused_for_DIFFERENT_CONTENT_is_REFUSED(self):
        """The retry fast path compared only event ids, and ran BEFORE the head check.

        So a caller could reuse an id with an entirely different hold, capability, class and
        operation kind, pass a stale expected head, and be told it succeeded -- while nothing was
        written and the durable event described something else.
        """
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                        event_id="same")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED,
                            hold_id="TOTALLY_DIFFERENT",
                            expected_head_event_id="a-stale-head", capability_id="B",
                            hold_class=hl.HOLD_INTEGRITY, op_kinds=["k99"], cycle_id="c99",
                            event_id="same")

    def test_a_RETRY_id_reused_for_DIFFERENT_CONTENT_at_the_CORRECT_predecessor_is_REFUSED(self):
        """The DISCRIMINATING case for the content check, added after a mutation SURVIVED.

        The sibling test above supplies both a reused id AND a stale expected head, so removing
        the content comparison changes nothing there -- the predecessor check catches it first.
        That is cause (c), a second guard covering the same case, and it meant the content
        comparison was not actually pinned by anything.

        Here the predecessor is CORRECT (the reused event is the whole log, so its predecessor is
        ``None``, which is exactly what this caller passes), so the ONLY thing that can refuse is
        the comparison of what the durable event actually says.
        """
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                        expected_head_event_id=None, capability_id="A",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                        event_id="e-one")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id=None,          # CORRECT predecessor
                            capability_id="A", hold_class=hl.HOLD_CONSENT,
                            op_kinds=["k1", "k2"],                # DIFFERENT payload
                            cycle_id="c1", event_id="e-one")
        # and the durable event is untouched
        view = hl.active_holds(str(self.root))
        self.assertEqual(sorted(view.holds[0].op_kinds), ["k1"])

    def test_a_RETRY_with_MATCHING_content_but_the_WRONG_predecessor_is_REFUSED(self):
        first = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                                expected_head_event_id=None, capability_id="A",
                                hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                                event_id="e-one")
        self.assertEqual(first, "e-one")
        with self.assertRaises(hl.HoldLedgerError):
            hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                            expected_head_event_id="not-the-real-predecessor",
                            capability_id="A", hold_class=hl.HOLD_CONSENT, op_kinds=["k1"],
                            cycle_id="c1", event_id="e-one")

    def test_a_GENUINE_retry_still_succeeds_and_writes_no_duplicate(self):
        """CONTROL for the two refusals above: the idempotency contract must still hold."""
        eid = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                              expected_head_event_id=None, capability_id="A",
                              hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                              event_id="e-one")
        again = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="h1",
                                expected_head_event_id=None, capability_id="A",
                                hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id="c1",
                                event_id="e-one")
        self.assertEqual(again, eid)
        self.assertEqual(len(hl.active_holds(str(self.root)).holds), 1)

    def test_a_DUPLICATE_event_id_anywhere_in_the_log_is_MALFORMED(self):
        """The ABA hazard: with ``e1 -> e2 -> e1`` the head returns to ``e1``, so a writer
        holding a stale snapshot that ended at the FIRST ``e1`` passes the compare-and-swap."""
        _write(self.root, [_opened("e1", None, "h1"),
                           _resolved("e2", "e1", "h1"),
                           _opened("e1", "e2", "h2", cap="B", cycle="c2")])
        view = hl.active_holds(str(self.root))
        self.assertEqual(view.status, hl.STATUS_MALFORMED,
                         "a log with a repeated event id reduced cleanly, so the head can "
                         "return to an earlier value and a stale writer wins the CAS")

    def test_a_RESOLVED_hold_id_may_not_be_REOPENED_with_a_new_meaning(self):
        """A hold's identity is immutable. Reopening ``h1`` for another capability and class
        makes any decision bound to ``h1`` ambiguous."""
        _write(self.root, [_opened("e1", None, "h1", cap="A", cls=hl.HOLD_CONSENT),
                           _resolved("e2", "e1", "h1"),
                           _opened("e3", "e2", "h1", cap="B", cls=hl.HOLD_INTEGRITY,
                                   cycle="c9")])
        self.assertEqual(hl.active_holds(str(self.root)).status, hl.STATUS_MALFORMED)

    def test_CONTROL_a_DIFFERENT_hold_id_may_be_opened_after_a_resolve(self):
        """Without this, the refusal above could be forbidding all post-resolve activity."""
        _write(self.root, [_opened("e1", None, "h1"),
                           _resolved("e2", "e1", "h1"),
                           _opened("e3", "e2", "h2", cycle="c2")])
        view = hl.active_holds(str(self.root))
        self.assertEqual(view.status, hl.STATUS_OK, view.reason)
        self.assertEqual([h.hold_id for h in view.holds], ["h2"])


class AChangedPAYLOADUnderTheSameCauseMustMoveTheHold(EstablishedBase):
    """Same cause, different enforcement payload: the ledger must not keep the stale one."""

    Q = [{"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending"}]

    def _record(self, kinds):
        from external_write import lifecycle_state as ls
        ls._record_hold_in_ledger(self.root, "alpha", self.Q, kinds)

    def test_the_recorded_op_kinds_FOLLOW_the_caller_when_the_cause_is_unchanged(self):
        self._record(["k1"])
        self.assertEqual(sorted(self._only().op_kinds), ["k1"])
        self._record(["k2"])
        self.assertEqual(sorted(self._only().op_kinds), ["k2"],
                         "the ledger kept the stale operation kinds -- under ledger-only "
                         "authority that fails to refuse the kind actually held")

    def test_an_UNCHANGED_payload_does_not_grow_the_log(self):
        """CONTROL: the fix must not make every status read append a transition."""
        self._record(["k1"])
        before = (self.root / hl.LEDGER_REL).read_text(encoding="utf-8")
        self._record(["k1"])
        self.assertEqual((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"), before,
                         "an unchanged payload appended to the log")

    def _only(self):
        view = hl.active_holds(str(self.root))
        self.assertEqual(view.status, hl.STATUS_OK, view.reason)
        self.assertEqual(len(view.holds), 1, "expected exactly one active hold")
        return view.holds[0]


class DerivedIdentityDoesNotDependOnINCIDENTALORDER(Base):
    """A cause's identity must not change because its evidence was listed in a different order.

    Found by external review. The shared reduction preserves the order the migration queue
    happened to be in, and any of the many writers that rewrite that queue can reorder it. With
    an order-sensitive digest, a purely cosmetic reordering produced a NEW cycle -- and therefore
    a new hold identity -- so the recorder resolved the existing hold and opened a replacement as
    though the cause had MOVED when nothing about it had changed. Log churn on a read path, with
    "the cause moved" semantics firing for a cause that did not.
    """

    A = {"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending", "n": 1}
    B = {"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending", "n": 2}

    def test_reordering_the_evidence_does_not_change_the_cycle(self):
        self.assertEqual(hl.derive_cycle_id([self.A, self.B]),
                         hl.derive_cycle_id([self.B, self.A]),
                         "the cause identity moved because its evidence was listed in the other "
                         "order")

    def test_CONTROL_different_evidence_still_yields_a_different_cycle(self):
        """Without this, the equality above could be a digest that ignores its input."""
        other = dict(self.A, n=99)
        self.assertNotEqual(hl.derive_cycle_id([self.A, self.B]),
                            hl.derive_cycle_id([self.A, other]),
                            "the digest no longer discriminates its input at all")

    def test_CONTROL_dictionary_key_order_was_already_canonical(self):
        self.assertEqual(hl.derive_cycle_id([{"x": 1, "y": 2}]),
                         hl.derive_cycle_id([{"y": 2, "x": 1}]))

    def test_the_hold_id_is_likewise_order_independent_in_its_op_kinds(self):
        self.assertEqual(hl.derive_hold_id("A", "c1", hl.HOLD_CONSENT, ["k1", "k2"]),
                         hl.derive_hold_id("A", "c1", hl.HOLD_CONSENT, ["k2", "k1"]))
        self.assertNotEqual(hl.derive_hold_id("A", "c1", hl.HOLD_CONSENT, ["k1"]),
                            hl.derive_hold_id("A", "c1", hl.HOLD_CONSENT, ["k1", "k2"]),
                            "CONTROL: a genuinely different payload must still differ")


class ACapabilityMayHaveMORETHANONEHoldAndAllOfThemMustClear(EstablishedBase):
    """The reducer keys by hold id, so two active holds for one capability are a VALID state.

    Found by external review, and the inconsistency was between the model and its callers rather
    than inside either: the log permits a capability to be held by two distinct causes at once --
    which is the point of giving a hold its own identity -- while the resolve path took the FIRST
    matching hold and stopped. So clearing a capability's marker could leave the log still holding
    it, with no marker left to explain why: the two-authorities-disagree defect this log exists to
    end, occurring inside the log's own writer, and an unclearable refusal under ledger authority.
    """

    def _two_holds(self):
        hl.append_events(str(self.root), transitions=[
            {"kind": hl.EVENT_HOLD_OPENED, "hold_id": "hA", "capability_id": "alpha",
             "hold_class": hl.HOLD_CONSENT, "op_kinds": ["k1"], "cycle_id": "c1"},
            {"kind": hl.EVENT_HOLD_OPENED, "hold_id": "hB", "capability_id": "alpha",
             "hold_class": hl.HOLD_INTEGRITY, "op_kinds": ["k2"], "cycle_id": "c2"},
        ], expected_head_event_id=None)

    def test_PRECONDITION_both_holds_are_active_and_both_refuse(self):
        self._two_holds()
        view = hl.active_holds(str(self.root))
        self.assertEqual(sorted(h.hold_id for h in view.holds), ["hA", "hB"])
        self.assertEqual(sorted(hl.union_op_kinds(view)), ["k1", "k2"])

    def test_resolving_the_capability_clears_EVERY_hold_it_has(self):
        from external_write import lifecycle_state as ls
        self._two_holds()
        ls._resolve_hold_in_ledger(self.root, "alpha")
        view = hl.active_holds(str(self.root))
        self.assertEqual(view.status, hl.STATUS_OK, view.reason)
        self.assertEqual([h.hold_id for h in view.holds], [],
                         "the capability's marker is cleared and the log still holds it -- "
                         "two authorities disagreeing, with no marker left to explain why")
        self.assertEqual(sorted(hl.union_op_kinds(view)), [])

    def test_ANOTHER_capabilitys_hold_is_NOT_resolved(self):
        """CONTROL: resolve-all must be scoped to the capability, not to the log."""
        from external_write import lifecycle_state as ls
        self._two_holds()
        view = hl.active_holds(str(self.root))
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id="hOther",
                        expected_head_event_id=view.head_event_id, capability_id="beta",
                        hold_class=hl.HOLD_CONSENT, op_kinds=["k9"], cycle_id="c9")
        ls._resolve_hold_in_ledger(self.root, "alpha")
        after = hl.active_holds(str(self.root))
        self.assertEqual([h.hold_id for h in after.holds], ["hOther"],
                         "resolving one capability touched another's hold")

    def test_RECORDING_a_new_cause_clears_every_prior_hold_for_that_capability(self):
        from external_write import lifecycle_state as ls
        self._two_holds()
        queue = [{"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending"}]
        ls._record_hold_in_ledger(self.root, "alpha", queue, ["k3"])
        view = hl.active_holds(str(self.root))
        self.assertEqual(len(view.holds), 1,
                         "recording a new cause left %d holds; every prior hold for the "
                         "capability must be resolved in the same transaction"
                         % len(view.holds))
        self.assertEqual(sorted(view.holds[0].op_kinds), ["k3"])


class TheLogIsAPPENDONLYAndNothingElseAssertedThat(EstablishedBase):
    """History is the contract, and every other test in this file reads the REDUCED state.

    Found by external review, and it is the sharpest of its test findings: an implementation that
    destructively rewrote the log to contain only the CURRENT open set would pass essentially
    everything here. ``test_a_resolved_hold_is_gone`` asks whether a resolved hold is gone from the
    view -- and it is gone from the view of a truncating implementation too. The module's central
    claim is that it is an APPEND-ONLY LOG OF TRANSITIONS, and nothing was checking the log.

    These assertions read the file, not the view.
    """

    def _events(self):
        raw = json.loads((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], hl.SCHEMA)
        return raw["events"]

    def _open(self, hold_id, cycle, head, cap="A"):
        return hl.append_event(str(self.root), kind=hl.EVENT_HOLD_OPENED, hold_id=hold_id,
                               expected_head_event_id=head, capability_id=cap,
                               hold_class=hl.HOLD_CONSENT, op_kinds=["k1"], cycle_id=cycle)

    def test_a_RESOLVED_hold_leaves_BOTH_of_its_events_on_disk(self):
        """The reduced view says the hold is gone. The LOG must still say it happened."""
        first = self._open("h1", "c1", None)
        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="h1",
                        expected_head_event_id=first)
        self.assertEqual([h.hold_id for h in hl.active_holds(str(self.root)).holds], [],
                         "precondition: the reduced view should report nothing open")

        events = self._events()
        self.assertEqual([e["kind"] for e in events],
                         [hl.EVENT_HOLD_OPENED, hl.EVENT_HOLD_RESOLVED],
                         "the log no longer records that the hold was ever opened -- a "
                         "destructive rewrite to current state would pass every reduced-state "
                         "assertion in this file")
        self.assertEqual([e["hold_id"] for e in events], ["h1", "h1"])

    def test_a_MOVED_cause_leaves_ALL_THREE_events_on_disk(self):
        """open -> resolve -> open is three facts about the world, not one current state."""
        first = self._open("h1", "c1", None)
        head = hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="h1",
                               expected_head_event_id=first)
        self._open("h2", "c2", head)

        events = self._events()
        self.assertEqual(len(events), 3, "the log holds %d events, not 3" % len(events))
        self.assertEqual([(e["kind"], e["hold_id"]) for e in events],
                         [(hl.EVENT_HOLD_OPENED, "h1"),
                          (hl.EVENT_HOLD_RESOLVED, "h1"),
                          (hl.EVENT_HOLD_OPENED, "h2")])
        self.assertEqual([h.hold_id for h in hl.active_holds(str(self.root)).holds], ["h2"],
                         "CONTROL: the reduced view must still report only what is open")

    def test_every_earlier_event_is_BYTE_IDENTICAL_after_a_later_append(self):
        """Append-only means the past is not merely present but UNTOUCHED."""
        first = self._open("h1", "c1", None)
        before = json.dumps(self._events(), sort_keys=True)

        hl.append_event(str(self.root), kind=hl.EVENT_HOLD_RESOLVED, hold_id="h1",
                        expected_head_event_id=first)
        after = self._events()
        self.assertEqual(json.dumps(after[:1], sort_keys=True), before,
                         "an earlier event was rewritten by a later append")

    def test_the_chain_is_a_TOTAL_order_over_the_whole_log(self):
        head = None
        for i in range(5):
            head = self._open("h%d" % i, "c%d" % i, head)
        events = self._events()
        self.assertEqual(len(events), 5)
        prev = None
        for event in events:
            self.assertEqual(event["prev_event_id"], prev)
            prev = event["event_id"]
        self.assertIsNotNone(prev)



class TheHelpersRefuseAnUNTRUSTWORTHYViewRatherThanReturningEmpty(unittest.TestCase):
    """`union_op_kinds` and `contributing_holds` read `view.holds` directly, and an untrustworthy
    view carries `holds=()`. So a caller who forgot to check `status` first got an EMPTY union
    from an UNREADABLE ledger and read it as "nothing is holding anything" — the exact inversion
    this module's own docstring says the type exists to make impossible to write by accident.

    INSERTED BEFORE THE `__main__` BLOCK ON PURPOSE. Appending after it leaves the class
    undiscovered when the file is run as a script, which happened once in this cut already.

    NO LIVE CALLER WAS AFFECTED — all three were measured guarded before this was written. This
    closes the SHAPE, and the last test here is what keeps it from closing anything else: the
    one route that must NOT become a refusal is a project that predates the ledger module, and
    that route never reaches these helpers at all.
    """

    def _view(self, status):
        return hl.HoldLedgerView(status=status, holds=(), head_event_id=None,
                                 reason="fixture")

    def test_union_refuses_an_unreadable_view(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.union_op_kinds(self._view(hl.STATUS_UNREADABLE))

    def test_union_refuses_a_malformed_view(self):
        with self.assertRaises(hl.HoldLedgerError):
            hl.union_op_kinds(self._view(hl.STATUS_MALFORMED))

    def test_union_refuses_an_ABSENT_view_too_and_that_is_deliberate(self):
        # ABSENT is not "no holds" — it means this authority has not been established yet, which
        # the view's own `trustworthy` property already encodes. A caller that wants the legacy
        # projection must choose it, not receive it by accident from an empty frozenset.
        with self.assertRaises(hl.HoldLedgerError):
            hl.union_op_kinds(self._view(hl.STATUS_ABSENT))

    def test_contributing_holds_refuses_the_same_three(self):
        for status in (hl.STATUS_UNREADABLE, hl.STATUS_MALFORMED, hl.STATUS_ABSENT):
            with self.subTest(status=status):
                with self.assertRaises(hl.HoldLedgerError):
                    hl.contributing_holds(self._view(status), "some.op_kind")

    def test_a_TRUSTWORTHY_view_still_answers(self):
        # POSITIVE CONTROL. Without it the four refusals above are satisfied by a function that
        # raises unconditionally, which would brick every reader of a healthy ledger.
        hold = hl.ActiveHold(hold_id="h1", cycle_id="c1", capability_id="cap",
                             hold_class=hl.HOLD_CONSENT,
                             op_kinds=frozenset({"a.b", "c.d"}), cause_evidence=())
        ok = hl.HoldLedgerView(status=hl.STATUS_OK, holds=(hold,),
                               head_event_id="e1", reason="")
        self.assertEqual(hl.union_op_kinds(ok), frozenset({"a.b", "c.d"}))
        self.assertEqual(hl.contributing_holds(ok, "a.b"), (hold,))
        self.assertEqual(hl.contributing_holds(ok, "nope"), ())

    def test_the_GATE_is_unaffected_because_it_short_circuits_before_asking(self):
        # The one live caller on the authorization path checks `trustworthy` and returns an empty
        # frozenset itself, so it never reaches the raise — and its own `except Exception` arm
        # would absorb one anyway. This asserts the composed behaviour rather than trusting that
        # reading, because "no live caller is affected" is the claim this change rests on.
        import tempfile as _tf
        with _tf.TemporaryDirectory() as root:
            sec = Path(root) / "security"
            sec.mkdir(parents=True, exist_ok=True)
            (sec / "capability_hold_ledger.json").write_text("{ not json", encoding="utf-8")
            self.assertEqual(write_gate._ledger_held_op_kinds(root), frozenset())


if __name__ == "__main__":
    unittest.main()
