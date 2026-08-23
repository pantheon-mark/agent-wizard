"""CREATING a hold ledger and APPENDING to one are different operations, and conflating them
manufactured a trustworthy-looking ledger that understated what was held.

THE PATH, reproduced before this file existed
----------------------------------------------
`bootstrap_hold_ledger` derives a ledger from a project's pause markers in ONE transaction and
ABORTS rather than understating -- an existing ledger, any malformed marker, any unattributed
marker. Its own docstring gives the safety argument: because it never merges into a log whose
head it did not read, "this bootstrap can simply be run again", and "this function can never
afterwards complete a log it partly wrote".

True of that function. FALSE OF THE SYSTEM. Its caller ignores the result and, on the very next
statement, calls the per-capability recorder -- whose early return covers UNREADABLE and MALFORMED
but NOT ABSENT -- which appends. And the append accepted an absent ledger and created one, because
reducing an empty event list yields OK with a `None` head, which matches the `None` head the caller
expected.

So a project whose bootstrap aborted TO AVOID UNDERSTATING ended up with a ledger that existed,
reduced OK, reported trustworthy, and held ONE capability while its markers held several.

WHY IT WAS NOT A LIVE FAIL-OPEN, and why it still had to be fixed
------------------------------------------------------------------
The gate unions the ledger WITH the markers, so an understating ledger contributed nothing the
markers did not already refuse. It becomes a fail-open at the moment the ledger becomes the
authority -- which is the whole subject of the cutover this repair unblocks.

THE SHAPE OF THE FIX
--------------------
Creation is its own operation. `establish_ledger` is the ONLY thing permitted against an ABSENT
ledger and refuses once one exists; `append_events` requires an established one. A caller can no
longer create a log as a side effect of recording one hold.
"""
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import hold_ledger as hl  # noqa: E402


def _opened(capability_id="alpha", op_kinds=("k1",), hold_class=None):
    hold_class = hold_class or hl.HOLD_CONSENT
    evidence = [{"derived_from": "pause_marker", "capability_id": capability_id}]
    cycle_id = hl.derive_cycle_id(evidence)
    return {
        "kind": hl.EVENT_HOLD_OPENED,
        "hold_id": hl.derive_hold_id(capability_id, cycle_id, hold_class, list(op_kinds)),
        "capability_id": capability_id, "hold_class": hold_class,
        "op_kinds": list(op_kinds), "cycle_id": cycle_id, "cause_evidence": evidence,
    }


class AppendingIsNotCreating(unittest.TestCase):

    def test_append_REFUSES_against_a_ledger_that_was_never_established(self):
        # THE DEFECT, at its narrowest. An absent ledger reduces to OK with a `None` head, which
        # matches the `None` head a first-time caller supplies -- so nothing in the append path
        # noticed that there was no log to append to.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(hl.active_holds(tmp).status, hl.STATUS_ABSENT)
            with self.assertRaises(hl.HoldLedgerError) as caught:
                hl.append_events(tmp, transitions=[_opened()], expected_head_event_id=None)
            self.assertIn("establish", str(caught.exception).lower())
            self.assertEqual(hl.active_holds(tmp).status, hl.STATUS_ABSENT,
                             "the refused append still created a ledger")

    def test_establish_creates_against_an_absent_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            hl.establish_ledger(tmp, initial_holds=[_opened()])
            view = hl.active_holds(tmp)
            self.assertEqual(view.status, hl.STATUS_OK)
            self.assertTrue(view.trustworthy)
            self.assertEqual(len(view.holds), 1)

    def test_establish_can_create_an_EMPTY_ledger_as_an_explicit_result(self):
        # "Authority established, nothing held" is a different fact from "no authority here",
        # and a project with no markers deserves to be able to state the first.
        with tempfile.TemporaryDirectory() as tmp:
            hl.establish_ledger(tmp, initial_holds=[])
            view = hl.active_holds(tmp)
            self.assertEqual(view.status, hl.STATUS_OK)
            self.assertEqual(view.holds, ())
            self.assertEqual(hl.union_op_kinds(view), frozenset())

    def test_establish_REFUSES_once_a_ledger_exists(self):
        # It creates; it never merges. Merging into a log whose head it did not read is the
        # lost-update this is locked against.
        with tempfile.TemporaryDirectory() as tmp:
            hl.establish_ledger(tmp, initial_holds=[_opened()])
            with self.assertRaises(hl.HoldLedgerError):
                hl.establish_ledger(tmp, initial_holds=[_opened("beta", ("k2",))])
            self.assertEqual(len(hl.active_holds(tmp).holds), 1)

    def test_append_still_works_once_established(self):
        # The repair must not close the ordinary path: recording a second hold after
        # establishment is exactly what reconciliation does on every later pass.
        with tempfile.TemporaryDirectory() as tmp:
            hl.establish_ledger(tmp, initial_holds=[_opened()])
            head = hl.active_holds(tmp).head_event_id
            hl.append_events(tmp, transitions=[_opened("beta", ("k2",))],
                             expected_head_event_id=head)
            self.assertEqual(len(hl.active_holds(tmp).holds), 2)
            self.assertEqual(hl.union_op_kinds(hl.active_holds(tmp)), frozenset({"k1", "k2"}))


