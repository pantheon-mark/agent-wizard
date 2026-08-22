"""The operator's explicit request to BEGIN EARNING a capability's approval back.

Why this module exists, in one paragraph
-----------------------------------------
A consent-class hold had exactly one exit: decide the capability stays off forever. The other
half -- decide to earn it back -- was recorded nowhere, so the pause marker stood, and the
supervised trial that re-approval requires was itself refused by that marker. Two independent
reviewers split the question the same way: the hold classifier establishes that an operator is
ENTITLED to ask; it never establishes that they HAVE asked. This records the asking.

The line this file holds
-------------------------
**Recording a request switches nothing on.** ``accepted`` is never written, no marker is
cleared here, no queue entry is settled, and no file is deleted. Those are asserted over this
module's own SOURCE below, not merely over its behaviour, because a behavioural test can only
show that today's inputs did not reach such a write.

The asymmetry that is the design
---------------------------------
The keep-disabled sibling binds to the re-trial EVENT alone, deliberately: a capability that
stays off cannot be made unsafe by a code change. A request to begin re-approval moves toward
ON, so it binds to the FULL authorization snapshot digest -- descriptor fields, module bytes,
acceptance reduction and event together. Both directions are asserted below.

Every fixture is written at the real emitted relative paths inside a fresh
``tempfile.TemporaryDirectory()``.
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
_SOURCE = _AGENTS_LIB / "external_write" / "capability_reapproval.py"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_keep_disabled as keep_disabled  # noqa: E402
from external_write import command_manifest  # noqa: E402
from external_write import contracts as contracts_mod  # noqa: E402
from external_write import lifecycle_state  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402
from external_write import capability_reapproval as reapproval  # noqa: E402

# ONE fixture definition, imported rather than copied: it encodes what a consent-paused
# project looks like, and two copies of that would drift apart exactly where it matters.
from test_capability_keep_disabled import (  # noqa: E402
    CAP_ID, CAP_RELPATH, DESCRIPTOR_REL, OP_KIND, PAUSED_DIR_REL, QUEUE_REL,
    _project, _queue, _write,
)

WORDS = "Yes, I want this back on. Start the test run."


def _offer_ref(root: Path) -> str:
    """The compare-and-swap token exactly as a surface would render it to the operator."""
    return keep_disabled.snapshot_digest(
        keep_disabled.authorization_snapshot(str(root), CAP_ID))


def _request(root: Path, words: str = WORDS):
    return reapproval.begin_reapproval(
        str(root), CAP_ID, decision_ref=_offer_ref(root), operator_confirmation=words)


def _store(root: Path):
    path = root / reapproval.REQUESTS_REL
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# ---------------------------------------------------------------------------
# 1. THE HAPPY PATH, AND WHAT IT DELIBERATELY LEAVES ALONE
# ---------------------------------------------------------------------------

class RecordingARequest(unittest.TestCase):

    def test_it_writes_one_record_bound_to_the_snapshot_it_was_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            ref = _offer_ref(root)
            record = _request(root)
            self.assertEqual(record["schema"], reapproval.REQUEST_SCHEMA)
            self.assertEqual(record["capability_id"], CAP_ID)
            self.assertEqual(record["authorization_snapshot_sha256"], ref)
            self.assertEqual(record["operator_confirmation"], WORDS)
            self.assertEqual(_store(root), [record])

    def test_it_touches_nothing_else_on_disk(self):
        """The marker, the queue and the descriptor are the three things a reader might
        expect this to move. It moves none of them -- the marker is cleared later and
        elsewhere, as a projection, which is the crash-safety argument."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            before = {rel: (root / rel).read_bytes() for rel in (
                QUEUE_REL, DESCRIPTOR_REL, CAP_RELPATH,
                f"{PAUSED_DIR_REL}/{CAP_ID}.pause", f"{PAUSED_DIR_REL}/{CAP_ID}.json")}
            _request(root)
            for rel, blob in before.items():
                self.assertEqual((root / rel).read_bytes(), blob,
                                 f"{rel} moved, and nothing here may move it")

    def test_asking_again_replaces_rather_than_accumulates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root, "first wording")
            second = _request(root, "second wording")
            self.assertEqual(_store(root), [second])

    def test_the_rendered_command_is_one_physical_line_and_quotes_its_values(self):
        rendered = reapproval.reapproval_command(
            "odd name; rm -rf /", decision_ref="abc", operator_confirmation="it's fine")
        self.assertNotIn("\n", rendered)
        self.assertIn(reapproval.REAPPROVAL_ENTRYPOINT_REL, rendered)
        self.assertNotIn("; rm -rf /", rendered.replace("'odd name; rm -rf /'", ""))


