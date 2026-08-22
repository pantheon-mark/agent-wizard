"""The refusal is SPLIT: the gate names the condition, the health surface names the repair.

The state this file is about
----------------------------
``write_gate``'s paused-op_kind branch used to end with a parenthetical naming ONE repair
-- "run the rebuild-paused-capability flow to repair and re-accept it" -- for a condition
that has TWO classes with two different exits, and no way to tell them apart.

The gate cannot tell them apart, and that is structural rather than an oversight: at that
branch the decision is a membership test of ``op.op_kind`` against the UNION frozenset of
``paused_op_kinds`` across every marker in the directory, and nothing else reaches it: no
capability id, no marker, no class. So the refusal it emits is byte-identical for a
consent-class pause and a contract-class one -- pinned below -- and a repair clause on it
is a claim the gate has no basis for. It named a repair that is FALSE for every paused
capability on the one real operator estate there is.

So the gate now names the CONDITION only, which is what it knows, and the exit is rendered
where the class is: ``capability_health.overall_status``, which already computes all three
inputs before it returns.

What is asserted here
---------------------
* the gate still refuses, with the same typed condition and the same detail, and its
  sentence no longer names a repair;
* every capability in ``paused_capabilities`` has EXACTLY ONE entry in
  ``paused_capability_exit["actions"]`` -- never a silent omission, because absence reads
  as "nothing to do";
* every exit comes from the one module entitled to produce it and none is composed at the
  call site -- which is not the same as "every string already existed": two dispositions
  re-key a string rendered earlier in the same call, three call the module that owns the
  sentence;
* and the printed bytes, run through ``/bin/sh`` from the project root, move the state.

Every fixture is written at the real emitted relative paths inside a fresh
``tempfile.TemporaryDirectory()``.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
_SRC_LIB = _AGENTS_LIB / "external_write"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health  # noqa: E402
from external_write import capability_keep_disabled as keep_disabled  # noqa: E402
from external_write import lifecycle_state  # noqa: E402
from external_write import state_actions  # noqa: E402
from external_write import write_gate  # noqa: E402

CAP_ID = "demo"
CAP_RELPATH = f"agents/capabilities/{CAP_ID}_capability.py"
ADAPTER_RELPATH = "agents/adapters/demo_adapter.py"
OP_KIND = "demo.write"
QUEUE_REL = "agents/handoffs/pending_migrations.json"
DESCRIPTOR_REL = "security/capability_descriptors.json"
PAUSED_DIR_REL = ".wizard/paused-mechanisms"

CLEAN_SRC = '''"""Demo capability."""

OP_KIND = "demo.write"


def describe():
    return "demo"


def propose_operations(facade, batch_id):
    return []
'''

# The same module with a hand-rolled sealed-kernel import: scanner-RED, verified by the
# real scanner in the contract-class fixture below.
DIRTY_SRC = CLEAN_SRC.replace(
    '"""Demo capability."""',
    '"""Demo capability -- hand-rolled mint loop."""\n'
    'from external_write.run_envelope import mint_run_envelope')


def _write(root: Path, relpath: str, text: str) -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _descriptor():
    return [{"id": CAP_ID, "name": "Demo", "risk_class": "standing_automation",
             "declared_test_target": "copy", "blast_radius_cap": 25,
             "accepted": False, "phase_id": "phase1"}]


def _consent_entry():
    return {"mechanism_id": CAP_ID, "requested_at": "2026-08-13T12:05:38Z",
            "kind": lifecycle_state.RETRIAL_KIND_REPUDIATED,
            "reason": lifecycle_state.REPUDIATION_RETRIAL_REASON,
            "suggested_next_step": lifecycle_state.RETRIAL_NEXT_STEP,
            "status": "pending"}


def _missing_predicates_entry():
    """Field-for-field the shape ``upgrade_reconcile`` writes for this kind — a real
    producer-written entry that is NOT a bypass, on the same shared queue."""
    return {"mechanism_id": CAP_ID, "writer_relpath": ADAPTER_RELPATH,
            "entrypoint_relpath": None, "requested_at": "2026-08-13T12:05:38Z",
            "from_version": "v0.23.0", "to_version": "v0.24.0",
            "kind": "missing_evidence_predicates",
            "missing_predicates": ["prestate_snapshot_diff_v1"],
            "reason": ("a contract upgrade added a required adapter evidence predicate "
                       "(prestate_snapshot_diff_v1) this capability's adapter did not "
                       "declare"),
            "suggested_next_step": (
                "Use the rebuild-paused-capability flow: implement the real "
                "prestate_snapshot_diff_v1 predicate method(s) auto-scaffolded in "
                f"{ADAPTER_RELPATH} (they currently raise NotImplementedError), then let "
                "that flow carry this capability through proof and acceptance again."),
            "status": "pending"}


def _contract_entry(paused_content_sha256="0" * 64):
    return {"mechanism_id": CAP_ID, "requested_at": "2026-08-13T12:05:38Z",
            "kind": "external_write_gate_violation", "writer_relpath": CAP_RELPATH,
            "reason": "this file changes something outside the project directly",
            "suggested_next_step": "rebuild it", "status": "pending",
            "paused_content_sha256": paused_content_sha256}


def _marker(root: Path, *, violations=None, content_sha=None):
    """The pause-marker PAIR. ``violations``/``content_sha`` present = the shape the
    upgrade writes; absent = the shape ``reconcile_state`` re-creates."""
    _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.pause", "")
    state = {"mechanism_id": CAP_ID, "canonical_id": CAP_ID,
             "writer_relpath": CAP_RELPATH, "entrypoint_relpath": None,
             "state": "paused_live_write", "paused_op_kinds": [OP_KIND],
             "paused_at": "2026-08-13T12:05:38Z",
             "reason": "capability descriptor not accepted; migration pending",
             "credentials_preserved": True, "migration_status": "pending"}
    if violations is not None:
        state["violations"] = violations
    if content_sha is not None:
        state["paused_content_sha256"] = content_sha
    _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json",
           json.dumps(state, indent=2, sort_keys=True) + "\n")


def _project(tmp, *, entries, src=CLEAN_SRC, marker=True, queue_file=True, **marker_kw):
    root = Path(tmp)
    _write(root, CAP_RELPATH, src)
    _write(root, DESCRIPTOR_REL, json.dumps(_descriptor(), indent=2) + "\n")
    if queue_file:
        _write(root, QUEUE_REL, json.dumps(entries, indent=2, sort_keys=True) + "\n")
    if marker:
        _marker(root, **marker_kw)
    return root


# ---------------------------------------------------------------------------
# 1. THE GATE NAMES THE CONDITION AND STOPS
# ---------------------------------------------------------------------------

class TheGateNamesTheConditionAndNotARepair(unittest.TestCase):
    """The subtraction, and the invariance around it.

    The gate is not the surface that can carry a repair here, so it does not carry one.
    Everything else about the refusal is unchanged, and that is asserted field by field
    rather than left to the suite."""

    def _refusal(self, target="live", paused_root=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json",
                   json.dumps({"mechanism_id": CAP_ID,
                               "paused_op_kinds": [OP_KIND]}) + "\n")
            decision = write_gate.evaluate_write_gate(
                write_gate.Operation(surface="demo", op_kind=OP_KIND, batch_id="b1"),
                descriptor_set=_descriptor(), target=target,
                paused_root=str(root / PAUSED_DIR_REL))
            self.assertFalse(decision.permitted)
            # WHICH refusal, asserted in the helper so every test below inherits it.
            # Not ceremony: this fixture can fall through to a LATER gate
            # (`capability_identity_absent`) if the marker stops matching, and a
            # prose assertion about "the refusal" would then be measuring the wrong
            # one while still going red or green for unrelated reasons.
            self.assertEqual(
                decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                write_gate.CONDITION_OP_KIND_PAUSED)
            return decision.refusal.detail

    def test_the_refusal_no_longer_names_the_rebuild_flow(self):
        # The clause was FALSE for the consent class and for every paused capability on
        # the one real operator estate. It is gone.
        reason = self._refusal()["reason"]
        self.assertNotIn("rebuild-paused-capability", reason)
        self.assertNotIn("re-accept", reason)

    def test_the_refusal_names_no_repair_at_all_here(self):
        # The gate's "Repair:" guarantee is scoped to the DESCRIPTOR conditions (the
        # A3 grid), and this condition has never been inside it -- the pause refuses
        # before descriptor resolution. Pinned so a later hand does not add one back
        # to the one branch that cannot know which repair is true.
        self.assertNotIn("Repair:", self._refusal()["reason"])

    def test_the_condition_it_does_name_is_unchanged(self):
        reason = self._refusal()["reason"]
        self.assertIn("paused pending migration", reason)
        self.assertIn(repr(OP_KIND), reason)

    def test_every_other_field_of_the_refusal_is_unchanged(self):
        detail = self._refusal()
        self.assertEqual(detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_OP_KIND_PAUSED)
        self.assertEqual(detail["op_kind"], OP_KIND)
        self.assertIs(detail["paused"], True)
        self.assertEqual(detail["gate"], "write_gate_v1")
        self.assertEqual(sorted(detail),
                         ["condition", "gate", "op_kind", "paused", "reason"])

    def test_it_still_refuses_the_trial_target_exactly_as_it_refuses_a_live_write(self):
        # The pause is NOT exempted for the trial, and the subtraction did not move the
        # branch. Both targets, same condition, same sentence.
        live = self._refusal(target="live")
        trial = self._refusal(target=write_gate.TRIAL_TARGET)
        self.assertEqual(live[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_OP_KIND_PAUSED)
        self.assertEqual(trial[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_OP_KIND_PAUSED)
        self.assertEqual(live["reason"], trial["reason"])

    def test_the_sentence_is_class_blind_and_that_is_why_it_carries_no_repair(self):
        """The premise the whole split rests on, pinned rather than asserted in prose.

        Drive BOTH classes through the real ``reconcile_state`` and then the real gate:
        the refusal is byte-identical. A repair clause here could only ever be right for
        one of them."""
        reasons = set()
        # The contract row MUST use the scanner-red source. `reconcile_state` reaps a
        # resolved writer migration before it reconciles, so a gate-violation entry
        # whose file scans clean is settled and no marker is written at all -- the row
        # then refuses at a LATER gate (`capability_identity_absent`) and the set below
        # differs for a reason that has nothing to do with the pause. Caught by reading
        # the first red rather than banking it.
        for entry, src in ((_consent_entry(), CLEAN_SRC),
                           (_contract_entry(), DIRTY_SRC)):
            with tempfile.TemporaryDirectory() as tmp:
                root = _project(tmp, entries=[entry], src=src, marker=False)
                lifecycle_state.reconcile_state(str(root), CAP_ID)
                decision = write_gate.evaluate_write_gate(
                    write_gate.Operation(surface="demo", op_kind=OP_KIND,
                                         batch_id="b1"),
                    descriptor_set=_descriptor(), target="live",
                    # The RUNNING capability's identity, which the one production caller
                    # always supplies. A hold is now the held capability's rather than the
                    # op_kind's, so a gate call that names nobody is refused for a
                    # DIFFERENT reason (`hold_identity_absent`) and would never reach the
                    # paused sentence this test is about.
                    capability_id=CAP_ID,
                    paused_root=str(root / PAUSED_DIR_REL))
                self.assertFalse(decision.permitted)
                # WHICH refusal — see the helper above for why this is load-bearing
                # rather than ceremony: without it, a row that stopped reaching the
                # pause would still contribute a "reason" and this set would differ
                # for a reason that has nothing to do with the sentence under test.
                self.assertEqual(
                    decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                    write_gate.CONDITION_OP_KIND_PAUSED)
                reasons.add(decision.refusal.detail["reason"])
        self.assertEqual(len(reasons), 1, reasons)


# ---------------------------------------------------------------------------
# 2. THE SURFACE THAT CAN CARRY THE REPAIR, DOES
# ---------------------------------------------------------------------------

class EveryPausedCapabilityHasExactlyOneNamedExit(unittest.TestCase):
    """The completeness property, and it is the whole trustworthiness of the key.

    A capability missing from ``actions`` reads as "nothing to do about this one", which
    is the fail-OPEN direction for a surface whose job is to say what is outstanding. So
    the mapping is quantified over ``paused_capabilities`` itself."""

    def _status(self, root):
        return capability_health.overall_status(str(root))

    def _assert_complete(self, status):
        self.assertIn("paused_capability_exit", status)
        actions = status["paused_capability_exit"]["actions"]
        self.assertEqual(sorted(actions), sorted(status["paused_capabilities"]))
        for cap_id, text in actions.items():
            self.assertTrue(isinstance(text, str) and text.strip(), (cap_id, text))
        return actions

    def test_consent_class_open_relays_the_keep_disabled_command_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_consent_entry()])
            status = self._status(root)
            actions = self._assert_complete(status)
            # THE SAME STRING the module that owns the command rendered -- relayed, not
            # re-composed. Equality against `capability_decision.actions` is the check
            # that no second render exists.
            self.assertEqual(actions[CAP_ID],
                             status["capability_decision"]["actions"][CAP_ID])
            self.assertIn(keep_disabled.KEEP_DISABLED_ENTRYPOINT_REL, actions[CAP_ID])

    def test_consent_class_settled_says_it_is_settled_and_offers_no_way_back_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_consent_entry()])
            offer = keep_disabled.pending_capability_decisions(str(root))[CAP_ID]
            keep_disabled.keep_capability_disabled(
                str(root), CAP_ID, decision_ref=offer["decision_ref"],
                operator_confirmation="Leave it off.")
            status = self._status(root)
            actions = self._assert_complete(status)
            # Still paused, still listed, and now carrying the DECIDED disposition --
            # this module's own single-source sentence, not a second wording.
            self.assertEqual(status["paused_capabilities"], [CAP_ID])
            self.assertEqual(status["operator_disabled_capabilities"], [CAP_ID])
            self.assertEqual(actions[CAP_ID],
                             capability_health._operator_disabled_message(CAP_ID))
            self.assertNotIn("switch it back on", actions[CAP_ID])

    def test_contract_class_relays_the_bypass_action_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_contract_entry()], src=DIRTY_SRC)
            status = self._status(root)
            actions = self._assert_complete(status)
            self.assertEqual(
                actions[CAP_ID],
                status["open_external_write_bypass"]["actions"][CAP_RELPATH])

    def test_no_open_item_names_every_pause_record_and_routes_to_a_person(self):
        # Brief section 3 / E1's carried finding: marker present, queue file GONE. The
        # release predicate refuses on the missing queue file, every other action field
        # is empty, and before this key the exit appeared NOWHERE.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], queue_file=False,
                            violations=[{"path": CAP_RELPATH, "line": 2,
                                         "kind": "sealed_kernel_import"}],
                            content_sha="0" * 64)
            self.assertFalse((root / QUEUE_REL).exists())
            status = self._status(root)
            actions = self._assert_complete(status)
            text = actions[CAP_ID]
            for suffix in capability_health.PAUSE_MARKER_SUFFIXES:
                self.assertIn(f"{PAUSED_DIR_REL}/{CAP_ID}{suffix}", text)
            self.assertIn("assistant", text)

    def test_the_no_open_item_route_prescribes_no_act_on_the_records(self):
        """It must not tell the operator to clear the records, and it must not go silent.

        This route fires exactly where the pause CLASS is unestablishable -- the queue
        entry that carried it is what has gone. A "once it passes the safety check,
        delete these" instruction is a CODE check standing in for a CONSENT check, and if
        the pause underneath encoded a withdrawn approval, following it is an unpause for
        a fact no code check can settle. Two independent vendors refused that direction
        for this cut. The other failure is equally real: deleting the route restores the
        no-exit state it was added to close, so silence is not the fix either."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], queue_file=False)
            text = self._assert_complete(self._status(root))[CAP_ID]
            for banned in ("delet", "remov", "clear them", "passes the safety check"):
                self.assertNotIn(banned, text.lower(), banned)
            # ...and it is not silent: it says which files, that the cause is unknown,
            # that the two causes differ, and who to take it to.
            self.assertIn("Nothing left outstanding says why", text)
            self.assertIn("assistant", text)
            # It must not overclaim the pause's reach either -- the deny branch is
            # scoped to the sanctioned write route, and "will not write anything" is a
            # catalogued defective phrasing.
            self.assertNotIn("will not write anything", text)
            self.assertIn("ability to make changes outside your project", text)

    def test_the_no_open_item_route_enumerates_no_causes(self):
        """It must not tell the operator there are exactly two reasons, because at THIS
        branch it cannot know that there are.

        The branch is reached when nothing outstanding explains the pause, and the
        capability-scoped queue kinds are not two. `missing_evidence_predicates` is a
        third, written by the upgrade for a capability whose adapter is missing a newly
        required evidence predicate -- and once that entry is closed, this is the branch
        that fires. An enumeration that fits neither of the two named cases is a fresh
        false claim, authored by the fix that removed the previous one.

        What survives is what IS true at this branch: nothing outstanding says why.

        NOT "the record that would have said is gone": a cause-recording marker states why
        in its own `violations` and `reason`, and the sentence names that marker."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], queue_file=False)
            text = self._assert_complete(self._status(root))[CAP_ID]
            for enumeration in ("two different reasons", "two reasons",
                                "only one of them is about the code"):
                self.assertNotIn(enumeration, text, enumeration)
            self.assertIn("Nothing left outstanding says why", text)
            self.assertNotIn("no longer there", text)

    def test_the_records_the_route_names_are_the_ones_that_actually_hold_it(self):
        """RUN IT: the naming is a CLAIM, and this is the claim being true.

        The route says these records "are what hold it that way". It deliberately does
        NOT instruct anyone to remove them (see the test above) -- but if removing
        exactly this set did not lift the block, the route would be naming the wrong
        files, and an operator's assistant acting on it would be looking in the wrong
        place. So the set is exercised rather than asserted: remove exactly the files the
        route names, re-read, and the capability is no longer held.

        Same instrument as the sibling wrapper route's own proof
        (`test_suppressed_invocation_tripwire.test_removing_the_whole_pair_also_clears_it`)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], queue_file=False)
            before = self._status(root)
            text = self._assert_complete(before)[CAP_ID]
            self.assertEqual(before["paused_capabilities"], [CAP_ID])

            # The files to remove are READ OUT OF THE RENDERED SENTENCE, not retyped --
            # a hand-built list would prove the fixture, not the route.
            named = [rel for rel in
                     (f"{PAUSED_DIR_REL}/{CAP_ID}{s}"
                      for s in capability_health.PAUSE_MARKER_SUFFIXES)
                     if rel in text]
            self.assertEqual(len(named), len(capability_health.PAUSE_MARKER_SUFFIXES),
                             named)
            for rel in named:
                self.assertTrue((root / rel).exists(), rel)
                (root / rel).unlink()

            after = self._status(root)
            self.assertEqual(after["paused_capabilities"], [])
            self.assertEqual(after["paused_capability_exit"]["actions"], {})
            # And the gate agrees -- the block is gone, not merely reported differently.
            decision = write_gate.evaluate_write_gate(
                write_gate.Operation(surface="demo", op_kind=OP_KIND, batch_id="b1"),
                descriptor_set=_descriptor(), target="live",
                paused_root=str(root / PAUSED_DIR_REL))
            self.assertNotEqual(
                (decision.refusal.detail.get(write_gate.REFUSAL_CONDITION_KEY)
                 if decision.refusal else None),
                write_gate.CONDITION_OP_KIND_PAUSED)

    def test_removing_only_one_of_the_named_records_does_not_lift_it(self):
        """Why the route names EVERY file rather than "the record", singular.

        The pair has two roles. This is the measurement behind the sibling route's own
        "they work as a set" wording, re-run for the capability surface: drop one half
        and the capability is still held."""
        for suffix in capability_health.PAUSE_MARKER_SUFFIXES:
            with self.subTest(suffix), tempfile.TemporaryDirectory() as tmp:
                root = _project(tmp, entries=[], queue_file=False)
                (root / PAUSED_DIR_REL / f"{CAP_ID}{suffix}").unlink()
                still = self._status(root)
                self.assertEqual(still["paused_capabilities"], [CAP_ID], suffix)
                self._assert_complete(still)

    def test_the_no_open_item_route_is_registry_rendered_not_composed_here(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], queue_file=False)
            actions = self._assert_complete(self._status(root))
            self.assertEqual(
                actions[CAP_ID],
                state_actions.route_for_paused_capability_with_no_open_item(
                    CAP_ID,
                    [f"{PAUSED_DIR_REL}/{CAP_ID}{s}"
                     for s in capability_health.PAUSE_MARKER_SUFFIXES]))

    def test_an_unpaused_project_carries_an_empty_mapping_not_a_missing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], marker=False)
            status = self._status(root)
            self.assertEqual(status["paused_capabilities"], [])
            self.assertEqual(status["paused_capability_exit"]["actions"], {})
            self.assertFalse(status["paused_capability_exit"]["read_error"])

    def test_a_non_bypass_queue_kind_is_not_described_as_an_unrepaired_bypass(self):
        """Disposition 4 must be KIND-AWARE, and the map it used was not.

        `missing_evidence_predicates` is a real producer-written kind: a contract upgrade
        added a required adapter evidence predicate the capability's adapter did not
        declare. Its producer says in terms that *"there is no bypass violation here --
        this capability's write path is unchanged and still gate-conformant"*, and the
        entry carries its own correct next step (implement the scaffolded predicate).

        Two maps are built from the same loop over the same entries. `descriptions` is
        kind-aware; the mechanism_id-keyed ACTION map is kind-blind, so reading it handed
        this capability "rebuild it so it routes through the sanctioned bulk path" -- the
        one instruction that is false for it. That is the same defect class, on the same
        surface, that was already repaired once for the relpath-keyed description map
        while its sibling was left blind."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_missing_predicates_entry()])
            _write(root, ADAPTER_RELPATH, '"""Adapter."""\n')
            status = self._status(root)
            actions = self._assert_complete(status)
            text = actions[CAP_ID]
            self.assertNotIn("external-write bypass is unrepaired", text)
            self.assertNotIn("sanctioned bulk path", text)
            # It gets the entry's OWN recorded next step -- the same string the
            # kind-aware description map already carries for that writer.
            self.assertEqual(
                text,
                status["open_external_write_bypass"]["descriptions"][ADAPTER_RELPATH])
            self.assertIn("prestate_snapshot_diff_v1", text)

    def test_a_real_bypass_still_gets_the_bypass_action(self):
        """The other direction of the same predicate — this is what stops the fix above
        from being "describe everything as its own next step", which would lose the
        registry-rendered repair for the case it IS right for."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_contract_entry()], src=DIRTY_SRC)
            status = self._status(root)
            actions = self._assert_complete(status)
            self.assertIn("external-write bypass is unrepaired", actions[CAP_ID])
            self.assertEqual(
                actions[CAP_ID],
                status["open_external_write_bypass"]["actions"][CAP_RELPATH])

    def test_no_exit_ever_routes_the_operator_to_add_capability(self):
        """The F-77 dead end, carried forward to the surface that now owns the route.

        `add-capability`'s scope is NEW capabilities, so sending an operator there with
        an existing paused one is a dead end. The gate's refusal used to be where that
        was pinned; the gate no longer names any route, so the property is pinned HERE,
        over every disposition this key can render, including the settled one and the
        no-open-item one that did not exist when F-77 was closed."""
        cases = {
            "consent-open": dict(entries=[_consent_entry()]),
            "contract-open": dict(entries=[_contract_entry()], src=DIRTY_SRC),
            "no-open-item": dict(entries=[], queue_file=False),
        }
        for name, kwargs in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = _project(tmp, **kwargs)
                actions = self._assert_complete(self._status(root))
                self.assertEqual(sorted(actions), [CAP_ID], name)
                self.assertNotIn("add-capability", actions[CAP_ID], name)

    def test_the_addition_does_not_move_normal_status_allowed(self):
        # A REPORT field. It must not become a gate.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_consent_entry()])
            self.assertFalse(self._status(root)["normal_status_allowed"])
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], marker=False)
            self.assertTrue(self._status(root)["normal_status_allowed"])


