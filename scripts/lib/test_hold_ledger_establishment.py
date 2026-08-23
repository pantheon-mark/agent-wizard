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


class OwnerIsNotCauseIsAPINNEDGAPNotAFix(unittest.TestCase):
    """A migrated marker takes its class from a QUEUE LOOKUP ON ITS OWNER. PINNED, NOT FIXED.

    ★ READ THIS BEFORE CHANGING WHAT `bootstrap_hold_ledger` RECORDS AS A HOLD CLASS. The first
    test below asserts behaviour that is WRONG on purpose, so that correcting it is a deliberate
    act with a design behind it rather than a tidy-up. If you are here because it went red, that
    is the mechanism working: read the rest of this docstring before keeping your change.

    ★★ AND THE REASON IT IS PINNED RATHER THAN FIXED IS MEASURED, NOT ASSUMED. The obvious repair
    -- have the migration record `unknown` -- was WRITTEN, APPLIED, AND FOUND INERT. Both writers
    run in the SAME reconcile pass: the migration at one statement, the per-capability recorder at
    the next. `derive_hold_id` includes the hold CLASS, so changing the class changes the id, and
    a changed id reads to the recorder as "the cause MOVED" -- which resolves the migrated hold
    and opens a `consent` one in its place. Observed directly:

        after BOOTSTRAP: [('unknown', 'hold-c0c8f16ca')]
        after RECORDER : [('consent', 'hold-7ec672799')]

    A test that drove only the migration would have gone green while end-to-end behaviour was
    unchanged. The repair was reverted rather than shipped.
    """

    ORIGINAL_INTENT = """A migrated marker becomes `unknown`, never `consent` from a queue lookup.

    THE DEFECT. `bootstrap_hold_ledger` took each marker's declared OWNER, looked that
    capability up in the pending-migration queue, and used the resulting class as THE MARKER'S
    class. A queue entry for capability A proves that A has a queued cause. It does not prove
    that A's MARKER was written by that cause -- and the two genuinely diverge: an upgrade-time
    writer creates a marker carrying its own diagnostic fields, the marker merge deliberately
    PRESERVES those foreign fields, and a resolved entry is ignored by the classifier. So the
    live queue can reduce to consent-only while the marker still carries integrity provenance.

    WHY IT MATTERS EXACTLY WHERE IT DOES. `consent` is the ONE class a supervised trial may be
    admitted through. `unknown` refuses and no trial can release it. So a marker migrated as
    `consent` on owner-level coincidence is DISCHARGEABLE when the truth may be that the
    capability's code is measurably broken.

    AND THE MODULE SAID SO ITSELF. `hold_ledger`'s opening rationale: "a marker's
    ``canonical_id`` says WHOSE file it is, never WHICH cause it represents. Owner is not cause.
    Two designs died on that seam." Its own migration was the third.

    WHY `unknown` RATHER THAN A BETTER JOIN. The bootstrap deliberately reuses the gate's marker
    loader rather than parsing markers itself -- one answer to what a marker directory says --
    and that loader surfaces only each marker's declared id and operation kinds. No per-marker
    cause evidence reaches this code at all. So the honest class is the one that means "the pause
    is real and its cause cannot be established", which is what `unknown` already means here.
    """

    def _project(self, root: Path, capability="alpha", op_kinds=("k1",)):
        import json
        paused = root / ".wizard" / "paused-mechanisms"
        paused.mkdir(parents=True, exist_ok=True)
        (paused / f"{capability}.pause").write_text("", encoding="utf-8")
        (paused / f"{capability}.json").write_text(json.dumps({
            "canonical_id": capability, "mechanism_id": capability,
            "state": "paused_live_write", "paused_op_kinds": list(op_kinds),
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def test_a_marker_whose_OWNER_has_a_consent_queue_entry_becomes_CONSENT__WRONG_ON_PURPOSE(self):
        from external_write import lifecycle_state as ls
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._project(root)
            # A CONSENT entry for the marker's owner. Under the defect this made the marker's
            # hold `consent`, and therefore dischargeable by a supervised trial.
            queue = [{"mechanism_id": "alpha", "kind": ls.RETRIAL_KIND_REPUDIATED,
                      "status": "pending", "requested_at": "2026-08-23T00:00:00Z",
                      "reason": "approval withdrawn"}]

            report = ls.bootstrap_hold_ledger(root, queue)
            self.assertTrue(report["created"], f"the bootstrap did not run: {report['reason']}")

            view = hl.active_holds(str(root))
            self.assertEqual(view.status, hl.STATUS_OK)
            self.assertEqual(len(view.holds), 1)
            hold = view.holds[0]
            # THE GAP, PINNED. `consent` is what ships today and it is not defensible: the queue
            # entry proves the OWNER has a queued cause, never that the MARKER was written by it.
            # `consent` is also the one class a supervised trial may be admitted through, so this
            # hold is DISCHARGEABLE when the truth may be that the code is measurably broken.
            #
            # WHAT A REAL FIX NEEDS, so the next attempt does not repeat the inert one: BOTH
            # writers must stop deriving a dischargeable class from an owner-level lookup, or the
            # recorder must not supersede a cause-unestablished hold with one. And the honest
            # class for a marker whose cause cannot be established is `unknown` -- which means the
            # ledger cannot classify at all until markers carry their own cause evidence. That is
            # the typed per-marker projection work, not a one-line change here.
            self.assertEqual(
                hold.hold_class, hl.HOLD_CONSENT,
                "the migration stopped taking its class from a queue lookup on the marker's "
                "owner -- see this class's docstring; that is a REVIEWED change, not a cleanup")

    def test_the_migration_still_records_the_hold_ITSELF(self):
        """POSITIVE CONTROL. If the bootstrap simply stopped recording, the assertion above would
        pass by vacuity -- which is the failure mode that reads as 'safely fixed'."""
        from external_write import lifecycle_state as ls
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._project(root, op_kinds=("k1", "k2"))
            ls.bootstrap_hold_ledger(root, [])
            view = hl.active_holds(str(root))
            self.assertEqual(len(view.holds), 1, "nothing was migrated at all")
            self.assertEqual(view.holds[0].capability_id, "alpha")
            self.assertEqual(set(view.holds[0].op_kinds), {"k1", "k2"},
                             "the migrated hold lost the operation kinds it must refuse")
            self.assertEqual(hl.union_op_kinds(view), frozenset({"k1", "k2"}))

    def test_the_recorder_uses_the_same_owner_level_lookup__ALSO_PINNED(self):
        """The recorder makes the SAME join, and an earlier version of this file claimed it was
        defensible because the recorder is contemporaneous. That claim is at best arguable and is
        recorded as such rather than asserted.

        The argument FOR it: the recorder writes a hold for the pass that is ensuring the marker
        right now, so the queue state it reads is genuinely why the capability is held now.

        The argument AGAINST it, and it is why this is not settled: `_ensure_paused_marker`
        MERGES onto an existing marker precisely because upgrade-time markers pre-exist, and a
        RESOLVED integrity entry is invisible to the classifier. So a contemporaneous pass can be
        ensuring a marker that embodies an unresolved integrity cause while the live queue reduces
        to consent-only -- and the recorder will call that hold `consent`.
        """
        from external_write import lifecycle_state as ls
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hl.establish_ledger(str(root), initial_holds=[])
            queue = [{"mechanism_id": "beta", "kind": ls.RETRIAL_KIND_REPUDIATED,
                      "status": "pending", "requested_at": "2026-08-23T00:00:00Z",
                      "reason": "approval withdrawn"}]
            ls._record_hold_in_ledger(root, "beta", queue, ["k9"])
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(holds[0].hold_class, hl.HOLD_CONSENT,
                             "the contemporaneous recorder changed; this test pins that it did "
                             "NOT, so a later change is a deliberate act with a review behind it")


if __name__ == "__main__":
    unittest.main()
