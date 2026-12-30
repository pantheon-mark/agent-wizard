"""TWO operator decision stores could both bind at once, and each surface answered from its own half.

THE DEFECT THIS CLOSES, located before this file existed
--------------------------------------------------------
The operator's terminal "leave it switched off" decision lives in one file with one reader; the
operator's "I want to earn it back" request lives in another file with a different reader. Neither
reader reads the other store, and neither store defines supersession over the other. So both
records can bind to one capability at the same time, and the machine reports the capability
switched off and the project running normally in one breath.

That is not hypothetical. A mechanism that released a deny marker on the strength of the
re-approval record alone was deleted from this package for exactly this reason, and its removal
note records that "both decisions could bind at once and each surface answered from its own half".
Deleting that one consumer removed the symptom. It did not make the two stores one decision.

WHAT THIS FILE PINS
-------------------
One append-only log, one reducer, one typed view, and SEVEN states -- because a readable log whose
latest direction no longer binds is a different fact from an unreadable one and from an undecided
one and from a log that does not exist yet, and falling back to an older event when the latest is
invalidated is a silent revival of a decision the operator did not re-make.

(This paragraph said SIX until the seventh state was added in the same session, which is what a
count written into prose beside a set that grows does. The states are enumerated in the module's
own docstring and nowhere else, and that is the only place a reader should count them.)

The cross-product is the point. The root cause of the false green was named in these terms: no
test exercised the cross-product of the two decision types. So the states are asserted over
{nothing recorded, off-only, re-approval-only, both}, and "both" is asserted to be a REFUSAL to
guess rather than a winner picked by array position.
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

from external_write import capability_keep_disabled as kd  # noqa: E402
from external_write import capability_reapproval as ra  # noqa: E402
from external_write import operator_decision_log as odl  # noqa: E402


CAP = "inbox_management"
OTHER = "upkeep_digest"


#: The shape the module that OWNS re-trial entries derives, spelled the way it spells it. Every
#: fixture here uses it, because a fixture of a shape the real record does not carry is how this
#: file once agreed with a validator that would have refused every real caller.
def _real_retrial_event(requested_at="2026-08-01T00:00:00Z"):
    return {"mechanism_id": CAP, "kind": "acceptance_repudiated", "requested_at": requested_at}


def _keep_disabled(cycle="cyc-1", retrial_event=None, event_id=None):
    """A requested KEEP_DISABLED transition. Binds to the retrial EVENT, per the asymmetry."""
    retrial_event = _real_retrial_event() if retrial_event is None else retrial_event
    t = {
        "kind": odl.EVENT_KEEP_DISABLED,
        "capability_id": CAP,
        "retrial_cycle_id": cycle,
        "retrial_event": retrial_event,
        "operator_confirmation": "leave it off",
    }
    if event_id:
        t["event_id"] = event_id
    return t


def _begin_reapproval(cycle="cyc-1", digest="d" * 64, event_id=None):
    """A requested BEGIN_REAPPROVAL transition. Binds to the full authorization snapshot DIGEST."""
    t = {
        "kind": odl.EVENT_BEGIN_REAPPROVAL,
        "capability_id": CAP,
        "retrial_cycle_id": cycle,
        "authorization_snapshot_sha256": digest,
        "operator_confirmation": "I want it back",
    }
    if event_id:
        t["event_id"] = event_id
    return t


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def log_path(self):
        return Path(self.root) / odl.LOG_REL

    def establish(self, initial=None):
        return odl.establish_log(self.root, initial_events=list(initial or []))

    def read_raw(self):
        return json.loads(self.log_path().read_text(encoding="utf-8"))

    def write_raw(self, obj):
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self.log_path().write_text(json.dumps(obj), encoding="utf-8")


# ---------------------------------------------------------------------------
# ESTABLISH vs APPEND -- the separation this package already had to learn once
# ---------------------------------------------------------------------------

class EstablishingIsNotAppending(Base):
    """A log must never be CREATED as a side effect of recording one decision.

    The sibling hold log shipped that defect: appending to an ABSENT log reduced to OK with a
    ``None`` head, which is exactly the head a first-time caller supplies, so the append created
    the log -- and a bootstrap that had deliberately ABORTED to avoid understating ended up with an
    understating log anyway, written by the very next statement. The same two functions exist here
    and the same refusal is asserted, because inheriting a fixed shape is not the same as being
    covered by its test.
    """

    def test_append_to_an_absent_log_REFUSES_and_writes_nothing(self):
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(self.root, transitions=[_keep_disabled()],
                              expected_capability_head_event_id=None)
        self.assertIn("establish", str(ctx.exception).lower())
        self.assertFalse(self.log_path().exists(),
                         "a refused append must leave no log on disk")

    def test_establish_refuses_once_a_log_exists_in_any_state(self):
        self.establish()
        with self.assertRaises(odl.OperatorDecisionLogError):
            self.establish()

    def test_establish_refuses_over_an_UNREADABLE_log_rather_than_destroying_it(self):
        self.write_raw("not an object at all")
        with self.assertRaises(odl.OperatorDecisionLogError):
            self.establish()

    def test_an_established_empty_log_is_OK_and_NOT_absent(self):
        """"Established and nothing decided" is a different fact from "no authority yet"."""
        self.establish()
        view = odl.reduce_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_NONE)
        self.assertTrue(view.trustworthy)


# ---------------------------------------------------------------------------
# THE CROSS-PRODUCT -- the test that did not exist, named as the root cause
# ---------------------------------------------------------------------------

class TheCrossProductOfTheTwoDecisionTypes(Base):
    """{nothing, off-only, re-approval-only, both} -- and "both" must not pick a winner."""

    def test_nothing_recorded_is_NONE(self):
        self.establish()
        self.assertEqual(odl.reduce_for(self.root, CAP).status, odl.DECISION_NONE)

    def test_off_only_is_KEEP_DISABLED(self):
        self.establish([_keep_disabled()])
        self.assertEqual(odl.reduce_for(self.root, CAP).status, odl.DECISION_KEEP_DISABLED)

    def test_reapproval_only_is_REAPPROVAL_REQUESTED(self):
        self.establish([_begin_reapproval()])
        self.assertEqual(odl.reduce_for(self.root, CAP).status,
                         odl.DECISION_REAPPROVAL_REQUESTED)

    def test_an_imported_legacy_pair_is_CONFLICT_and_names_neither_as_the_winner(self):
        self.establish([odl.legacy_conflict_event(
            capability_id=CAP,
            keep_disabled_record={"schema": "x", "capability_id": CAP},
            keep_disabled_sha256="a" * 64,
            reapproval_record={"schema": "y", "capability_id": CAP},
            reapproval_sha256="b" * 64,
        )])
        view = odl.reduce_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_CONFLICT)

    def test_a_decision_for_one_capability_does_not_leak_into_another(self):
        self.establish([_keep_disabled()])
        self.assertEqual(odl.reduce_for(self.root, OTHER).status, odl.DECISION_NONE)


# ---------------------------------------------------------------------------
# THE TRANSITION TABLE -- array order is EVENT order, never CYCLE identity
# ---------------------------------------------------------------------------

class ArrayOrderIsNotCycleIdentity(Base):
    """A later log position must not be read as "the operator changed their mind"."""

    def test_an_opposed_decision_on_the_SAME_cycle_REFUSES(self):
        self.establish([_keep_disabled(cycle="cyc-1")])
        view = odl.reduce_for(self.root, CAP)
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(
                self.root, transitions=[_begin_reapproval(cycle="cyc-1")],
                expected_capability_head_event_id=view.capability_head_event_id)
        self.assertIn("cycle", str(ctx.exception).lower())

    def test_a_GENUINELY_NEW_cycle_is_the_reset_boundary(self):
        self.establish([_keep_disabled(cycle="cyc-1")])
        view = odl.reduce_for(self.root, CAP)
        odl.append_events(
            self.root, transitions=[_begin_reapproval(cycle="cyc-2")],
            expected_capability_head_event_id=view.capability_head_event_id)
        after = odl.reduce_for(self.root, CAP)
        self.assertEqual(after.status, odl.DECISION_REAPPROVAL_REQUESTED)
        self.assertEqual(after.retrial_cycle_id, "cyc-2")

    def test_a_LEGACY_cycle_of_None_cannot_be_compared_so_an_opposed_append_REFUSES(self):
        """A legacy-derived event has no minted cycle. Silence must refuse, not permit."""
        self.establish([odl.legacy_decision_event(
            capability_id=CAP, kind=odl.EVENT_KEEP_DISABLED,
            source_record={"schema": "x"}, source_sha256="a" * 64)])
        view = odl.reduce_for(self.root, CAP)
        self.assertIsNone(view.retrial_cycle_id)
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(
                self.root, transitions=[_begin_reapproval(cycle="cyc-9")],
                expected_capability_head_event_id=view.capability_head_event_id)


# ---------------------------------------------------------------------------
# REDECISION_REQUIRED -- and it must NEVER fall back to an older event
# ---------------------------------------------------------------------------

class AnInvalidatedLatestEventNeverRevivesAnOlderOne(Base):
    """Reduce first, then validate. The dangerous direction is a silent revival."""

    def test_a_reapproval_whose_snapshot_digest_moved_is_REDECISION_REQUIRED(self):
        self.establish([_begin_reapproval(cycle="cyc-1", digest="a" * 64)])
        view = odl.reduce_for(self.root, CAP, current_snapshot_sha256="b" * 64)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)

    def test_a_keep_disabled_whose_retrial_event_moved_is_REDECISION_REQUIRED(self):
        self.establish([_keep_disabled(
            cycle="cyc-1", retrial_event=_real_retrial_event("2026-08-01T00:00:00Z"))])
        view = odl.reduce_for(
            self.root, CAP,
            current_retrial_event=_real_retrial_event("2026-08-20T00:00:00Z"))
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)

    def test_an_INVALIDATED_reapproval_does_NOT_revive_an_earlier_keep_disabled(self):
        """THE SILENT REVIVAL. The older event is in the log and must stay inert."""
        self.establish([
            _keep_disabled(cycle="cyc-1"),
            _begin_reapproval(cycle="cyc-2", digest="a" * 64),
        ])
        view = odl.reduce_for(self.root, CAP, current_snapshot_sha256="b" * 64)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)
        self.assertNotEqual(view.status, odl.DECISION_KEEP_DISABLED)

    def test_a_matching_binding_still_reduces_to_the_decision(self):
        """POSITIVE CONTROL: the invalidation checks must not refuse everything."""
        self.establish([_begin_reapproval(cycle="cyc-1", digest="a" * 64)])
        view = odl.reduce_for(self.root, CAP, current_snapshot_sha256="a" * 64)
        self.assertEqual(view.status, odl.DECISION_REAPPROVAL_REQUESTED)


# ---------------------------------------------------------------------------
# CONFLICT MUST HAVE AN EXIT, AND THE EXIT MUST BE RENDERED
# ---------------------------------------------------------------------------

class AConflictWithNoRenderedCommandDoesNotShip(Base):
    """A state with no operator-reachable exit is the one thing this family forbids outright."""

    def setUp(self):
        super().setUp()
        self.establish([odl.legacy_conflict_event(
            capability_id=CAP,
            keep_disabled_record={"schema": "x", "capability_id": CAP},
            keep_disabled_sha256="a" * 64,
            reapproval_record={"schema": "y", "capability_id": CAP},
            reapproval_sha256="b" * 64,
        )])
        self.view = odl.reduce_for(self.root, CAP)

    def test_CONFLICT_renders_a_non_empty_resolution_command(self):
        self.assertEqual(self.view.status, odl.DECISION_CONFLICT)
        self.assertTrue(self.view.resolution_command,
                        "a CONFLICT with no rendered command is a state the operator cannot leave")

    def test_the_rendered_command_carries_BOTH_legacy_digests_so_a_different_conflict_cannot_be_resolved(self):
        self.assertIn("a" * 64, self.view.resolution_command)
        self.assertIn("b" * 64, self.view.resolution_command)

    def test_resolving_with_a_MISMATCHED_digest_REFUSES(self):
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(
                self.root,
                transitions=[odl.conflict_resolution_event(
                    capability_id=CAP, chosen_kind=odl.EVENT_KEEP_DISABLED,
                    retrial_cycle_id="cyc-1",
                    keep_disabled_sha256="a" * 64,
                    reapproval_sha256="Z" * 64,
                    operator_confirmation="leave it off")],
                expected_capability_head_event_id=self.view.capability_head_event_id)

    def test_resolving_with_BOTH_matching_digests_leaves_the_chosen_direction(self):
        odl.append_events(
            self.root,
            transitions=[odl.conflict_resolution_event(
                capability_id=CAP, chosen_kind=odl.EVENT_KEEP_DISABLED,
                retrial_cycle_id="cyc-1",
                keep_disabled_sha256="a" * 64,
                reapproval_sha256="b" * 64,
                operator_confirmation="leave it off")],
            expected_capability_head_event_id=self.view.capability_head_event_id)
        self.assertEqual(odl.reduce_for(self.root, CAP).status, odl.DECISION_KEEP_DISABLED)

    def test_CONFLICT_allows_normal_status_so_one_legacy_upgrade_does_not_turn_a_project_red(self):
        self.assertTrue(self.view.normal_status_allowed)

    def test_an_ORDINARY_append_cannot_sidestep_a_standing_conflict(self):
        """Otherwise the state the operator was asked to settle vanishes without them settling it.

        THE ASSERTION NAMES THE SPECIFIC REFUSAL ON PURPOSE. Two complementary guards stand here:
        this one, which refuses any event that is not the resolution, and the digest check below,
        which refuses a resolution aimed at a different conflict. Measured in both directions:
        removing EITHER alone still refuses -- with the OTHER one's message -- and removing BOTH
        lets the append land. So an assertion that only looked for the word "conflict" passed
        against either message and could not tell which guard was doing the work.
        """
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(
                self.root, transitions=[_keep_disabled(cycle="cyc-1")],
                expected_capability_head_event_id=self.view.capability_head_event_id)
        self.assertIn("only its explicit resolution may be recorded", str(ctx.exception))

    def test_a_resolution_aimed_at_a_DIFFERENT_conflict_is_refused_by_its_own_guard(self):
        """The digest half, asserted by its own message so the two guards stay distinguishable."""
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(
                self.root,
                transitions=[odl.conflict_resolution_event(
                    capability_id=CAP, chosen_kind=odl.EVENT_KEEP_DISABLED,
                    retrial_cycle_id="cyc-1",
                    keep_disabled_sha256="Z" * 64,
                    reapproval_sha256="b" * 64,
                    operator_confirmation="leave it off")],
                expected_capability_head_event_id=self.view.capability_head_event_id)
        self.assertIn("does not match the conflict recorded", str(ctx.exception))

    def test_CONFLICT_is_not_reported_as_decided_off_because_the_decision_is_unresolved(self):
        """The capability IS off. The DECISION is not made, and reporting one would forge it."""
        self.assertFalse(self.view.is_decided_off)
        self.assertTrue(self.view.awaits_operator)


# ---------------------------------------------------------------------------
# TWO-LEVEL CAS -- one global head is the wrong operator-level check
# ---------------------------------------------------------------------------

class TheCompareAndSwapHasTwoLevels(Base):
    def test_an_unrelated_capabilitys_decision_does_NOT_invalidate_a_command_shown_for_this_one(self):
        self.establish([_keep_disabled(cycle="cyc-1")])
        mine = odl.reduce_for(self.root, CAP)
        # somebody else decides for a DIFFERENT capability, moving the LOG head only
        other = dict(_keep_disabled(cycle="oc-1"))
        other["capability_id"] = OTHER
        odl.append_events(self.root, transitions=[other],
                          expected_capability_head_event_id=None)
        # my per-capability head is unmoved, so my decision still commits
        odl.append_events(
            self.root, transitions=[_begin_reapproval(cycle="cyc-2")],
            expected_capability_head_event_id=mine.capability_head_event_id)
        self.assertEqual(odl.reduce_for(self.root, CAP).status,
                         odl.DECISION_REAPPROVAL_REQUESTED)

    def test_a_stale_per_capability_head_REFUSES(self):
        self.establish([_keep_disabled(cycle="cyc-1")])
        stale = odl.reduce_for(self.root, CAP)
        odl.append_events(
            self.root, transitions=[_begin_reapproval(cycle="cyc-2")],
            expected_capability_head_event_id=stale.capability_head_event_id)
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(
                self.root, transitions=[_keep_disabled(cycle="cyc-3")],
                expected_capability_head_event_id=stale.capability_head_event_id)

    def test_an_identical_retry_returns_the_same_ids_without_appending_a_duplicate(self):
        self.establish()
        view = odl.reduce_for(self.root, CAP)
        t = _keep_disabled(event_id="odl-fixed-1")
        first = odl.append_events(
            self.root, transitions=[t],
            expected_capability_head_event_id=view.capability_head_event_id)
        again = odl.append_events(
            self.root, transitions=[t],
            expected_capability_head_event_id=view.capability_head_event_id)
        self.assertEqual(first, again)
        self.assertEqual(len(self.read_raw()["events"]), 1)

    def test_a_reused_event_id_describing_a_DIFFERENT_transition_is_not_a_retry(self):
        self.establish()
        view = odl.reduce_for(self.root, CAP)
        odl.append_events(
            self.root, transitions=[_keep_disabled(event_id="odl-fixed-1")],
            expected_capability_head_event_id=view.capability_head_event_id)
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(
                self.root,
                transitions=[_begin_reapproval(cycle="cyc-2", event_id="odl-fixed-1")],
                expected_capability_head_event_id=view.capability_head_event_id)


# ---------------------------------------------------------------------------
# UNTRUSTWORTHY IS NOT "NOTHING DECIDED", AND THE TWO CAUSES STAY DISTINCT
# ---------------------------------------------------------------------------

class AnUntrustworthyLogRefusesAndNeverReadsAsUndecided(Base):
    def test_an_unparseable_log_is_UNREADABLE_not_NONE(self):
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self.log_path().write_text("{not json", encoding="utf-8")
        view = odl.reduce_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertFalse(view.trustworthy)

    def test_a_wrong_schema_is_MALFORMED_and_says_so_while_still_refusing(self):
        self.write_raw({"schema": "something-else", "events": []})
        view = odl.reduce_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertEqual(view.envelope_status, odl.STATUS_MALFORMED)

    def test_an_absent_log_is_NOT_ESTABLISHED_and_is_NOT_the_same_as_unreadable(self):
        """The distinction decides whether a legacy fallback is legitimate or accidental."""
        view = odl.reduce_for(self.root, CAP)
        self.assertEqual(view.envelope_status, odl.STATUS_ABSENT)
        self.assertEqual(view.status, odl.DECISION_NOT_ESTABLISHED)
        self.assertNotEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertNotEqual(view.status, odl.DECISION_NONE)
        self.assertFalse(view.trustworthy)

    def test_an_absent_log_STILL_ALLOWS_normal_status_because_every_installed_project_has_one(self):
        """A check that turns every installed project red on upgrade is the one that bricks."""
        self.assertTrue(odl.reduce_for(self.root, CAP).normal_status_allowed)

    def test_nothing_is_pending_merely_because_the_authority_is_not_established(self):
        self.assertFalse(odl.reduce_for(self.root, CAP).awaits_operator)

    def test_an_untrustworthy_log_does_NOT_allow_normal_status(self):
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self.log_path().write_text("{not json", encoding="utf-8")
        self.assertFalse(odl.reduce_for(self.root, CAP).normal_status_allowed)


# ---------------------------------------------------------------------------
# THE VALIDATION HAPPENS BEFORE THE LOCK AND NEVER COERCES
# ---------------------------------------------------------------------------

class ShapeChecksRefuseRatherThanCoerce(Base):
    def test_an_unknown_event_kind_refuses(self):
        self.establish()
        v = odl.reduce_for(self.root, CAP)
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(self.root,
                              transitions=[{"kind": "invented", "capability_id": CAP}],
                              expected_capability_head_event_id=v.capability_head_event_id)

    def test_a_blank_capability_id_refuses(self):
        self.establish()
        v = odl.reduce_for(self.root, CAP)
        t = _keep_disabled()
        t["capability_id"] = "   "
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(self.root, transitions=[t],
                              expected_capability_head_event_id=v.capability_head_event_id)

    def test_an_empty_batch_refuses_rather_than_quietly_succeeding(self):
        self.establish()
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(self.root, transitions=[],
                              expected_capability_head_event_id=None)

    def test_a_batch_spanning_TWO_capabilities_refuses_because_one_head_cannot_check_both(self):
        """The compare-and-swap is per capability, so a mixed batch has no single head."""
        self.establish()
        other = dict(_keep_disabled(cycle="oc-1"))
        other["capability_id"] = OTHER
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(self.root, transitions=[_keep_disabled(), other],
                              expected_capability_head_event_id=None)
        self.assertIn("one capability", str(ctx.exception).lower())

    def test_a_live_decision_without_a_minted_cycle_id_refuses(self):
        """A decision that cannot be tied to a cycle cannot be compared with the one before it."""
        self.establish()
        t = _keep_disabled()
        del t["retrial_cycle_id"]
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(self.root, transitions=[t],
                              expected_capability_head_event_id=None)
        self.assertIn("cycle", str(ctx.exception).lower())

    def test_a_keep_disabled_without_its_retrial_event_refuses(self):
        """The asymmetry is load-bearing: this act binds to the retrial event."""
        self.establish()
        v = odl.reduce_for(self.root, CAP)
        t = _keep_disabled()
        del t["retrial_event"]
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(self.root, transitions=[t],
                              expected_capability_head_event_id=v.capability_head_event_id)

    def test_a_reapproval_without_its_snapshot_digest_refuses(self):
        """The other half of the asymmetry: this act binds to the whole snapshot."""
        self.establish()
        v = odl.reduce_for(self.root, CAP)
        t = _begin_reapproval()
        del t["authorization_snapshot_sha256"]
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.append_events(self.root, transitions=[t],
                              expected_capability_head_event_id=v.capability_head_event_id)


# ---------------------------------------------------------------------------
# THE LEGACY IMPORT IS ONE UNORDERED FACT, NEVER TWO ORDERED EVENTS
# ---------------------------------------------------------------------------

class TheLegacyImportFabricatesNoPrecedence(Base):
    def test_the_conflict_event_carries_both_source_records_and_both_digests(self):
        ev = odl.legacy_conflict_event(
            capability_id=CAP,
            keep_disabled_record={"schema": "x", "n": 1},
            keep_disabled_sha256="a" * 64,
            reapproval_record={"schema": "y", "n": 2},
            reapproval_sha256="b" * 64,
        )
        self.assertEqual(ev["kind"], odl.EVENT_LEGACY_CONFLICT_DETECTED)
        self.assertEqual(ev["keep_disabled_record"], {"schema": "x", "n": 1})
        self.assertEqual(ev["reapproval_record"], {"schema": "y", "n": 2})
        self.assertEqual(ev["keep_disabled_sha256"], "a" * 64)
        self.assertEqual(ev["reapproval_sha256"], "b" * 64)

    def test_the_conflict_event_carries_NO_decision_field_at_all(self):
        """It is a fact about the evidence, not a decision the operator never made."""
        ev = odl.legacy_conflict_event(
            capability_id=CAP,
            keep_disabled_record={}, keep_disabled_sha256="a" * 64,
            reapproval_record={}, reapproval_sha256="b" * 64)
        for forbidden in ("decision", "winner", "effective_kind", "chosen_kind"):
            self.assertNotIn(forbidden, ev)

    def test_a_legacy_single_store_import_carries_its_source_digest_and_no_cycle(self):
        ev = odl.legacy_decision_event(
            capability_id=CAP, kind=odl.EVENT_BEGIN_REAPPROVAL,
            source_record={"schema": "y"}, source_sha256="c" * 64)
        self.assertEqual(ev["source_sha256"], "c" * 64)
        self.assertIsNone(ev["retrial_cycle_id"])



# ---------------------------------------------------------------------------
# THE ONE READER: the log when established, a READ-ONLY projection when not
# ---------------------------------------------------------------------------

class TheProjectionAnswersUntilTheLogIsEstablished(Base):
    """Every installed project has no log, so without this the one reader answers
    NOT_ESTABLISHED forever and no consumer could use it."""

    def test_with_no_stores_at_all_the_projection_is_NONE_not_an_error(self):
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_NONE)
        self.assertEqual(view.source, odl.SOURCE_LEGACY)
        self.assertTrue(view.normal_status_allowed)

    def test_an_UNREADABLE_legacy_store_refuses_at_the_DECISION_and_reports_it_SCOPED(self):
        """A store that EXISTS and cannot be read is a different fact from an absent log, and the
        envelope alone cannot express it -- the log is legitimately absent here.

        ★ RETARGETED, NOT WEAKENED, AND THE REASON IS MEASURED ELSEWHERE. This test first
        asserted that an unreadable legacy store withholds PROJECT-WIDE normal status. The health
        surface that will consume this view carries a correction in its own docstring saying that
        exact shape already turned an unrelated, perfectly healthy capability RED, because a
        one-file value was OR'd into every record -- and that a fail-closed check whose input set
        is one file must not be able to brick a whole project's health read. So the fact is
        reported on a SCOPED field, the decision itself still REFUSES, and the project-wide
        question is left to the conjuncts that can actually answer it."""
        p = Path(self.root) / kd.DECISIONS_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertEqual(view.source, odl.SOURCE_LEGACY)
        self.assertTrue(view.source_unreadable)
        self.assertTrue(view.decision_read_error,
                        "the unreadability must be reported on the scoped field")
        self.assertTrue(view.normal_status_allowed,
                        "one unreadable file must not withhold the whole project's status")
        self.assertEqual(view.envelope_status, odl.STATUS_ABSENT)

    def test_a_broken_LOG_does_still_withhold_normal_status(self):
        """POSITIVE CONTROL on the re-scoping: the project-wide withholding is not deleted, it is
        confined to the object whose scope actually is the project -- this log itself."""
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self.log_path().write_text("{not json", encoding="utf-8")
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertEqual(view.source, odl.SOURCE_LOG)
        self.assertFalse(view.normal_status_allowed)
        self.assertTrue(view.decision_read_error)

    def test_an_UNREADABLE_reapproval_store_refuses_too(self):
        p = Path(self.root) / ra.REQUESTS_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertTrue(view.source_unreadable)

    def test_the_LOG_wins_the_moment_it_is_established(self):
        """A projection must never override an established authority."""
        self.establish([_keep_disabled()])
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.source, odl.SOURCE_LOG)
        self.assertEqual(view.status, odl.DECISION_KEEP_DISABLED)


class TheProjectionComposesTheTwoBoundReadersWithoutRederivingBinding(Base):
    """The two readers' BINDING is their own tested contract. What is asserted here is the
    COMPOSITION -- which is the thing that did not exist, and the reason both records could bind
    at once with neither surface able to see the other."""

    def _patch(self, settled, requests):
        self._orig = (kd.settled_capability_decisions, ra.reapproval_requests)

        def restore():
            kd.settled_capability_decisions, ra.reapproval_requests = self._orig
        self.addCleanup(restore)
        kd.settled_capability_decisions = lambda root: dict(settled)
        ra.reapproval_requests = lambda root: dict(requests)

    def test_keep_disabled_only(self):
        self._patch({CAP: {"schema": "kd", "capability_id": CAP}}, {})
        self.assertEqual(odl.decision_for(self.root, CAP).status, odl.DECISION_KEEP_DISABLED)

    def test_reapproval_only(self):
        self._patch({}, {CAP: {"schema": "ra", "capability_id": CAP}})
        self.assertEqual(odl.decision_for(self.root, CAP).status,
                         odl.DECISION_REAPPROVAL_REQUESTED)

    def test_BOTH_binding_is_CONFLICT_and_neither_is_named_the_winner(self):
        """★ THE DEFECT, REPRODUCED THROUGH THE ONE READER. Before this, one surface read the
        left store and another read the right one, and the machine could report a capability
        switched off and the project running normally in one breath."""
        self._patch({CAP: {"schema": "kd", "capability_id": CAP}},
                    {CAP: {"schema": "ra", "capability_id": CAP}})
        view = odl.decision_for(self.root, CAP)
        self.assertEqual(view.status, odl.DECISION_CONFLICT)
        self.assertNotEqual(view.status, odl.DECISION_KEEP_DISABLED)
        self.assertNotEqual(view.status, odl.DECISION_REAPPROVAL_REQUESTED)

    def test_the_projected_CONFLICT_also_renders_its_exit(self):
        """A CONFLICT with no rendered command does not ship -- on EITHER path."""
        self._patch({CAP: {"schema": "kd", "capability_id": CAP}},
                    {CAP: {"schema": "ra", "capability_id": CAP}})
        view = odl.decision_for(self.root, CAP)
        self.assertTrue(view.resolution_command)
        self.assertIn(view.evidence["keep_disabled_sha256"], view.resolution_command)
        self.assertIn(view.evidence["reapproval_sha256"], view.resolution_command)

    def test_the_two_projected_digests_DIFFER_so_the_exit_binds_to_two_real_records(self):
        """A control: if both digests came out equal the rendered command would bind to nothing
        distinguishable, and a mismatch check against it would be vacuous."""
        self._patch({CAP: {"schema": "kd", "capability_id": CAP}},
                    {CAP: {"schema": "ra", "capability_id": CAP}})
        view = odl.decision_for(self.root, CAP)
        self.assertNotEqual(view.evidence["keep_disabled_sha256"],
                            view.evidence["reapproval_sha256"])

    def test_a_decision_for_ANOTHER_capability_does_not_project_onto_this_one(self):
        self._patch({OTHER: {"schema": "kd", "capability_id": OTHER}}, {})
        self.assertEqual(odl.decision_for(self.root, CAP).status, odl.DECISION_NONE)



# ---------------------------------------------------------------------------
# THE BOUND VALUE'S SHAPE IS THE REAL RECORD'S SHAPE, NOT A FIXTURE'S
# ---------------------------------------------------------------------------

class TheRetrialEventIsTheSHAPETheRealRecordCarries(Base):
    """A keep-disabled decision binds to the re-trial EVENT, and that event is a MAPPING.

    ★ THIS CLASS EXISTS BECAUSE THE FIRST VERSION OF THIS MODULE REQUIRED A STRING, and every
    fixture in this file supplied one, so the pair was consistent and wrong together. The
    governing surface is not the fixture: the module that owns re-trial entries derives the
    event as ``{mechanism_id, kind, requested_at}``, its record stores that mapping under
    exactly this key, and its own reader type-checks it with ``isinstance(..., dict)``. A
    validator demanding a string would have refused every real caller -- the mechanism would
    have been unusable at the only call site that matters, with a green suite.
    """

    def _real_shaped_event(self, requested_at="2026-08-01T00:00:00Z"):
        """The shape the owning module derives, spelled the way it spells it."""
        return {"mechanism_id": CAP, "kind": "acceptance_repudiated",
                "requested_at": requested_at}

    def test_a_keep_disabled_decision_ACCEPTS_the_real_mapping_shaped_event(self):
        self.establish()
        t = _keep_disabled()
        t["retrial_event"] = self._real_shaped_event()
        odl.append_events(self.root, transitions=[t],
                          expected_capability_head_event_id=None)
        self.assertEqual(odl.reduce_for(self.root, CAP).status, odl.DECISION_KEEP_DISABLED)

    def test_the_binding_check_compares_MAPPINGS_and_a_moved_event_invalidates(self):
        t = _keep_disabled()
        t["retrial_event"] = self._real_shaped_event("2026-08-01T00:00:00Z")
        self.establish([t])
        moved = self._real_shaped_event("2026-08-20T00:00:00Z")
        view = odl.reduce_for(self.root, CAP, current_retrial_event=moved)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)

    def test_an_UNCHANGED_mapping_still_binds(self):
        """POSITIVE CONTROL: the mapping comparison must not invalidate everything."""
        same = self._real_shaped_event()
        t = _keep_disabled()
        t["retrial_event"] = same
        self.establish([t])
        view = odl.reduce_for(self.root, CAP, current_retrial_event=dict(same))
        self.assertEqual(view.status, odl.DECISION_KEEP_DISABLED)

    def test_a_retrial_event_that_is_NOT_a_mapping_is_refused(self):
        """A string was what this module used to demand. It is now refused, because a string
        cannot be the event the owning module derives and accepting one would record a decision
        bound to something that does not exist."""
        self.establish()
        t = _keep_disabled()
        t["retrial_event"] = "withdrawn-2026-08-01"
        with self.assertRaises(odl.OperatorDecisionLogError) as ctx:
            odl.append_events(self.root, transitions=[t],
                              expected_capability_head_event_id=None)
        self.assertIn("re-trial event", str(ctx.exception).lower())



# ---------------------------------------------------------------------------
# "NOT ASKED" AND "ASKED AND UNANSWERABLE" MUST NOT BOTH BE None
# ---------------------------------------------------------------------------

class AnIMPORTEDDecisionKeepsWhatItWasBoundTo(Base):
    """An import wraps the original record, and the reducer looked for the binding beside the
    wrapper. It found none, read that as "nothing to check", and the decision could never lapse
    however far the code or the queue moved under it."""

    EVENT = {"mechanism_id": CAP, "kind": None, "requested_at": "2026-08-01T00:00:00Z"}

    def _records(self):
        return ({"retrial_event": dict(self.EVENT), "operator_confirmation": "off"},
                {"authorization_snapshot_sha256": "a" * 64, "operator_confirmation": "back"})

    def _import(self, kind):
        off, back = self._records()
        self.establish([odl.legacy_decision_event(
            capability_id=CAP, kind=kind, source_sha256="c" * 64,
            source_record=off if kind == odl.EVENT_KEEP_DISABLED else back)])

    def _resolve(self, kind):
        off, back = self._records()
        self.establish([
            odl.legacy_conflict_event(
                capability_id=CAP, keep_disabled_record=off, keep_disabled_sha256="d" * 64,
                reapproval_record=back, reapproval_sha256="e" * 64),
            odl.conflict_resolution_event(
                capability_id=CAP, chosen_kind=kind, retrial_cycle_id="cyc-1",
                keep_disabled_sha256="d" * 64, reapproval_sha256="e" * 64,
                operator_confirmation="mine")])

    def _status(self, digest="a" * 64, event=None):
        return odl.reduce_for(self.root, CAP, current_snapshot_sha256=digest,
                              current_retrial_event=event or dict(self.EVENT)).status

    def test_an_unmoved_binding_still_binds_and_a_moved_one_lapses(self):
        moved = dict(self.EVENT, requested_at="2026-09-09T00:00:00Z")
        for record in (self._import, self._resolve):
            for kind, status, change in (
                    (odl.EVENT_KEEP_DISABLED, odl.DECISION_KEEP_DISABLED, {"event": moved}),
                    (odl.EVENT_BEGIN_REAPPROVAL, odl.DECISION_REAPPROVAL_REQUESTED,
                     {"digest": "b" * 64})):
                with self.subTest(record=record.__name__, kind=kind):
                    if self.log_path().exists():
                        self.log_path().unlink()
                    record(kind)
                    self.assertEqual(self._status(), status)
                    self.assertEqual(self._status(**change), odl.DECISION_REDECISION_REQUIRED)

    def test_an_import_with_NO_recorded_binding_does_not_bind_when_one_is_asked_for(self):
        self.establish([odl.legacy_decision_event(
            capability_id=CAP, kind=odl.EVENT_BEGIN_REAPPROVAL,
            source_record={"operator_confirmation": "back"}, source_sha256="c" * 64)])
        self.assertEqual(self._status(), odl.DECISION_REDECISION_REQUIRED)


class AnUNESTABLISHABLEBindingDoesNotBind(Base):
    """The conservative direction, taken from what the legacy readers already do.

    When the current value a decision binds to cannot be computed at all -- an unreadable queue,
    a capability module that is gone -- the legacy reader RAISES or reads it as "does not bind",
    so the decision drops out and the operator is asked again. ``None`` already means "not
    supplied, do not check", which is the OPPOSITE disposition, so a second meaning on the same
    value would make the safe case and the unsafe case indistinguishable. A typed sentinel keeps
    them apart.
    """

    def test_an_unestablishable_snapshot_makes_a_reapproval_stop_binding(self):
        """★ THE REASON IS ASSERTED, NOT JUST THE STATUS, and that is a measured correction.

        A mutation removing the sentinel branch left this test GREEN, because the ordinary
        inequality check below it also refuses -- a sentinel compares unequal to any digest, so
        it lands in the "the value moved" branch by accident. Two guards, one outcome, and the
        status alone cannot tell which one answered. The sentinel branch says something the
        other cannot: the value cannot be established AT ALL, which is a different thing to tell
        an operator than "it changed". Asserting the reason is what makes its own contribution
        falsifiable."""
        self.establish([_begin_reapproval(cycle="cyc-1", digest="a" * 64)])
        view = odl.reduce_for(self.root, CAP, current_snapshot_sha256=odl.UNAVAILABLE)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)
        self.assertIn("cannot be established at all", view.reason)

    def test_an_unestablishable_retrial_event_makes_a_keep_disabled_stop_binding(self):
        """The other half, asserted the same way and for the same reason."""
        self.establish([_keep_disabled(cycle="cyc-1")])
        view = odl.reduce_for(self.root, CAP, current_retrial_event=odl.UNAVAILABLE)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)
        self.assertIn("cannot be established at all", view.reason)

    def test_a_value_that_MOVED_says_so_instead__the_two_refusals_are_distinguishable(self):
        """POSITIVE CONTROL on the assertion above: the ordinary invalidation must NOT claim the
        value was unestablishable, or the two guards would be indistinguishable in the other
        direction too."""
        self.establish([_begin_reapproval(cycle="cyc-1", digest="a" * 64)])
        view = odl.reduce_for(self.root, CAP, current_snapshot_sha256="b" * 64)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)
        self.assertNotIn("cannot be established at all", view.reason)
        self.assertIn("has changed", view.reason)

    def test_NOT_SUPPLIED_still_means_do_not_check(self):
        """POSITIVE CONTROL: the sentinel must not collapse into None's meaning."""
        self.establish([_keep_disabled(cycle="cyc-1")])
        self.assertEqual(odl.reduce_for(self.root, CAP).status, odl.DECISION_KEEP_DISABLED)
        self.assertIsNot(odl.UNAVAILABLE, None)