# ---------------------------------------------------------------------------
# 2. EVERY REFUSAL WRITES NOTHING
# ---------------------------------------------------------------------------

class RefusalsWriteNothing(unittest.TestCase):

    def _refuses(self, root, **kwargs):
        with self.assertRaises(reapproval.CapabilityReapprovalError) as caught:
            reapproval.begin_reapproval(str(root), CAP_ID, **kwargs)
        self.assertIsNone(_store(root), "a refusal wrote a record")
        return str(caught.exception)

    def test_no_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            msg = self._refuses(root, decision_ref=_offer_ref(root),
                                operator_confirmation="   ")
            self.assertIn("your own words", msg)

    def test_words_spanning_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            msg = self._refuses(root, decision_ref=_offer_ref(root),
                                operator_confirmation="yes\nplease")
            self.assertIn("split across lines", msg)

    def test_the_printed_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            msg = self._refuses(root, decision_ref=_offer_ref(root),
                                operator_confirmation=reapproval.CONFIRMATION_PLACEHOLDER)
            self.assertIn("still the blank", msg)

    def test_no_decision_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            msg = self._refuses(root, decision_ref="", operator_confirmation=WORDS)
            self.assertIn("reference that was printed", msg)

    def test_a_stale_decision_ref(self):
        """The whole point of the token: the operator answered about a picture, and this
        refuses to file that answer against a different one."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            stale = _offer_ref(root)
            _write(root, CAP_RELPATH, (root / CAP_RELPATH).read_text(encoding="utf-8")
                   + "\n# edited after the offer was printed\n")
            self.assertNotEqual(_offer_ref(root), stale,
                                "precondition failed -- the edit did not move the snapshot")
            msg = self._refuses(root, decision_ref=stale, operator_confirmation=WORDS)
            self.assertIn("has changed since", msg)

    def test_nothing_waiting_for_this_capability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[])
            with self.assertRaises(reapproval.CapabilityReapprovalError):
                reapproval.begin_reapproval(str(root), CAP_ID, decision_ref="anything",
                                            operator_confirmation=WORDS)
            self.assertIsNone(_store(root))


# ---------------------------------------------------------------------------
# 3. WHAT MAKES A REQUEST STOP BINDING -- THE ASYMMETRY WITH KEEP-DISABLED
# ---------------------------------------------------------------------------

class WhatBindsAndWhatVoids(unittest.TestCase):

    def test_a_fresh_request_binds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            record = _request(root)
            self.assertEqual(reapproval.reapproval_requests(str(root)), {CAP_ID: record})

    def test_a_CODE_change_voids_it_where_keep_disabled_would_survive_one(self):
        """The asymmetry, asserted in BOTH directions in one test so neither half can be
        changed without the other being looked at."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root)
            settled_before = keep_disabled.settled_capability_decisions(str(root))
            _write(root, CAP_RELPATH, (root / CAP_RELPATH).read_text(encoding="utf-8")
                   + "\n# the operator changed the code\n")

            self.assertEqual(reapproval.reapproval_requests(str(root)), {},
                             "a code change must void a request to move TOWARD on")
            self.assertEqual(keep_disabled.settled_capability_decisions(str(root)),
                             settled_before,
                             "a code change must NOT disturb keep-disabled's binding")

    def test_a_descriptor_change_voids_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root)
            entries = json.loads((root / DESCRIPTOR_REL).read_text(encoding="utf-8"))
            entries[0]["blast_radius_cap"] = 9999
            _write(root, DESCRIPTOR_REL, json.dumps(entries, indent=2) + "\n")
            self.assertEqual(reapproval.reapproval_requests(str(root)), {})

    def test_a_fresh_revocation_voids_it(self):
        """A NEW re-trial event is a new question, so an answer to the old one stops binding."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root)
            entries = _queue(root)
            entries[0]["requested_at"] = "2099-01-01T00:00:00Z"
            _write(root, QUEUE_REL, json.dumps(entries, indent=2, sort_keys=True) + "\n")
            self.assertEqual(reapproval.reapproval_requests(str(root)), {})

    def test_an_unreadable_store_RAISES_and_never_reads_as_no_request(self):
        """Fail-closed in the direction that matters: presenting "no request" over an
        unreadable store would silently re-assert a pause the operator had lifted."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root)
            _write(root, reapproval.REQUESTS_REL, "{ this is not json")
            with self.assertRaises(reapproval.CapabilityReapprovalError):
                reapproval.reapproval_requests(str(root))


