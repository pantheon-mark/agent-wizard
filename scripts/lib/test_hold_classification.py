"""Tests for the typed hold classifier (external_write.hold_classification).

THE PROPERTY UNDER TEST. A paused capability's hold is one of two materially different
things, and until now they shared one marker and one refusal:

  * an INTEGRITY hold -- the capability's own code carries a measurable build-time violation;
  * a CONSENT hold -- the operator's approval lapsed or was withdrawn; nothing is wrong with
    the code.

A supervised trial is a REAL LIVE WRITE that is immediately reverted. It may be admitted
through a consent hold (the operator's approval is exactly what a trial re-earns) and must
NEVER be admitted through an integrity hold (the code is measurably broken).

WHY THE KINDLESS CASE IS THE DANGEROUS ONE. Nine released bundles (v0.14.0 - v0.22.0) wrote
re-trial entries with NO ``kind`` key, and AWB-side upgrades between 2026-07-11 and
2026-07-26 wrote gate-violation entries with no ``kind`` either. So "kindless" does NOT mean
"consent". The declared field that separates them is ``writer_relpath``: every integrity
producer sets it; this family's re-trial writer has never written it in any released version.
A rule of the form "kindless implies consent" would admit a trial against measurably broken
code -- that is the defect these tests exist to prevent, and it was proposed before it was
measured.

COMPOSITION, NOT A SECOND COPY. ``lifecycle_state.is_retrial_family_entry`` declares itself
THE ONE IMPLEMENTATION of the family join and already carries the writer_relpath veto. This
module CALLS it. The one deliberate divergence is asserted below: that predicate accepts
``writer_relpath == ""`` as ours; a classifier standing in front of a live write must not,
because an empty string is malformed rather than absent, and malformed refuses.

Anti-overfit: every fixture is built at the REAL emitted relative paths inside a fresh
``tempfile.TemporaryDirectory()``; at least two distinct capability ids are exercised.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

# Single-home: import from wizard/agents/lib/external_write -- mirrors
# test_lifecycle_state.py's own convention.
_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import hold_classification as hc  # noqa: E402


class ClassifyQueueEntryTests(unittest.TestCase):
    """The per-entry join. Declared values only; never the ``reason`` text."""

    CAP = "inbox_management"

    def test_declared_consent_kind_is_consent(self):
        for kind in ("acceptance_stale", "acceptance_repudiated"):
            with self.subTest(kind=kind):
                entry = {"mechanism_id": self.CAP, "kind": kind, "status": "pending"}
                self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_CONSENT)

    def test_declared_integrity_kind_is_integrity(self):
        entry = {"mechanism_id": self.CAP, "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/upkeep/runner.py", "status": "pending"}
        self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_INTEGRITY)

    def test_KEYSTONE_kindless_WITH_writer_relpath_is_integrity_never_consent(self):
        """The defect this module exists to prevent, encoded as a test.

        An un-kinded entry carrying a writer_relpath is a pre-2026-07-26 gate-violation
        record. Reading it as a consent hold would admit a trial -- a real live write --
        against code with a measured violation.
        """
        entry = {"mechanism_id": self.CAP, "writer_relpath": "agents/upkeep/runner.py",
                 "violations": [{"path": "agents/upkeep/runner.py"}], "status": "pending"}
        self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_INTEGRITY)

    def test_kindless_without_writer_relpath_is_consent(self):
        """The real legacy shape on the live estate: the 5-key pre-kind re-trial entry."""
        entry = {"mechanism_id": self.CAP, "reason": "...", "requested_at": "2026-07-25T00:23:03Z",
                 "status": "pending", "suggested_next_step": "..."}
        self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_CONSENT)

    def test_empty_string_writer_relpath_is_UNKNOWN_not_consent(self):
        """Deliberately stricter than ``is_retrial_family_entry``, which accepts ``""``.

        An empty string is malformed, not absent. It is also invisible to the bespoke-writer
        safety set (which requires a non-empty relpath), so treating it as consent would put
        an entry no safety view can see in front of a live write.
        """
        entry = {"mechanism_id": self.CAP, "writer_relpath": "", "status": "pending"}
        self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_UNKNOWN)

    def test_unrecognised_kind_is_UNKNOWN_so_an_old_classifier_meeting_a_new_bundle_refuses(self):
        entry = {"mechanism_id": self.CAP, "kind": "some_future_kind_v9", "status": "pending"}
        self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_UNKNOWN)

    def test_unhashable_kind_does_not_raise(self):
        """A malformed ``kind`` off disk can be any JSON type. Refuse, never crash."""
        for bad in ([], {}, 7, True):
            with self.subTest(kind=bad):
                entry = {"mechanism_id": self.CAP, "kind": bad, "status": "pending"}
                self.assertEqual(hc.classify_queue_entry(entry, self.CAP), hc.HOLD_UNKNOWN)

    def test_non_dict_entry_is_UNKNOWN(self):
        for bad in (None, "x", 3, []):
            with self.subTest(entry=bad):
                self.assertEqual(hc.classify_queue_entry(bad, self.CAP), hc.HOLD_UNKNOWN)

    def test_entry_for_a_DIFFERENT_capability_is_not_this_capabilitys_hold(self):
        entry = {"mechanism_id": "estate_upkeep", "kind": "acceptance_repudiated",
                 "status": "pending"}
        self.assertIsNone(hc.classify_queue_entry(entry, self.CAP))


class TrialAdmissionTests(unittest.TestCase):
    """The aggregate verdict. Project-wide integrity is attribution-free and overrides."""

    def _project(self, tmp, entries, ack=None):
        root = Path(tmp)
        (root / "agents" / "handoffs").mkdir(parents=True, exist_ok=True)
        (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
            json.dumps(entries), encoding="utf-8")
        (root / "security").mkdir(parents=True, exist_ok=True)
        (root / "security" / "bespoke_writer_acknowledgements.json").write_text(
            json.dumps(ack or []), encoding="utf-8")
        return str(root)

    def test_consent_hold_with_no_blocking_integrity_admits_a_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, [
                {"mechanism_id": "inbox_management", "kind": "acceptance_repudiated",
                 "status": "pending"},
            ])
            v = hc.trial_admission(root, "inbox_management")
            self.assertTrue(v.admitted, v.reason)

    def test_a_BLOCKING_integrity_entry_anywhere_refuses_a_trial_for_EVERY_capability(self):
        """Attribution-free by design: the refusal keys on the PRESENCE of an
        unresolved violation, never on whose it is. Precision about ownership is
        a presentation affordance and must never be a safety input."""
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, [
                {"mechanism_id": "inbox_management", "kind": "acceptance_repudiated",
                 "status": "pending"},
                {"mechanism_id": "somebody_else", "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/other/writer.py", "status": "pending",
                 "violations": [{"path": "agents/other/writer.py", "rule": "raw_run_operation_reference"}]},
            ])
            v = hc.trial_admission(root, "inbox_management")
            self.assertFalse(v.admitted)

    def test_no_consent_hold_means_nothing_to_admit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, [])
            v = hc.trial_admission(root, "inbox_management")
            self.assertFalse(v.admitted)

    def test_an_UNKNOWN_entry_for_this_capability_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, [
                {"mechanism_id": "inbox_management", "kind": "acceptance_repudiated",
                 "status": "pending"},
                {"mechanism_id": "inbox_management", "writer_relpath": "", "status": "pending"},
            ])
            v = hc.trial_admission(root, "inbox_management")
            self.assertFalse(v.admitted)

    def test_an_UNREADABLE_queue_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agents" / "handoffs").mkdir(parents=True)
            (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
                "{not json", encoding="utf-8")
            v = hc.trial_admission(str(root), "inbox_management")
            self.assertFalse(v.admitted)

    def test_an_UNREADABLE_queue_reports_the_hold_as_UNKNOWN(self):
        """The module's own doctrine, applied to its own return value: "unrecognised
        kind, unhashable kind, non-dict entry, unreadable queue: all UNKNOWN". The
        unreadable arm reported `hold=None` instead, which is the value the
        NOTHING-IS-QUEUED arm reports -- so the two were indistinguishable to any
        caller, and one of them means "something is wrong here" while the other
        means "nothing is holding this capability at all"."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agents" / "handoffs").mkdir(parents=True)
            (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
                "{not json", encoding="utf-8")
            unreadable = hc.trial_admission(str(root), "inbox_management")
        with tempfile.TemporaryDirectory() as tmp:
            nothing = hc.trial_admission(self._project(tmp, []), "inbox_management")
        self.assertEqual(unreadable.hold, hc.HOLD_UNKNOWN)
        self.assertNotEqual(
            (unreadable.admitted, unreadable.hold), (nothing.admitted, nothing.hold),
            "a caller cannot act on a verdict that says the same thing about a "
            "broken queue and an unheld capability")