# ---------------------------------------------------------------------------
# ONE PROJECT-WIDE EVALUATION, PROJECTED MANY WAYS
# ---------------------------------------------------------------------------

class OneEvaluationProjectedManyWays(Base):
    """The three consuming questions are answered from ONE evaluation, so they cannot disagree.

    The candidate population is derived, never enumerated by hand: from the log's own events when
    it is established, and from the two legacy readers' BOUND output when it is not. A capability
    present in neither source has no decision to report, which is why it is absent rather than
    listed as undecided."""

    def _queue_a_matching_retrial_entry(self, requested_at="2026-08-01T00:00:00Z"):
        """A re-trial queue entry of the family the owning module's own predicate accepts.

        Built with a ``kind`` and NO ``writer_relpath``, which is what that predicate declares a
        canonical-capability entry of this family to be -- taken from its contract rather than
        guessed from a shape."""
        q = Path(self.root) / "agents" / "handoffs" / "pending_migrations.json"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text(json.dumps([{
            "mechanism_id": CAP, "kind": "acceptance_repudiated",
            "requested_at": requested_at,
        }]), encoding="utf-8")

    def test_the_decided_off_set_is_what_the_membership_question_needs(self):
        self._queue_a_matching_retrial_entry()
        self.establish([_keep_disabled()])
        p = odl.project_decisions(self.root)
        self.assertEqual(p.decided_off_ids, frozenset({CAP}))
        self.assertFalse(p.read_error)

    def test_a_decision_with_NO_queue_entry_does_NOT_count_as_decided_off(self):
        """★ THE SAME DISPOSITION THE LEGACY READER ALREADY TAKES, and it is why the sentinel
        exists. That reader requires a CURRENT entry and drops the record when there is none, so
        a decision whose entry has gone cannot be shown to still bind. Reporting it as settled
        would present consent whose subject no longer exists."""
        self.establish([_keep_disabled()])
        p = odl.project_decisions(self.root)
        self.assertNotIn(CAP, p.decided_off_ids)
        self.assertEqual(p.views[CAP].status, odl.DECISION_REDECISION_REQUIRED)

    def test_a_decision_whose_queue_entry_MOVED_does_not_count_either(self):
        """POSITIVE CONTROL against the test above: an entry that EXISTS but names a different
        event is a different refusal from an entry that is absent, and both must refuse."""
        self._queue_a_matching_retrial_entry("2026-08-20T00:00:00Z")
        self.establish([_keep_disabled()])
        p = odl.project_decisions(self.root)
        self.assertNotIn(CAP, p.decided_off_ids)
        self.assertEqual(p.views[CAP].status, odl.DECISION_REDECISION_REQUIRED)

    def test_a_CONFLICT_is_NOT_in_the_decided_off_set_and_IS_awaiting_the_operator(self):
        """★ THE BEHAVIOUR CHANGE, AND IT IS THE CONSERVATIVE DIRECTION. Two records binding at
        once used to read as a clean settled-off, which suppressed the pending-migration notice.
        It now reads as an unresolved decision, so the notice comes back."""
        self.establish([odl.legacy_conflict_event(
            capability_id=CAP,
            keep_disabled_record={}, keep_disabled_sha256="a" * 64,
            reapproval_record={}, reapproval_sha256="b" * 64)])
        p = odl.project_decisions(self.root)
        self.assertNotIn(CAP, p.decided_off_ids)
        self.assertIn(CAP, p.awaiting_operator_ids)

    def test_the_candidate_population_comes_from_the_LOGs_own_events(self):
        t = dict(_keep_disabled())
        t["capability_id"] = OTHER
        self.establish([_keep_disabled(), t])
        p = odl.project_decisions(self.root)
        self.assertEqual(set(p.views), {CAP, OTHER})

    def test_an_UNREADABLE_log_reports_read_error_and_enumerates_NOTHING(self):
        """It must never read as "nothing decided" -- that is the direction that hides a
        decision the operator owes."""
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self.log_path().write_text("{not json", encoding="utf-8")
        p = odl.project_decisions(self.root)
        self.assertTrue(p.read_error)
        self.assertEqual(p.decided_off_ids, frozenset())
        self.assertEqual(p.views, {})
        self.assertFalse(p.normal_status_allowed)

    def test_with_no_log_the_population_comes_from_the_two_LEGACY_readers(self):
        orig = (kd.settled_capability_decisions, ra.reapproval_requests)

        def restore():
            kd.settled_capability_decisions, ra.reapproval_requests = orig
        self.addCleanup(restore)
        kd.settled_capability_decisions = lambda root: {CAP: {"schema": "kd"}}
        ra.reapproval_requests = lambda root: {OTHER: {"schema": "ra"}}
        p = odl.project_decisions(self.root)
        self.assertEqual(set(p.views), {CAP, OTHER})
        self.assertEqual(p.decided_off_ids, frozenset({CAP}))
        self.assertEqual(p.source, odl.SOURCE_LEGACY)

    def test_an_empty_project_enumerates_nothing_without_erroring(self):
        p = odl.project_decisions(self.root)
        self.assertEqual(p.views, {})
        self.assertFalse(p.read_error)
        self.assertTrue(p.normal_status_allowed)


if __name__ == "__main__":
    unittest.main()
