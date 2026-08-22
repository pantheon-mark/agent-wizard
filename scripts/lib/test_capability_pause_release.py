"""The pause a repaired capability can actually LEAVE.

The state this file is about
-----------------------------
An upgrade finds a capability's own module scanner-red, and three things happen together:
its ``accepted`` flag is forced back off, a runtime pause marker
(``.wizard/paused-mechanisms/<canonical_id>.{pause,json}``) is written recording the
violations that caused it and the file's pause-time content hash, and a repair ticket is
queued on ``agents/handoffs/pending_migrations.json``.

The operator then repairs the file. The stateless self-heal that already runs at the top of
``reconcile_state`` settles the repair ticket -- it is gone from the queue. But nothing removed
the MARKER, and the marker is what the write gate reads: every write path for that op_kind
stays refused. The refusal names re-approval as the way out, re-approval needs a trial, and the
trial is a write path -- so it is refused too. The capability is off, permanently, with the
repair already done.

What this file pins
-------------------
``reconcile_state``'s third branch (not accepted, nothing queued) releases that marker -- and
ONLY on positive proof, re-derived from the marker's own recorded causes, that every one of
them is repaired. It grants nothing: the descriptor stays ``accepted: false``, so ordinary live
authorization is still exactly where it was.

The line this file exists to hold
----------------------------------
A marker held open because the operator WITHDREW their approval -- or because their approved
code moved underneath them -- records no build-time cause at all, because no build-time repair
can discharge one. Those markers must never be released here, and the queue entries that carry
them must never be settled here: a machine settling an operator's consent is forging it. Two
independent things stop it, and both are asserted below rather than assumed: such an entry is
still OPEN, so the release branch is never reached; and the marker it produces carries no
recorded cause, which refuses on its own.

Every fixture is written at the real emitted relative paths inside a fresh
``tempfile.TemporaryDirectory()``, and the scanner verdicts below come from the real scanner.
"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import lifecycle_state  # noqa: E402
from external_write import _ext_write_state  # noqa: E402
from external_write import scan as _scan  # noqa: E402
from external_write import write_gate  # noqa: E402

CAP_ID = "demo"
CAP_RELPATH = f"agents/capabilities/{CAP_ID}_capability.py"
OP_KIND = "demo.write"
PAUSED_DIR_REL = ".wizard/paused-mechanisms"
QUEUE_REL = "agents/handoffs/pending_migrations.json"

# A second capability, present in every fixture, whose own state must never move.
OTHER_CAP_ID = "other"
OTHER_CAP_RELPATH = f"agents/capabilities/{OTHER_CAP_ID}_capability.py"

# A hand-rolled per-chunk mint loop: imports a sealed-kernel submodule directly from a
# capability-zone file. Scanner-RED, verified by the real scanner in setUp.
RED_SRC = '''"""Demo capability -- hand-rolled bulk mint."""
from external_write.run_envelope import mint_run_envelope

OP_KIND = "demo.write"


def describe():
    return "demo"


def propose_operations(facade, batch_id):
    return [mint_run_envelope(batch_id)]
'''

# The migrated shape: routes through the sanctioned bulk path. Scanner-CLEAN.
CLEAN_SRC = '''"""Demo capability -- routes through the sanctioned bulk path."""
from external_write.capability_api import run_sanctioned_bulk

OP_KIND = "demo.write"


def describe():
    return "demo"


def propose_operations(facade, batch_id):
    return []
'''

OTHER_SRC = '''"""A second capability, untouched by every test here."""

OP_KIND = "other.write"


def describe():
    return "other"
'''

# A non-capability file used as a SECOND recorded cause path. Scanner-clean, so the only thing
# that can be said about it is that the marker records no pause-time hash for it.
SECOND_CAUSE_RELPATH = "agents/inbox/runner.py"
SECOND_CAUSE_SRC = '''"""A second flagged file, since migrated."""
from external_write.capability_api import run_sanctioned_bulk


def run_all(facade, batch_id, operations):
    return run_sanctioned_bulk(facade, batch_id, operations)
'''


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _violation(relpath, line=2, kind="sealed_kernel_import"):
    return {"path": relpath, "line": line, "kind": kind}


def _gate_violation_marker(**overrides):
    """The marker shape the upgrade's runtime-block writer produces for a scanner-red
    capability module: recorded causes plus the pause-time content hash they were recorded
    against."""
    state = {
        "mechanism_id": CAP_ID,
        "canonical_id": CAP_ID,
        "writer_relpath": CAP_RELPATH,
        "entrypoint_relpath": None,
        "state": "paused_live_write",
        "paused_op_kinds": [OP_KIND],
        "paused_at": "2026-07-01T00:00:00Z",
        "from_version": "v0.23.0",
        "to_version": "v0.24.0",
        "reason": "external-write gate violation detected on upgrade",
        "violations": [_violation(CAP_RELPATH)],
        "credentials_preserved": True,
        "migration_status": "pending",
        "paused_content_sha256": _sha256(RED_SRC),
    }
    state.update(overrides)
    return state


def _fresh_shape_marker(**overrides):
    """The marker shape the reconcile-time writer produces when it has to create one from
    nothing: no recorded violations, no pause-time hash. This is what a consent-class pause
    materialises as."""
    state = {
        "mechanism_id": CAP_ID,
        "canonical_id": CAP_ID,
        "writer_relpath": CAP_RELPATH,
        "entrypoint_relpath": None,
        "state": "paused_live_write",
        "paused_op_kinds": [OP_KIND],
        "paused_at": "2026-07-01T00:00:00Z",
        "reason": "capability descriptor not accepted; migration pending (reconcile_state)",
        "credentials_preserved": True,
        "migration_status": "pending",
    }
    state.update(overrides)
    return state


def _gate_violation_entry(**overrides):
    """The repair-ticket shape the upgrade queues for a scanner-red file."""
    entry = {
        "mechanism_id": CAP_ID,
        "writer_relpath": CAP_RELPATH,
        "entrypoint_relpath": None,
        "requested_at": "2026-07-01T00:00:00Z",
        "from_version": "v0.23.0",
        "to_version": "v0.24.0",
        "kind": "external_write_gate_violation",
        "reason": "flagged non-conformant with the external-write gate on upgrade",
        "violations": [_violation(CAP_RELPATH)],
        "paused_content_sha256": _sha256(RED_SRC),
        "suggested_next_step": "rebuild it so it routes through the sanctioned bulk path",
        "owning_capability_id": None,
        "ownership_status": "unresolved",
        "status": "pending",
    }
    entry.update(overrides)
    return entry


def _repudiation_entry():
    """The entry a WITHDRAWN approval leaves behind. It records an operator decision, not a
    build-time fact -- nothing a machine verifies can discharge it."""
    return {
        "mechanism_id": CAP_ID,
        "requested_at": "2026-07-01T00:00:00Z",
        "kind": "acceptance_repudiated",
        "reason": lifecycle_state.REPUDIATION_RETRIAL_REASON,
        "suggested_next_step": lifecycle_state.REPUDIATION_RETRIAL_NEXT_STEP,
        "status": "pending",
    }


def _pre_kind_staleness_entry():
    """The same family, in the shape released bundles wrote before the ``kind`` field existed:
    no kind, and no ``writer_relpath``."""
    return {
        "mechanism_id": CAP_ID,
        "requested_at": "2026-07-01T00:00:00Z",
        "reason": lifecycle_state.STALENESS_RETRIAL_REASON,
        "suggested_next_step": lifecycle_state.STALENESS_RETRIAL_NEXT_STEP,
        "status": "pending",
    }


class _Project:
    """One throwaway operator project, built at the real emitted relative paths."""

    def __init__(self, root):
        self.root = Path(root)

    def seed(self, capability_src=RED_SRC, marker=None, queue=(), accepted=False):
        """``queue=None`` means the queue FILE is not created at all -- which is a different
        input from an empty queue, and the difference is the whole of one test class below."""
        _write(self.root / CAP_RELPATH, capability_src)
        _write(self.root / OTHER_CAP_RELPATH, OTHER_SRC)
        _write(self.root / "security" / "capability_descriptors.json",
               json.dumps([{"id": CAP_ID, "accepted": accepted},
                           {"id": OTHER_CAP_ID, "accepted": False}], indent=2))
        if queue is not None:
            _write(self.root / QUEUE_REL, json.dumps(list(queue), indent=2))
        if marker is not None:
            _write(self.root / PAUSED_DIR_REL / f"{CAP_ID}.json",
                   json.dumps(marker, indent=2))
            _write(self.root / PAUSED_DIR_REL / f"{CAP_ID}.pause", "")
        return self

    def write_marker_text(self, text):
        _write(self.root / PAUSED_DIR_REL / f"{CAP_ID}.json", text)
        _write(self.root / PAUSED_DIR_REL / f"{CAP_ID}.pause", "")

    def reconcile(self, cap_id=CAP_ID):
        return lifecycle_state.reconcile_state(str(self.root), cap_id)

    @property
    def marker_json(self):
        return self.root / PAUSED_DIR_REL / f"{CAP_ID}.json"

    @property
    def marker_touch(self):
        return self.root / PAUSED_DIR_REL / f"{CAP_ID}.pause"

    @property
    def queue(self):
        return json.loads((self.root / QUEUE_REL).read_text(encoding="utf-8"))

    @property
    def descriptors(self):
        return json.loads(
            (self.root / "security" / "capability_descriptors.json").read_text(encoding="utf-8"))

    def paused_op_kinds(self):
        return write_gate._load_capability_holds(str(self.root / PAUSED_DIR_REL)).all_op_kinds


class ScannerPremiseTests(unittest.TestCase):
    """Positive control for every fixture below: the two capability sources really are what
    this file calls them. A fixture whose 'red' source is silently clean would make the release
    tests pass for a reason that has nothing to do with the release."""

    def test_the_red_source_is_scanner_red_and_the_clean_source_is_scanner_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / CAP_RELPATH, RED_SRC)
            self.assertTrue(_scan.scan_paths([str(root / CAP_RELPATH)]),
                            "the fixture's pre-repair source must be scanner-RED")
            _write(root / CAP_RELPATH, CLEAN_SRC)
            self.assertEqual(_scan.scan_paths([str(root / CAP_RELPATH)]), [],
                             "the fixture's repaired source must be scanner-CLEAN")
            _write(root / SECOND_CAUSE_RELPATH, SECOND_CAUSE_SRC)
            self.assertEqual(_scan.scan_paths([str(root / SECOND_CAUSE_RELPATH)]), [],
                             "the second-cause fixture file must be scanner-CLEAN, so the only "
                             "thing that can refuse it is the absent pause-time baseline")


class RepairedCapabilityLeavesThePauseTests(unittest.TestCase):

    def test_a_repaired_capability_is_released_and_the_state_converges(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(),
                                   queue=[_gate_violation_entry()])
            self.assertTrue(p.marker_json.exists())
            self.assertIn(OP_KIND, p.paused_op_kinds())

            result = p.reconcile()

            self.assertEqual(p.queue, [], "the repair ticket must be settled")
            self.assertFalse(p.marker_json.exists(), "the marker's state file must be gone")
            self.assertFalse(p.marker_touch.exists(), "the marker's sentinel must be gone")
            self.assertFalse(result.marker_present)
            self.assertTrue(result.changed)
            self.assertEqual(p.paused_op_kinds(), frozenset(),
                             "the write gate must no longer see this op_kind as paused")

            second = p.reconcile()
            self.assertFalse(second.changed, "a second call must touch nothing")
            self.assertFalse(p.marker_json.exists(),
                             "nothing may re-create the marker once the ticket is settled")
            self.assertFalse(p.marker_touch.exists())

    def test_the_release_does_not_grant_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(),
                                   queue=[_gate_violation_entry()])
            p.reconcile()
            self.assertFalse(p.marker_json.exists())
            self.assertEqual(
                [e for e in p.descriptors if e["id"] == CAP_ID][0]["accepted"], False,
                "clearing a pause must leave the capability unaccepted -- approval is still the "
                "only thing that authorizes an ordinary live write")

    def test_the_release_writes_nothing_to_the_queue(self):
        """The release reads the queue; it never settles anything there. An unrelated open
        ticket must come back byte-identical."""
        unrelated = {
            "mechanism_id": "runner",
            "writer_relpath": SECOND_CAUSE_RELPATH,
            "kind": "external_write_gate_violation",
            "status": "pending",
            "paused_content_sha256": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(),
                                   queue=[unrelated])
            _write(p.root / SECOND_CAUSE_RELPATH, SECOND_CAUSE_SRC)
            before = (p.root / QUEUE_REL).read_bytes()

            p.reconcile()

            self.assertFalse(p.marker_json.exists(), "the marker must still have been released")
            self.assertEqual((p.root / QUEUE_REL).read_bytes(), before,
                             "an open ticket that is not this capability's must be untouched")

    def test_a_second_recorded_cause_whose_file_is_gone_is_still_evaluated_and_passes(self):
        """The positive control for the exhaustive loop: a marker carrying TWO cause paths is
        not refused for being multi-cause. The second cause's file no longer exists, which is
        proof enough on its own, so the release proceeds."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = _gate_violation_marker(
                violations=[_violation(CAP_RELPATH), _violation(SECOND_CAUSE_RELPATH, line=4)])
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            self.assertFalse((p.root / SECOND_CAUSE_RELPATH).exists())

            p.reconcile()

            self.assertFalse(p.marker_json.exists(),
                             "every recorded cause is proven, so the pause must be released")