class AnUnreadableSourceRefusesToCharacteriseRatherThanGuess(unittest.TestCase):
    """Fail-closed. A classification this read could not make must never render as a
    confident exit -- and must never render as an omission either."""

    def test_an_unreadable_decision_store_routes_to_a_person_and_flags_read_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_consent_entry()])
            _write(root, keep_disabled.DECISIONS_REL, "{not json")
            status = capability_health.overall_status(str(root))
            self.assertTrue(status["capability_decision"]["read_error"])
            exit_key = status["paused_capability_exit"]
            self.assertTrue(exit_key["read_error"])
            self.assertEqual(sorted(exit_key["actions"]),
                             sorted(status["paused_capabilities"]))
            self.assertEqual(exit_key["actions"][CAP_ID],
                             state_actions.route_for_unclassified_state(CAP_ID))


# ---------------------------------------------------------------------------
# 3. RUN THE PRINTED BYTES
# ---------------------------------------------------------------------------

class ThePrintedExitRunsAndMovesTheState(unittest.TestCase):
    """Not a paraphrase of the command -- the bytes the surface prints, run through
    ``/bin/sh`` from the project root, exactly as an operator would."""

    def _emitted_project(self, tmp, entry, src=CLEAN_SRC):
        root = Path(tmp)
        shutil.copytree(_SRC_LIB, root / "agents" / "lib" / "external_write")
        _write(root, CAP_RELPATH, src)
        _write(root, DESCRIPTOR_REL, json.dumps(_descriptor(), indent=2) + "\n")
        _write(root, QUEUE_REL, json.dumps([entry], indent=2, sort_keys=True) + "\n")
        lifecycle_state.reconcile_state(str(root), CAP_ID)
        return root

    def _sh(self, root, command):
        return subprocess.run(["/bin/sh", "-c", command], cwd=str(root),
                              capture_output=True, text=True)

    def _health(self, root):
        result = self._sh(root, capability_health.HEALTH_CLI_COMMAND)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_the_consent_exit_printed_on_the_paused_key_records_the_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._emitted_project(tmp, _consent_entry())
            before = self._health(root)
            printed = before["paused_capability_exit"]["actions"][CAP_ID]

            # Run it EXACTLY as printed: the placeholder must refuse, because a machine
            # filling in an operator's own words would be forging consent.
            refused = self._sh(root, printed)
            self.assertEqual(refused.returncode, keep_disabled.EXIT_BAD_ARGS,
                             refused.stderr)
            self.assertIn(keep_disabled.CONFIRMATION_PLACEHOLDER, refused.stderr)

            # Then as instructed: the blank replaced with the operator's own words.
            filled = printed.replace(
                "'" + keep_disabled.CONFIRMATION_PLACEHOLDER + "'",
                "'I do not want this back. Leave it off.'")
            self.assertNotEqual(filled, printed)
            recorded = self._sh(root, filled)
            self.assertEqual(recorded.returncode, keep_disabled.EXIT_RECORDED,
                             recorded.stderr)

            after = self._health(root)
            # THE STATE MOVED: the blocking condition is gone.
            self.assertEqual(before["capability_decision"]["pending"], [CAP_ID])
            self.assertEqual(after["capability_decision"]["pending"], [])
            self.assertEqual(before["red_capabilities"], [CAP_ID])
            self.assertEqual(after["red_capabilities"], [])
            self.assertEqual(after["operator_disabled_capabilities"], [CAP_ID])
            # ...and the capability is still off, which is the point of this exit.
            self.assertEqual(after["paused_capabilities"], [CAP_ID])

    def test_the_contract_exit_printed_on_the_paused_key_clears_the_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._emitted_project(tmp, _contract_entry(), src=DIRTY_SRC)
            # Re-write the marker in the shape the UPGRADE writes: the release predicate
            # reads the causes the marker itself records, and a marker `reconcile_state`
            # re-created records none. (E1 filed that as a pre-existing concern; this
            # fixture is built the upgrade's way so the route under test is reachable.)
            import hashlib
            sha = hashlib.sha256((root / CAP_RELPATH).read_bytes()).hexdigest()
            _marker(root,
                    violations=[{"path": CAP_RELPATH, "line": 2,
                                 "kind": "sealed_kernel_import"}],
                    content_sha=sha)
            _write(root, QUEUE_REL,
                   json.dumps([_contract_entry(paused_content_sha256=sha)],
                              indent=2, sort_keys=True) + "\n")

            before = self._health(root)
            printed = before["paused_capability_exit"]["actions"][CAP_ID]
            self.assertEqual(before["paused_capabilities"], [CAP_ID])

            # The runnable half is sliced OUT OF THE PRINTED BYTES, never retyped.
            confirm = printed.split("confirm it with: ", 1)[1].strip()
            dirty = self._sh(root, confirm)
            self.assertEqual(dirty.returncode, 1, dirty.stdout)

            # "rebuild it so it routes through the sanctioned bulk path" -- the
            # assistant's half of the named repair.
            _write(root, CAP_RELPATH, CLEAN_SRC)
            clean = self._sh(root, confirm)
            self.assertEqual(clean.returncode, 0, clean.stdout)

            after = self._health(root)
            # THE STATE MOVED: the pause is gone, not merely reported differently.
            self.assertEqual(after["paused_capabilities"], [])
            self.assertEqual(after["paused_capability_exit"]["actions"], {})
            self.assertEqual(after["red_capabilities"], [])
            self.assertTrue(after["normal_status_allowed"])
            self.assertFalse((root / PAUSED_DIR_REL / f"{CAP_ID}.pause").exists())
            self.assertFalse((root / PAUSED_DIR_REL / f"{CAP_ID}.json").exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