# ---------------------------------------------------------------------------
# 4. STRUCTURAL: ASSERTED OVER THIS MODULE'S OWN SOURCE
# ---------------------------------------------------------------------------

class NothingHereSwitchesAnythingOn(unittest.TestCase):
    """A behavioural test shows only that TODAY'S inputs did not reach such a write. These
    read the source, so a future edit that adds one is caught whether or not a test exercises
    it -- the same reasoning that makes the resolver-monopoly gate the load-bearing control."""

    def setUp(self):
        self.src = _SOURCE.read_text(encoding="utf-8")
        self.tree = ast.parse(self.src)

    def test_it_never_writes_the_accepted_flag(self):
        writes = [n for n in ast.walk(self.tree)
                  if isinstance(n, ast.Constant) and n.value == "accepted"]
        self.assertEqual(writes, [], "this module named the acceptance flag")

    def test_it_deletes_nothing(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, ("unlink", "rmdir", "rmtree", "remove"),
                                 "this module reached for a deletion")

    def test_it_names_no_pause_marker_path(self):
        self.assertNotIn("paused-mechanisms", self.src)
        self.assertNotIn(".pause", self.src)

    def test_the_confirmation_rule_agrees_with_its_sibling_on_every_input(self):
        """An AGREEMENT PIN. The predicate is shared and the operator-facing words are not --
        that module's say the operator is deciding to leave a capability switched OFF, which is
        the opposite of what is decided here. This catches the two rules drifting apart
        without forcing one of them to tell the operator something false."""
        cases = ["", "   ", None, 42, "yes\nplease", "yes\rplease",
                 reapproval.CONFIRMATION_PLACEHOLDER, "  " + WORDS + "  ", WORDS]
        for value in cases:
            with self.subTest(value=value):
                def _rejects(fn, err):
                    try:
                        fn(value)
                        return False
                    except err:
                        return True
                mine = _rejects(reapproval._validate_confirmation,
                                reapproval.CapabilityReapprovalError)
                theirs = _rejects(keep_disabled._validate_confirmation,
                                  keep_disabled.CapabilityKeepDisabledError)
                self.assertEqual(mine, theirs,
                                 "the two confirmation rules disagree on this input")



# ---------------------------------------------------------------------------
# 5. REACHABLE -- enrolled, and the printed command actually runs
# ---------------------------------------------------------------------------