class ThePauseIsPreservedTests(unittest.TestCase):

    def test_a_marker_with_no_recorded_cause_is_never_released(self):
        """An empty authoritative cause set is a REFUSAL, not a release. This is the shape a
        consent-class pause materialises as, and it is also what a delete-then-rebuild of any
        marker produces -- so reading 'no cause recorded' as 'no cause exists' would release
        both."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_fresh_shape_marker(), queue=[])
            result = p.reconcile()
            self.assertTrue(p.marker_json.exists(),
                            "a marker recording no cause must stay exactly where it is")
            self.assertTrue(result.marker_present)
            self.assertFalse(result.changed)
            self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_a_marker_recording_an_empty_cause_set_is_not_released(self):
        """The same refusal as the one above, reached the other way: the key is PRESENT and the
        list is empty. 'Nothing to check' and 'everything checked out' are not the same
        answer, and only one of them may release."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(violations=[]), queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())
            self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_an_unrepaired_capability_is_not_released(self):
        """The file on disk still hashes to the pause-time value: nothing changed, so nothing
        is proven, whatever any scan says."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=RED_SRC,
                                   marker=_gate_violation_marker(), queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())
            self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_a_file_that_changed_but_is_still_red_is_not_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            edited = RED_SRC.replace("return [mint_run_envelope(batch_id)]",
                                     "return [mint_run_envelope(batch_id)]  # tweaked")
            self.assertNotEqual(_sha256(edited), _sha256(RED_SRC))
            p = _Project(tmp).seed(capability_src=edited,
                                   marker=_gate_violation_marker(), queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists(),
                            "a changed-but-still-red file must not release the pause")

    def test_a_recorded_cause_with_no_pause_time_baseline_of_its_own_is_not_released(self):
        """TWO recorded cause paths; the marker records a pause-time hash for exactly one of
        them. The second cause's file exists and is scanner-clean -- and that is not enough:
        with no baseline there is nothing to prove it CHANGED, and 'it scans clean now' alone
        is the generic check this predicate must never degenerate into."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = _gate_violation_marker(
                violations=[_violation(CAP_RELPATH), _violation(SECOND_CAUSE_RELPATH, line=4)])
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            _write(p.root / SECOND_CAUSE_RELPATH, SECOND_CAUSE_SRC)

            p.reconcile()

            self.assertTrue(p.marker_json.exists(),
                            "one unprovable recorded cause preserves the pause, even though "
                            "the other one is fully proven")

    def test_a_marker_recording_a_gated_entrypoint_is_not_released(self):
        """A marker naming an entrypoint wrapper belongs to the wrapper-gating pause, whose
        exit is not this one. Releasing it would un-gate a wrapper this release never
        examined."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = _gate_violation_marker(entrypoint_relpath="agents/scripts/run_demo.sh")
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())

    def test_a_marker_carrying_no_entrypoint_key_at_all_is_not_released(self):
        """Every other shape check here refuses on malformed input; this one used to be the
        exception, because an absent key and a recorded ``null`` both read as ``None`` through
        ``dict.get``. They are not the same claim: one is "there is no gated wrapper", the
        other is "nobody said". Silence refuses.

        No producer in this package writes such a marker -- all four write the key explicitly
        -- so this is about a hand-authored or foreign one. It matters anyway because the
        marker-ensuring path leaves an already-correct marker alone, so the shape persists once
        it exists."""
        marker = _gate_violation_marker()
        del marker["entrypoint_relpath"]
        self.assertNotIn("entrypoint_relpath", marker)
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())
            self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_an_unreadable_marker_is_not_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=None, queue=[])
            p.write_marker_text("{ not json at all")
            p.reconcile()
            self.assertTrue(p.marker_json.exists(),
                            "a marker that cannot be read could be hiding anything -- refuse")

    def test_a_marker_whose_recorded_cause_carries_no_path_is_not_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = _gate_violation_marker(violations=[{"line": 2, "kind": "x"}])
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())

    def test_a_marker_recording_a_cause_set_of_the_wrong_shape_is_not_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = _gate_violation_marker(violations="three of them")
            p = _Project(tmp).seed(capability_src=CLEAN_SRC, marker=marker, queue=[])
            p.reconcile()
            self.assertTrue(p.marker_json.exists())


class ConsentClassPausesAreNeverTouchedTests(unittest.TestCase):
    """The hard invariant. A withdrawn approval, and an approval whose code moved underneath
    it, are operator decisions. Nothing here may settle one or clear the marker it holds
    open -- not even when the capability's code is, by every build-time measure, perfect."""

    def _assert_untouched(self, p, entry_before):
        self.assertEqual(p.queue, [entry_before],
                         "a consent-class entry must still be on the queue")
        self.assertTrue(p.marker_json.exists(),
                        "a consent-class pause marker must still be on disk")
        self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_a_withdrawn_approval_is_never_settled_and_its_marker_never_cleared(self):
        entry = _repudiation_entry()
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_fresh_shape_marker(), queue=[entry])
            p.reconcile()
            self._assert_untouched(p, entry)

    def test_a_pre_kind_staleness_entry_is_never_settled_and_its_marker_never_cleared(self):
        entry = _pre_kind_staleness_entry()
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_fresh_shape_marker(), queue=[entry])
            p.reconcile()
            self._assert_untouched(p, entry)

    def test_a_withdrawn_approval_holds_a_cause_bearing_marker_shut_too(self):
        """The composed case, and the one that would be easiest to get wrong: the capability
        was paused for a gate violation, the violation was genuinely repaired -- and THEN the
        operator withdrew their approval. The recorded causes are all discharged; the consent
        is not. The pause stays."""
        entry = _repudiation_entry()
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(), queue=[entry])
            p.reconcile()
            self._assert_untouched(p, entry)
            self.assertEqual(
                json.loads(p.marker_json.read_text(encoding="utf-8"))["violations"],
                [_violation(CAP_RELPATH)],
                "and the marker's recorded causes must survive intact -- a marker rewritten "
                "cause-free is one no later repair can ever release")