class TheREFUSALAnswerIsSeparateFromTheADMISSIONAnswerTests(unittest.TestCase):
    """TWO DECLARED ANSWERS FROM ONE PASS, and the reason is a brick this would
    otherwise have shipped.

    `admitted` answers *may a pause-exit trial run for this capability?* -- which
    requires a CONSENT hold to exist, because a pause exit is what it is for. That
    is the wrong question for an authorization gate: a brand-new capability seeking
    its FIRST acceptance has no queue entry at all, and a trial is precisely how it
    earns the proof acceptance requires. A gate keyed on `admitted` would refuse
    every first trial ever run.

    The safety question is REFUSAL-ONLY: *is anything on record forbidding a trial
    here?* An integrity hold, an unknown hold, a project-wide blocking violation or
    an unreadable state all forbid it. NOTHING QUEUED forbids nothing.

    ONE function, ONE pass, two declared answers -- not two functions, because two
    functions over one classification is "two paths that must agree", the shape of
    four of the last five defects in this family. And `reason` is never parsed to
    recover either answer; the module's own docstring forbids that.
    """

    def _project(self, tmp, entries, ack=None):
        root = Path(tmp)
        (root / "agents" / "handoffs").mkdir(parents=True, exist_ok=True)
        (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
            json.dumps(entries), encoding="utf-8")
        (root / "security").mkdir(parents=True, exist_ok=True)
        (root / "security" / "bespoke_writer_acknowledgements.json").write_text(
            json.dumps(ack or []), encoding="utf-8")
        return str(root)

    def test_NOTHING_QUEUED_forbids_nothing(self):
        """The brick, stated as a test. This capability is not admitted -- there is
        no pending approval to re-earn -- and it is NOT refused either."""
        with tempfile.TemporaryDirectory() as tmp:
            v = hc.trial_admission(self._project(tmp, []), "brand_new_capability")
        self.assertFalse(v.admitted)
        self.assertFalse(
            v.refused,
            "a capability with nothing on record against it must not be refused; "
            "gating on the admission answer would refuse every first trial")

    def test_an_INTEGRITY_hold_for_this_capability_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = hc.trial_admission(self._project(tmp, [
                {"mechanism_id": "inbox_management",
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/inbox/runner.py", "status": "pending"},
            ]), "inbox_management")
        self.assertTrue(v.refused)
        self.assertFalse(v.admitted)

    def test_an_UNKNOWN_hold_for_this_capability_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = hc.trial_admission(self._project(tmp, [
                {"mechanism_id": "inbox_management", "writer_relpath": "",
                 "status": "pending"},
            ]), "inbox_management")
        self.assertTrue(v.refused)

    def test_a_BLOCKING_violation_ANYWHERE_refuses_this_capability(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = hc.trial_admission(self._project(tmp, [
                {"mechanism_id": "somebody_else",
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/other/writer.py", "status": "pending",
                 "violations": [{"path": "agents/other/writer.py",
                                 "rule": "raw_run_operation_reference"}]},
            ]), "inbox_management")
        self.assertTrue(v.refused)

    def test_an_UNREADABLE_queue_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agents" / "handoffs").mkdir(parents=True)
            (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
                "{not json", encoding="utf-8")
            v = hc.trial_admission(str(root), "inbox_management")
        self.assertTrue(v.refused)

    def test_a_CONSENT_hold_admits_and_does_not_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = hc.trial_admission(self._project(tmp, [
                {"mechanism_id": "inbox_management",
                 "kind": "acceptance_repudiated", "status": "pending"},
            ]), "inbox_management")
        self.assertTrue(v.admitted, v.reason)
        self.assertFalse(v.refused)

    def test_a_RESOLVED_entry_is_NOT_a_hold__the_terminal_closure_needs_an_exit(self):
        """A no-exit state, found by a surviving mutation and measured rather than
        argued. `classify_queue_entry` looked at `kind` and `writer_relpath` and
        never at `status`, so an entry marked RESOLVED still read as this
        capability's integrity hold -- and the refusal it produced said *rebuild it
        first* about code the entry itself records as already repaired. Nothing
        clears it, because there is nothing left to clear.

        It is REACHABLE, not theoretical: the consult's own ruling on the
        structurally-non-live entries prescribes closing them terminally IN THE
        QUEUE with a resolved status, and the project's open-entry predicate already
        filters on `status == "pending"` -- which is only meaningful if non-pending
        entries exist. So the fix for one finding would have created a permanent
        trial refusal for any capability owning one.

        A resolved entry is therefore NOT this capability's hold -- the same answer a
        FOREIGN entry gets, because in both cases there is nothing here holding this
        capability."""
        entry = {"mechanism_id": "c", "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/c/runner.py", "status": "resolved"}
        self.assertIsNone(hc.classify_queue_entry(entry, "c"))

    def test_an_UNRECOGNISED_status_is_UNKNOWN__silence_refuses(self):
        """The other side of the same change, and it is the fail-closed direction. A
        status this build cannot read is not evidence that nothing is wrong, so it
        does not become "not a hold" -- it becomes UNKNOWN, which refuses. Bounded
        deliberately: `pending` and `resolved` are the two declared values, so a
        project written by this package's own recorders always has an exit."""
        for status in (None, "", "open", "in_progress", 3, ["pending"]):
            with self.subTest(status=status):
                entry = {"mechanism_id": "c", "kind": "acceptance_stale",
                         "status": status}
                self.assertEqual(hc.classify_queue_entry(entry, "c"), hc.HOLD_UNKNOWN)

    def test_THE_INVARIANT_admitted_and_refused_are_never_both_true(self):
        """Pinned over every shape this module can return, in BOTH directions, so a
        future arm cannot set one and forget the other."""
        shapes = {
            "nothing queued": [],
            "consent": [{"mechanism_id": "c", "kind": "acceptance_stale",
                         "status": "pending"}],
            "integrity": [{"mechanism_id": "c",
                           "kind": "external_write_gate_violation",
                           "writer_relpath": "agents/c/runner.py",
                           "status": "pending"}],
            "unknown": [{"mechanism_id": "c", "writer_relpath": "",
                         "status": "pending"}],
            "foreign only": [{"mechanism_id": "other",
                              "kind": "acceptance_stale", "status": "pending"}],
        }
        for label, entries in shapes.items():
            with self.subTest(shape=label), tempfile.TemporaryDirectory() as tmp:
                v = hc.trial_admission(self._project(tmp, entries), "c")
                self.assertFalse(v.admitted and v.refused,
                                 f"{label}: both answers cannot hold")
                if v.admitted:
                    self.assertFalse(v.refused, f"{label}: admitted implies not refused")
                if v.refused:
                    self.assertFalse(v.admitted, f"{label}: refused implies not admitted")


if __name__ == "__main__":
    unittest.main()


class TheSharedFactReducer(unittest.TestCase):
    """``capability_hold_facts`` -- ONE precedence, two consumers.

    It exists because the trial-admission policy and the hold ledger's writer both need the
    strongest class across a capability's entries, and a second copy of a precedence order is how
    two readers come to disagree about what is holding a capability.
    """

    CAP = "demo"

    def _consent(self):
        return {"mechanism_id": self.CAP, "kind": "acceptance_stale", "status": "pending"}

    def _integrity(self):
        return {"mechanism_id": self.CAP, "kind": "external_write_gate_violation",
                "status": "pending", "writer_relpath": "agents/x.py"}

    def _unreadable(self):
        return {"mechanism_id": self.CAP, "kind": "a_kind_this_build_never_heard_of",
                "status": "pending"}

    def _foreign(self):
        return {"mechanism_id": "someone_else", "kind": "acceptance_stale", "status": "pending"}

    def test_silence_is_None_and_deliberately_NOT_unknown(self):
        """'nothing is queued about this' and 'something is queued and cannot be read' are
        opposite facts. Collapsing them is a correction this module already had to make once."""
        facts = hc.capability_hold_facts([], self.CAP)
        self.assertIsNone(facts.hold_class)
        self.assertEqual(facts.evidence, ())

    def test_a_FOREIGN_entry_alone_is_silence_for_this_capability(self):
        self.assertIsNone(hc.capability_hold_facts([self._foreign()], self.CAP).hold_class)

    def test_one_consent_entry_is_consent_and_carries_its_evidence(self):
        facts = hc.capability_hold_facts([self._consent()], self.CAP)
        self.assertEqual(facts.hold_class, hc.HOLD_CONSENT)
        self.assertEqual(len(facts.evidence), 1)

    def test_INTEGRITY_OUTRANKS_CONSENT_whatever_the_queue_order(self):
        for order in ([self._consent(), self._integrity()],
                      [self._integrity(), self._consent()]):
            with self.subTest(first=order[0].get("kind")):
                self.assertEqual(hc.capability_hold_facts(order, self.CAP).hold_class,
                                 hc.HOLD_INTEGRITY,
                                 "a measured violation was outranked by a lapsed approval")

    def test_UNKNOWN_OUTRANKS_EVERYTHING_whatever_the_queue_order(self):
        for order in ([self._consent(), self._integrity(), self._unreadable()],
                      [self._unreadable(), self._consent(), self._integrity()]):
            with self.subTest(first=order[0].get("kind")):
                self.assertEqual(hc.capability_hold_facts(order, self.CAP).hold_class,
                                 hc.HOLD_UNKNOWN,
                                 "an entry this build cannot read was outranked")

    def test_the_evidence_is_only_the_entries_of_the_WINNING_class(self):
        facts = hc.capability_hold_facts([self._consent(), self._integrity()], self.CAP)
        self.assertEqual(facts.hold_class, hc.HOLD_INTEGRITY)
        self.assertEqual([e.get("kind") for e in facts.evidence],
                         ["external_write_gate_violation"])

    def test_a_NON_LIST_is_unknown_not_silence(self):
        """A queue that is not a list cannot be read, and an unreadable queue must never say
        the same thing as an empty one."""
        for bad in (None, {"a": 1}, "entries"):
            with self.subTest(bad=type(bad).__name__):
                self.assertEqual(hc.capability_hold_facts(bad, self.CAP).hold_class,
                                 hc.HOLD_UNKNOWN)

    def test_trial_admission_still_refuses_an_integrity_hold_through_the_shared_reduction(self):
        """The FENCE. trial_admission now takes its FACTS from the reducer, and its integrity
        arm must still be the thing that refuses -- the arm was kept in place on purpose."""
        import tempfile
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q = root / "agents" / "handoffs" / "pending_migrations.json"
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text(json.dumps([self._integrity()]), encoding="utf-8")
            verdict = hc.trial_admission(str(root), self.CAP)
            self.assertTrue(verdict.refused, "an integrity hold admitted a trial")
            self.assertEqual(verdict.hold, hc.HOLD_INTEGRITY)


class TheALIASAsymmetryIsAPINNEDGAPNotAFix(unittest.TestCase):
    """Two predicates answer "is this entry about this capability" differently. PINNED, NOT FIXED.

    ★ READ THIS BEFORE MAKING THE CLASSIFIER ALIAS-AWARE. This class asserts behaviour that is
    WRONG on purpose, so that correcting it is a deliberate act with a review behind it rather
    than a tidy-up. If you are here because these tests went red, that is the mechanism working:
    go and find the recorded reasoning before you keep your change.

    THE SPLIT. The reconciler's own open-migration predicate matches a queue entry whose
    ``mechanism_id`` is ANY of the capability's resolved aliases -- because a descriptor id can
    legitimately differ from the capability's module stem, and matching only the exact id was a
    defect this family already fixed once, elsewhere. The classifier in this module matches the
    EXACT canonical id and returns "not about this capability" for every alias.

    THE CONSEQUENCE, which these tests pin. A consent entry keyed on an alias makes the
    reconciler write the pause marker -- so the capability is OFF -- while the trial that would
    release it reports that no pending approval record exists, i.e. that there is nothing to do.
    A held capability whose exit says there is nothing to leave. The hold log is silent in that
    state too, because its writer returns early when the classifier finds no class.

    WHY THE OBVIOUS FIX IS NOT APPLIED HERE. Giving the classifier the same alias set WIDENS A
    GRANT: the third test below shows that asking under the alias ADMITS the trial, so an
    alias-aware classifier would make a trial runnable where today it is not. The alias set is
    currently trusted to decide a capability is HELD -- a refusing direction. Trusting it to
    decide a trial may RUN is the opposite direction and has not been reviewed. Widening an
    authorization on a value that "plausibly answers the question" is the exact shape of three
    designs already refuted in this work.

    NOT AN ``expectedFailure``, deliberately: this suite's pass condition is exactly ONE expected
    failure, whose identity is a different recorded defect. A second one would change the whole
    suite's headline signal -- and a known gap must not be recorded by damaging the instrument
    that reports gaps.
    """

    CANON = "inbox_management"
    ALIAS = "inbox"

    def _consent_entry_under_the_alias(self):
        return {"mechanism_id": self.ALIAS, "kind": "acceptance_stale", "status": "pending"}

    def _queue_root(self, entries):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        path = root / "agents/handoffs/pending_migrations.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        return root

    def test_the_reconciler_predicate_MATCHES_the_alias_and_the_classifier_does_NOT(self):
        """The split itself, with a discriminating control on the alias set."""
        from external_write import lifecycle_state as ls
        entry = self._consent_entry_under_the_alias()

        self.assertTrue(
            ls._migration_open([entry], frozenset({self.CANON, self.ALIAS})),
            "the reconciler predicate no longer matches an alias -- if this changed, the marker "
            "is no longer written and the consequence pinned below has moved")
        self.assertFalse(
            ls._migration_open([entry], frozenset({self.CANON})),
            "CONTROL: with the alias removed from the set the predicate must not match, or this "
            "test proves nothing about aliases")

        self.assertIsNone(
            hc.classify_queue_entry(entry, self.CANON),
            "the classifier became alias-aware -- see this class's docstring; this is a REVIEWED "
            "change, not a cleanup")
        self.assertEqual(
            hc.classify_queue_entry(entry, self.ALIAS), hc.HOLD_CONSENT,
            "CONTROL: the same entry must classify under its own key, or the None above is not "
            "about aliases at all")

    def test_the_held_capability_is_told_there_is_NOTHING_to_re_earn(self):
        """The operator-facing consequence: a held capability whose exit says nothing is pending."""
        root = self._queue_root([self._consent_entry_under_the_alias()])
        verdict = hc.trial_admission(str(root), self.CANON)
        self.assertFalse(verdict.admitted)
        self.assertFalse(verdict.refused,
                         "neither admitted nor refused is the pinned state; a refusal here would "
                         "be a different (and better) defect")
        self.assertIsNone(verdict.hold)
        self.assertIn("no pending approval record", verdict.reason,
                      "the sentence an operator reads while their capability is held")

    def test_asking_under_the_ALIAS_ADMITS_which_is_why_the_fix_widens_a_grant(self):
        """The measured reason the obvious fix is not applied here rather than an opinion."""
        root = self._queue_root([self._consent_entry_under_the_alias()])
        verdict = hc.trial_admission(str(root), self.ALIAS)
        self.assertTrue(verdict.admitted,
                        "if this no longer admits, the grant-widening argument in the docstring "
                        "has changed and the deferral needs re-deciding")
        self.assertEqual(verdict.hold, hc.HOLD_CONSENT)

    def test_the_HOLD_LOG_records_NOTHING_in_that_state(self):
        """The two-authorities-disagree half: the marker holds and the log is silent."""
        entry = self._consent_entry_under_the_alias()
        facts = hc.capability_hold_facts([entry], self.CANON)
        self.assertIsNone(facts.hold_class,
                          "no class means the hold-log writer returns early and records nothing")
        self.assertEqual(len(facts.evidence), 0)