class TheOperatorCanActuallyReachIt(unittest.TestCase):
    """A mechanism nothing can invoke is a zero-caller mechanism, which this chain forbids.
    These exercise the route rather than asserting it."""

    def test_it_is_enrolled_where_an_emitted_project_gets_it(self):
        entry = command_manifest.find_command(reapproval.REAPPROVAL_COMMAND_NAME)
        self.assertIsNotNone(entry, "the command is not enrolled in the manifest")
        self.assertEqual(entry.command_class, command_manifest.LIVE_WRITE)
        self.assertFalse(command_manifest.is_allowlist_eligible(entry),
                         "a command that writes consent must always ask")
        # EXISTENCE, not enrolment: the prefix's script path must be a real file.
        script = entry.command_prefix.split()[-1]
        self.assertTrue((_AGENTS_LIB / script.replace("agents/lib/", "", 1)).exists(), script)

    def test_the_command_as_printed_runs_verbatim_and_records(self):
        """The cardinal rule, exercised: take the line a surface would print, run it VERBATIM
        from the project root as a separate process, and check the request is on file --
        while the capability is still off and still unapproved."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            (root / "agents" / "lib").mkdir(parents=True, exist_ok=True)
            os.symlink(str(_AGENTS_LIB / "external_write"),
                       str(root / "agents" / "lib" / "external_write"))
            rendered = reapproval.reapproval_command(CAP_ID, decision_ref=_offer_ref(root))
            proc = subprocess.run(
                ["/bin/sh", "-c",
                 rendered.replace("python3 ", f"{sys.executable} ", 1)
                         .replace(reapproval.CONFIRMATION_PLACEHOLDER, "yes, start it")],
                cwd=str(root), capture_output=True, text=True)
            self.assertEqual(proc.returncode, reapproval.EXIT_RECORDED,
                             proc.stdout + proc.stderr)
            self.assertEqual(list(reapproval.reapproval_requests(str(root))), [CAP_ID])
            descriptor = json.loads((root / DESCRIPTOR_REL).read_text(encoding="utf-8"))
            self.assertFalse(descriptor[0]["accepted"],
                             "asking must not approve anything")
            self.assertTrue((root / f"{PAUSED_DIR_REL}/{CAP_ID}.pause").exists(),
                            "asking must not clear the marker -- that is reconciliation's")

    def test_the_command_as_printed_refuses_the_untouched_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            (root / "agents" / "lib").mkdir(parents=True, exist_ok=True)
            os.symlink(str(_AGENTS_LIB / "external_write"),
                       str(root / "agents" / "lib" / "external_write"))
            rendered = reapproval.reapproval_command(CAP_ID, decision_ref=_offer_ref(root))
            proc = subprocess.run(
                ["/bin/sh", "-c", rendered.replace("python3 ", f"{sys.executable} ", 1)],
                cwd=str(root), capture_output=True, text=True)
            self.assertEqual(proc.returncode, reapproval.EXIT_BAD_ARGS,
                             proc.stdout + proc.stderr)
            self.assertFalse((root / reapproval.REQUESTS_REL).exists())



# ---------------------------------------------------------------------------
# 6. THE BRANCH -- what a recorded request actually changes, and what it does not
# ---------------------------------------------------------------------------

class WhatIsRecordedAndWhatItDoesNotChange(unittest.TestCase):
    """RENAMED 2026-08-21. It was `WhatAReleaseDoesAndDoesNotChange`, and there is no longer a
    release for it to be about: recording a request changes nothing outside its own store. A class
    name asserting a mechanism that was removed is the same defect as a test docstring doing it."""
    """`reconcile_state` re-asserts a consent pause on EVERY status read (it is reached by the
    reconcile-on-read self-heal). So a release that the next read undoes is not a release, and
    every assertion here is taken through the real `reconcile_state`."""

    def setUp(self):
        # The fixture capability's own op_kind, registered GATED: ordinary live execution
        # positively requires an accepted descriptor. Without a registered contract the
        # posture check refuses on `CONTRACT_UNKNOWN`, which would make every test below
        # pass for the wrong reason.
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("F",), produces=(), dependency_set=("adapters.py",),
            verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="sensitive_data",
            requires_accepted_phase=True, blast_radius_cap=25)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)

    def _markers(self, root):
        return sorted(p.name for p in (root / PAUSED_DIR_REL).iterdir())

    def _reconcile(self, root):
        return lifecycle_state.reconcile_state(str(root), CAP_ID)

    # ★ FIVE MORE TESTS DELETED (2026-08-21), AND THIS TIME BY PROOF RATHER THAN BY GUESS.
    #
    #   test_WITHOUT_a_request_the_marker_is_re_asserted
    #   test_an_UNGATED_op_kind_keeps_its_marker_even_WITH_a_request
    #   test_a_PERSISTING_live_bounded_test_surface_keeps_its_marker
    #   test_an_INTEGRITY_hold_RETAINS_the_pause_even_WITH_a_request
    #   test_an_unreadable_request_store_RETAINS_the_pause
    #
    # THE PROOF: ``reapproval_requests`` has ZERO production callers (measured by ``ast`` over
    # every non-test module, against a control that finds the marker writer's one caller). A
    # recorded request therefore cannot influence ANY production outcome -- so every test whose
    # only discriminator is "even WITH a request" passes for a reason unrelated to its own name.
    # ``_read_request_records``' two callers are both inside the request module itself.
    #
    # This is the OPPOSITE of how the previous eight were handled, and deliberately so. An
    # earlier pass reasoned "the marker is now unconditionally retained, so these are all
    # vacuous" and measurement DISPROVED it -- two ``_clear_paused_marker`` callers survive, an
    # accepted capability and the evidence-bound integrity release. So retention is conditional,
    # and the vacuity had to be established from the READ side (nothing consumes the request)
    # rather than the WRITE side (the marker is always kept). Same conclusion for five of them,
    # reached by evidence instead of by inference, and the other three are KEPT.
    #
    # COVERED ELSEWHERE, which is why deleting rather than retargeting is right: the base
    # invariant is `test_consent_decision_cross_product`; an integrity pause not being released
    # is `test_capability_pause_release.ThePauseIsPreservedTests` (25 tests).

    # ★ FIVE TESTS WERE DELETED HERE (2026-08-21) AND THIS RECORDS WHICH AND WHY.
    #
    #   test_WITH_a_request_the_marker_is_released_and_STAYS_released
    #   test_the_two_facts_are_now_INDEPENDENT
    #   test_the_STATUS_SURFACE_itself_does_not_put_the_marker_back
    #   test_a_SIBLING_capabilitys_bounded_surface_does_NOT_block_this_release
    #   test_a_CODE_change_RESTORES_the_marker_on_the_very_next_pass
    #
    # Every one asserted that recording a re-approval REQUEST releases the pause marker. That
    # mechanism is refuted and removed: a request is not the supervised trial, and the marker is
    # what the trial removes. These are a REMOVED MECHANISM, not weakened assertions -- they went
    # red because their subject no longer exists, and retargeting them would mean inventing a
    # release for them to check.
    #
    # WHAT REPLACES THEM: `test_consent_decision_cross_product.py`, which holds the surviving
    # invariant -- a capability with an open migration keeps its marker whatever the operator has
    # recorded -- over the full cross-product of the two decisions, which is the coverage whose
    # absence let the contradictory state ship.
    #
    # ★ THE EIGHT REMAINING TESTS IN THIS CLASS ARE FLAGGED, NOT CLEARED. They assert the marker
    # is RETAINED under specific conditions and they still pass. Some may now pass VACUOUSLY,
    # because the request-driven release they were written against is gone. They are NOT deleted
    # on that suspicion: the marker is still cleared conditionally by two OTHER paths -- an
    # accepted capability, and the evidence-bound integrity release -- so a test about an
    # unrepaired integrity hold may still discriminate. A first pass at reasoning about these
    # concluded "the marker is now unconditionally retained", which measurement disproved.
    # Each needs its own before/after check. OWED.


    def test_a_RECORDED_REQUEST_does_NOT_produce_a_green_status(self):
        """RENAMED 2026-08-21: there is no release. Assertions unchanged, and they are kept
        because they are stronger than the cross-product's -- this one also asserts the
        capability appears in ``red_capabilities``, not merely that overall is not green."""
        """The binding constraint, in the words it was given in: do not let marker absence
        produce green. The open queue entry holds the capability red on its own."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _request(root)
            self._reconcile(root)
            from external_write import capability_health
            status = capability_health.overall_status(str(root))
            self.assertFalse(status["normal_status_allowed"], status)
            self.assertEqual(status["overall"], "red")
            self.assertIn(CAP_ID, status["red_capabilities"])







    def test_a_capability_with_NO_DESCRIPTOR_of_its_own_is_recorded_and_stays_paused(self):
        """RETARGETED 2026-08-21. Its marker assertion is now unconditional -- nothing consumes
        the request -- so the marker half is covered by the cross-product and is retained here
        only as context. What still DISCRIMINATES, and why this test is kept: the request IS
        recorded for a descriptor-less capability, and the hold classifier still calls that a
        CONSENT hold. Both are assertions about the stores, which the removal did not touch."""
        """Silence refuses, and here silence is easy to miss. The posture check's second
        conjunct scans the descriptors it is handed; hand it an empty set and that conjunct
        has nothing to reject, so a capability with no declared surface would sail through on
        the first conjunct alone. It refuses before the check instead.

        ★ THE DESCRIPTOR IS ABSENT FROM THE START, AND THAT IS THE ONLY SHAPE THAT REACHES
        THIS GUARD. A first version of this test recorded the request and THEN removed the
        descriptor -- but the descriptor's fields are pinned in the authorization snapshot, so
        removing it voids the request and conjunct (C) refuses first. That version passed and
        the mutation removing this guard SURVIVED it: a test green for a reason other than the
        one it names. Recorded here because the shape is easy to re-introduce."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, descriptor=[{"id": "a_completely_different_capability",
                                              "name": "Other",
                                              "risk_class": "standing_automation",
                                              "declared_test_target": "copy",
                                              "blast_radius_cap": 25,
                                              "accepted": False,
                                              "phase_id": "phase1"}])
            _request(root)
            # PRECONDITIONS, so a retained marker cannot be explained by either other
            # conjunct: the request binds, and the hold is an admitted consent hold.
            self.assertIn(CAP_ID, reapproval.reapproval_requests(str(root)),
                          "precondition failed -- conjunct (C) would refuse first")
            from external_write import hold_classification
            admission = hold_classification.trial_admission(str(root), CAP_ID)
            self.assertTrue(admission.admitted and admission.hold == hold_classification.HOLD_CONSENT,
                            "precondition failed -- conjunct (A) would refuse first")

            self.assertTrue(self._reconcile(root).marker_present,
                            "a capability with no descriptor of its own was released")
            self.assertNotEqual(self._markers(root), [])

    def test_the_gates_EMPTY_descriptor_set_is_the_fail_open_shape(self):
        """★ A HAZARD PIN, not a behaviour this project wants. Measured on the gate:

            descriptor_set=[None]  -> REFUSED (posture_descriptor_unreadable)
            descriptor_set=[]      -> PERMITTED          <- the fail-open shape
            descriptor_set=[{...}] -> PERMITTED          (positive control)

        The composed decision passes a ONE-ELEMENT list -- `[descriptor_entry]` -- so an absent
        descriptor arrives as `[None]` and the gate's own per-entry check refuses it. That is
        why removing the local `isinstance` guard leaves the suite green. It is a REDUNDANCY,
        and a fragile one: 'simplifying' the call to `[entry] if entry else []` would hand the
        gate an empty set, its second conjunct would have nothing to reject, and a capability
        with no declared surface would be released. This pins the difference so that
        simplification cannot be made silently."""
        contracts_mod.OPERATION_CONTRACTS["_hazard_gated"] = OperationContract(
            op_kind="_hazard_gated", writes=("F",), produces=(),
            dependency_set=("adapters.py",),
            verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="sensitive_data",
            requires_accepted_phase=True, blast_radius_cap=25)
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, "_hazard_gated", None)
        from external_write import write_gate
        absent = write_gate.posture_permits_marker_release(
            ["_hazard_gated"], descriptor_set=[None])
        self.assertFalse(absent.permitted)
        # WHICH refusal, not merely that one happened: if this moves to a different clause the
        # local guard's redundancy argument no longer holds and must be re-derived.
        self.assertEqual(absent.condition,
                         write_gate.CONDITION_POSTURE_DESCRIPTOR_UNREADABLE)
        self.assertTrue(write_gate.posture_permits_marker_release(
            ["_hazard_gated"], descriptor_set=[]).permitted,
            "if this ever refuses, the local guard is no longer the only thing standing "
            "between an absent descriptor and a release -- re-read the composed decision")



if __name__ == "__main__":  # pragma: no cover
    unittest.main()