class AnAbsentQueueIsNotAnEmptyQueueTests(unittest.TestCase):
    """The release asks "has this capability's repair ticket been settled?" and reads the queue
    for the answer. A MISSING queue file answers nothing -- it is an absence of evidence, and
    every other reader in this package quietly turns it into "nothing is queued".

    For a block-PRESERVING decision that is harmless. For this one -- the only block-REMOVING
    decision in the module -- it is the difference between "the operator's withdrawal is
    settled" and "the file recording the operator's withdrawal was deleted". So the release,
    and the release alone, requires a queue file it actually read.

    The pair of tests below pins BOTH directions, because a refusal that also fires on the
    ordinary settled state would strand every repaired capability instead of releasing it: an
    empty-but-PRESENT queue is the normal settled state and must still release."""

    def test_an_empty_but_present_queue_still_releases(self):
        """The anti-brick control, and it must be read first. Settling the last ticket leaves
        the file in place holding ``[]`` -- so the ordinary repaired capability comes through
        the check below untouched."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(), queue=[])
            self.assertTrue((p.root / QUEUE_REL).exists())
            p.reconcile()
            self.assertFalse(p.marker_json.exists(),
                             "an empty but PRESENT queue is the settled state -- release it")

    def test_an_absent_queue_file_is_not_evidence_that_nothing_is_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(), queue=None)
            self.assertFalse((p.root / QUEUE_REL).exists())

            result = p.reconcile()

            self.assertTrue(p.marker_json.exists(),
                            "with no queue to read, nothing establishes that this capability's "
                            "ticket was settled rather than deleted -- refuse")
            self.assertTrue(result.marker_present)
            self.assertFalse(result.changed)
            self.assertIn(OP_KIND, p.paused_op_kinds())

    def test_the_state_that_refusal_creates_is_one_the_operator_can_leave(self):
        """The refusal above is fail-closed, so it owes an exit. Putting the queue file back --
        by hand, or by any later upgrade or revocation, both of which write it if it is missing
        -- clears it on the very next call. Asserted by doing it, because "there is a way out"
        is the kind of claim that is cheap to write and expensive to be wrong about."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(), queue=None)
            p.reconcile()
            self.assertTrue(p.marker_json.exists(), "refused, as the test above pins")

            _write(p.root / QUEUE_REL, "[]")
            p.reconcile()

            self.assertFalse(p.marker_json.exists(),
                             "restoring the queue file must release it on the next call -- one "
                             "action, no re-approval, nothing else to undo")

    def test_a_withdrawn_approval_survives_the_deletion_of_the_queue_file(self):
        """The scenario in full, because it is the one that matters: the capability was paused
        for a gate violation, the violation was repaired, and the operator then withdrew their
        approval -- so the only durable record of that withdrawal is its queue entry. Delete
        the file (it sits in a directory that reads like a work queue) and the marker is all
        that is left. It must hold."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(),
                                   queue=[_repudiation_entry()])
            (p.root / QUEUE_REL).unlink()

            p.reconcile()

            self.assertTrue(p.marker_json.exists(),
                            "deleting the record of a withdrawal must not un-block what the "
                            "withdrawal was holding")
            self.assertIn(OP_KIND, p.paused_op_kinds())


class OneImplementationOfTheRepairRuleTests(unittest.TestCase):
    """The repair rule -- file gone, or content changed since pause-time AND now scanner-clean
    -- is decided in exactly one place. The self-heal that settles a repair ticket and the
    release that clears a marker are two callers of it, not two copies of it."""

    def test_the_release_routes_its_verdict_through_the_shared_repair_rule(self):
        """Asserted by patching the resolution point, not by reading the source: a copy of the
        rule inlined into the release would keep releasing while this stub says no."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(), queue=[])
            with mock.patch.object(_ext_write_state, "file_repair_is_proven",
                                   return_value=False) as stub:
                p.reconcile()
            self.assertTrue(stub.called, "the release must ask the shared rule")
            self.assertTrue(p.marker_json.exists(),
                            "and it must abide by the answer it gets")

    def test_the_self_heal_routes_its_verdict_through_the_same_shared_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _Project(tmp).seed(capability_src=CLEAN_SRC,
                                   marker=_gate_violation_marker(),
                                   queue=[_gate_violation_entry()])
            with mock.patch.object(_ext_write_state, "file_repair_is_proven",
                                   return_value=False):
                p.reconcile()
            self.assertEqual(len(p.queue), 1,
                             "the repair ticket must still be open when the shared rule says "
                             "the repair is not proven")

    def test_the_scanner_is_reached_from_exactly_one_module_in_this_decision(self):
        """A structural companion to the two patch tests: the module that owns the marker must
        not have grown its own call to the scanner. That is what a second copy would look
        like."""
        import ast
        source = (_AGENTS_LIB / "external_write" / "lifecycle_state.py").read_text(
            encoding="utf-8")
        called = [
            node.func.attr for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        ]
        self.assertNotIn("scan_paths", called)


if __name__ == "__main__":
    unittest.main()