class AnAbortedBootstrapLeavesNoLedgerAtAll(unittest.TestCase):
    """THE END-TO-END CASE, and the one the narrow test above cannot make.

    The defect was never a single function misbehaving -- both functions did what their own
    docstrings said. It was the SEQUENCE: abort, then record, then create-as-a-side-effect. So the
    guard that matters drives the real reconcile ordering rather than the append in isolation.
    """

    def _project_with_an_unattributable_marker(self, root: Path):
        """A marker naming NO capability. The bootstrap refuses such a project outright: such a
        marker holds every capability, and a hold record has to name one."""
        import json
        paused = root / ".wizard" / "paused-mechanisms"
        paused.mkdir(parents=True, exist_ok=True)
        (paused / "alpha.pause").write_text("", encoding="utf-8")
        (paused / "alpha.json").write_text(json.dumps({
            # no `canonical_id` and no `mechanism_id` -- unattributable by construction
            "state": "paused_live_write", "paused_op_kinds": ["k1"],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def test_the_bootstrap_aborts_and_nothing_else_creates_a_partial_ledger(self):
        from external_write import lifecycle_state as ls
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._project_with_an_unattributable_marker(root)

            # ★ THE QUEUE IS NOT EMPTY, AND THAT IS THE WHOLE FIXTURE. A first version of this
            # test passed an empty queue and went GREEN before the fix -- because the recorder
            # returns early when the queue classifies no hold for the capability, so it never
            # reached the append at all. A green for a reason unrelated to the defect. The entry
            # below is what makes the recorder actually proceed.
            queue = [{"mechanism_id": "alpha", "kind": ls.RETRIAL_KIND_REPUDIATED,
                      "status": "pending", "requested_at": "2026-08-23T00:00:00Z",
                      "reason": "approval withdrawn"}]

            report = ls.bootstrap_hold_ledger(root, queue)
            self.assertFalse(report["created"], "the bootstrap did not abort")
            self.assertIn("no capability", report["reason"].lower())

            # The very next thing reconciliation does. It is best-effort and must stay so -- what
            # must NOT happen is that it leaves a ledger behind.
            ls._record_hold_in_ledger(root, "alpha", queue, ["k1"])

            view = hl.active_holds(str(root))
            self.assertEqual(
                view.status, hl.STATUS_ABSENT,
                "a ledger was created after the bootstrap deliberately declined to create one; "
                f"status={view.status!r}, holds={len(view.holds)}")


if __name__ == "__main__":
    unittest.main()
