"""An operator who gave two opposite answers about one capability must be able to settle it.

The state: a keep-switched-off decision AND a request to earn approval back, both binding, with no
decision log on disk -- which is every installed project, because nothing shipped creates one. The
reader reported the conflict and printed a command; the command could not import its own package,
an unquoted ``<a|b>`` made a shell read it as a redirect and a pipe, and run correctly it refused,
because the resolver read only the log that does not exist.

Everything here drives the bytes the product PRINTS, through ``/bin/sh``, from the root of a
project laid out as an operator's is. Asserting that a command *contains* the right digests is what
the previous tests did, and it is how the defect shipped.
"""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_paused_capability_exit as _fx

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health  # noqa: E402
from external_write import capability_keep_disabled as kd  # noqa: E402
from external_write import capability_reapproval as ra  # noqa: E402
from external_write import operator_decision_log as odl  # noqa: E402

CAP = _fx.CAP_ID
WORDS_OFF = "Retire this for good, I'm building a new one"
WORDS_BACK = "Yes please, start earning it back"
WORDS_SETTLE = "Leave it off, that's my answer"


class Base(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = _fx.ThePrintedExitRunsAndMovesTheState._emitted_project(
            self, tmp.name, _fx._consent_entry())

    def sh(self, command):
        return subprocess.run(["/bin/sh", "-c", command], cwd=str(self.root),
                              capture_output=True, text=True)

    def health(self):
        done = self.sh(capability_health.HEALTH_CLI_COMMAND)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def _ref(self):
        return kd.snapshot_digest(kd.authorization_snapshot(str(self.root), CAP))

    def ask_back(self):
        done = self.sh(ra.reapproval_command(CAP, decision_ref=self._ref(),
                                             operator_confirmation=WORDS_BACK))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def leave_off(self):
        done = self.sh(kd.keep_disabled_command(CAP, decision_ref=self._ref(),
                                                operator_confirmation=WORDS_OFF))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def view(self):
        return odl.decision_for(str(self.root), CAP)

    def make_conflict(self):
        self.ask_back()
        self.leave_off()
        view = self.view()
        self.assertEqual((view.status, view.envelope_status),
                         (odl.DECISION_CONFLICT, odl.STATUS_ABSENT), "fixture premise")
        return view

    def fill(self, command, words=WORDS_SETTLE):
        blank = shlex.quote(odl.CONFIRMATION_PLACEHOLDER)
        self.assertIn(blank, command)
        return command.replace(blank, shlex.quote(words))

    def settle(self, direction):
        view = self.make_conflict()
        done = self.sh(self.fill(view.resolution_commands[direction]))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done


class HealthAgreesWithItselfDuringAConflict(Base):

    def test_an_unsettled_conflict_is_not_listed_as_decided_off(self):
        self.make_conflict()
        status = self.health()
        decided = [d["capability_id"] for d in status["capability_decision"]["decided_off"]]
        self.assertNotIn(CAP, decided)
        self.assertNotIn(CAP, status["operator_disabled_capabilities"])
        self.assertIn(CAP, status["red_capabilities"])

    def test_it_is_PENDING_and_both_relay_fields_carry_both_ways_out(self):
        view = self.make_conflict()
        status = self.health()
        self.assertEqual(status["capability_decision"]["pending"], [CAP])
        action = status["capability_decision"]["actions"][CAP]
        self.assertEqual(status["paused_capability_exit"]["actions"][CAP], action)
        self.assertEqual(set(view.resolution_commands),
                         {odl.EVENT_KEEP_DISABLED, odl.EVENT_BEGIN_REAPPROVAL})
        for command in view.resolution_commands.values():
            self.assertIn(command, action.splitlines(), "each command must be a line of its own")

    def test_it_shows_the_operator_their_own_two_answers(self):
        self.make_conflict()
        action = self.health()["capability_decision"]["actions"][CAP]
        self.assertIn(WORDS_OFF, action)
        self.assertIn(WORDS_BACK, action)


class ThePrintedCommandRuns(Base):

    def test_as_printed_it_reaches_the_command_and_refuses_only_the_blank(self):
        view = self.make_conflict()
        for printed in list(view.resolution_commands.values()) + [view.resolution_command]:
            with self.subTest(printed=printed):
                done = self.sh(printed)
                self.assertEqual(done.returncode, odl.EXIT_BAD_ARGS, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertIn("still the blank", done.stdout)
        self.assertEqual(self.view().status, odl.DECISION_CONFLICT)

    def test_choosing_OFF_settles_it_and_health_reads_operator_disabled(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        view = self.view()
        self.assertEqual(view.status, odl.DECISION_KEEP_DISABLED)
        self.assertTrue(view.is_decided_off)
        status = self.health()
        self.assertEqual(status["operator_disabled_capabilities"], [CAP])
        self.assertNotIn(CAP, status["red_capabilities"])
        self.assertEqual(status["capability_decision"]["pending"], [])
        self.assertEqual([d["capability_id"] for d in
                          status["capability_decision"]["decided_off"]], [CAP])

    def test_settling_OFF_leaves_nothing_waiting_and_says_what_is_off(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        status = self.health()
        self.assertTrue(status["normal_status_allowed"], status)
        self.assertEqual(status["settled_exceptions"]["switched_off_by_choice"], [CAP])
        self.assertIn(CAP, status["settled_exceptions"]["statement"])

    def test_choosing_BACK_records_the_request_and_switches_nothing_on(self):
        self.settle(odl.EVENT_BEGIN_REAPPROVAL)
        self.assertEqual(self.view().status, odl.DECISION_REAPPROVAL_REQUESTED)
        status = self.health()
        self.assertIn(CAP, status["paused_capabilities"])
        self.assertIn(CAP, status["red_capabilities"])

    def test_the_operators_words_and_both_source_records_are_kept(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        [record] = json.loads((self.root / odl.RESOLUTIONS_REL).read_text())
        self.assertEqual(record["operator_confirmation"], WORDS_SETTLE)
        self.assertEqual(record["keep_disabled_record"]["operator_confirmation"], WORDS_OFF)
        self.assertEqual(record["reapproval_record"]["operator_confirmation"], WORDS_BACK)


class SettlingOneConflictHidesNothingElse(Base):

    def test_it_does_NOT_create_the_log(self):
        """Both decision commands write only the older stores, which stop being read the moment
        the log exists -- so creating it here would make every later decision invisible."""
        self.settle(odl.EVENT_KEEP_DISABLED)
        self.assertFalse((self.root / odl.LOG_REL).exists())

    def test_a_LATER_change_of_mind_is_still_seen(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        path = self.root / ra.REQUESTS_REL
        records = json.loads(path.read_text())
        records[0]["requested_at"] = "2099-01-01T00:00:00Z"
        path.write_text(json.dumps(records))
        self.assertEqual(self.view().status, odl.DECISION_CONFLICT)

    def test_a_NEW_keep_off_answer_reopens_a_conflict_settled_the_other_way(self):
        """The settlement names the answers it settled. A newer one is not among them."""
        self.settle(odl.EVENT_BEGIN_REAPPROVAL)
        path = self.root / kd.DECISIONS_REL
        records = json.loads(path.read_text())
        records[0]["decided_at"] = "2099-01-01T00:00:00Z"
        path.write_text(json.dumps(records))
        self.assertEqual(self.view().status, odl.DECISION_CONFLICT)

    def test_a_lapsed_request_does_not_silently_revive_the_older_OFF_decision(self):
        self.settle(odl.EVENT_BEGIN_REAPPROVAL)
        source = self.root / _fx.CAP_RELPATH
        source.write_text(source.read_text() + "\n# edited\n")
        self.assertEqual(self.view().status, odl.DECISION_REDECISION_REQUIRED)
        status = self.health()
        self.assertEqual(status["capability_decision"]["decided_off"], [])
        self.assertEqual(status["capability_decision"]["pending"], [CAP],
                         "a decision owed again must come with a way to make it")
        leave_off = [l for l in status["capability_decision"]["actions"][CAP].splitlines()
                     if kd.KEEP_DISABLED_ENTRYPOINT_REL in l][0]
        done = self.sh(self.fill(leave_off))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.view().status, odl.DECISION_KEEP_DISABLED)


class ItRefusesRatherThanGuesses(Base):

    def _refuses(self, **over):
        view = self.make_conflict()
        args = dict(chosen_kind=odl.EVENT_KEEP_DISABLED,
                    keep_disabled_sha256=view.evidence["keep_disabled_sha256"],
                    reapproval_sha256=view.evidence["reapproval_sha256"],
                    operator_confirmation=WORDS_SETTLE)
        args.update(over)
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.resolve_conflict(str(self.root), CAP, **args)
        self.assertFalse((self.root / odl.RESOLUTIONS_REL).exists(), "a refusal wrote something")
        self.assertEqual(self.view().status, odl.DECISION_CONFLICT)

    def test_a_stale_keep_disabled_digest(self):
        self._refuses(keep_disabled_sha256="0" * 64)

    def test_a_stale_reapproval_digest(self):
        self._refuses(reapproval_sha256="0" * 64)

    def test_a_direction_that_is_not_one_of_the_two(self):
        self._refuses(chosen_kind="whichever is newer")

    def test_a_blank_confirmation(self):
        self._refuses(operator_confirmation="  ")

    def test_with_no_conflict_there_is_nothing_to_settle(self):
        self.leave_off()
        with self.assertRaises(odl.OperatorDecisionLogError):
            odl.resolve_conflict(str(self.root), CAP, chosen_kind=odl.EVENT_KEEP_DISABLED,
                                 keep_disabled_sha256="0" * 64, reapproval_sha256="0" * 64,
                                 operator_confirmation=WORDS_SETTLE)

    def test_an_unreadable_settlement_store_never_reads_as_settled(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        (self.root / odl.RESOLUTIONS_REL).write_text("{not json")
        view = self.view()
        self.assertEqual(view.status, odl.DECISION_UNREADABLE)
        self.assertTrue(view.decision_read_error)
        status = self.health()
        self.assertTrue(status["capability_decision"]["read_error"])
        self.assertEqual(status["capability_decision"]["decided_off"], [])


class AskingForItBackDoesNotTakeAwayTheOtherChoice(Base):
    """An operator who asked for a capability back was never again shown "leave it off", and the
    supervised run that getting it back needs does not exist yet -- stuck in both directions."""

    def test_leave_it_off_is_still_offered_and_is_not_called_a_waiting_question(self):
        self.ask_back()
        status = self.health()
        decision = status["capability_decision"]
        self.assertEqual(decision["pending"], [], "they have answered; nothing is being asked")
        action = decision["actions"][CAP]
        self.assertIn(WORDS_BACK, action)
        self.assertIn("not available yet", action)
        self.assertEqual(status["paused_capability_exit"]["actions"][CAP], action)
        [command] = [l for l in action.splitlines() if l.startswith("python3 ")]
        done = self.sh(self.fill(command, WORDS_OFF))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.view().status, odl.DECISION_CONFLICT,
                         "two opposite answers are confirmed once, never ordered by the machine")

    def test_the_project_still_does_not_read_as_normal(self):
        self.ask_back()
        self.assertFalse(self.health()["normal_status_allowed"])


class NothingNeedsYouIsSaidOnlyWhenItIsTrue(Base):

    def test_an_undecided_switched_off_capability_still_withholds_normal(self):
        status = self.health()
        self.assertFalse(status["normal_status_allowed"])
        self.assertEqual(status["settled_exceptions"]["statement"], "")

    def test_an_unsettled_conflict_still_withholds_normal(self):
        self.make_conflict()
        self.assertFalse(self.health()["normal_status_allowed"])

    def test_a_SECOND_capability_nobody_decided_about_still_withholds_normal(self):
        self.leave_off()
        self.assertTrue(self.health()["normal_status_allowed"], "fixture premise")
        _fx._write(self.root, "agents/capabilities/other_capability.py",
                   _fx.CLEAN_SRC.replace("demo", "other"))
        _fx._write(self.root, _fx.DESCRIPTOR_REL, json.dumps(
            _fx._descriptor() + [dict(_fx._descriptor()[0], id="other", name="Other")]))
        for suffix in (".pause", ".json"):
            _fx._write(self.root, f"{_fx.PAUSED_DIR_REL}/other{suffix}",
                       json.dumps({"canonical_id": "other", "mechanism_id": "other",
                                   "paused_op_kinds": ["other.write"]}))
        status = self.health()
        self.assertEqual(status["paused_capabilities"], [CAP, "other"], "fixture premise")
        self.assertFalse(status["normal_status_allowed"])
        self.assertEqual(status["settled_exceptions"]["statement"], "",
                         "'Nothing needs you' must not be said while something does")

    def test_a_defect_in_a_decided_off_capability_still_withholds_normal(self):
        self.leave_off()
        (self.root / _fx.CAP_RELPATH).write_text("import a_module_that_is_not_there\n")
        self.assertFalse(self.health()["normal_status_allowed"])


class ADamagedSettlementNeverRevivesTheRejectedAnswer(Base):
    """A settlement is evidence of what an operator said. One that cannot be read as such must
    refuse, never be skipped past to whatever answer still happens to bind."""

    def _lapse_the_chosen_answer(self):
        self.settle(odl.EVENT_BEGIN_REAPPROVAL)
        source = self.root / _fx.CAP_RELPATH
        source.write_text(source.read_text() + "\n# edited\n")
        self.assertEqual(self.view().status, odl.DECISION_REDECISION_REQUIRED, "fixture premise")

    def test_every_missing_or_mistyped_field_refuses(self):
        self._lapse_the_chosen_answer()
        path = self.root / odl.RESOLUTIONS_REL
        good = json.loads(path.read_text())
        damaged = [{"capability_id": CAP}, "not a record"]
        for key in good[0]:
            damaged.append({k: v for k, v in good[0].items() if k != key})
            damaged.extend(dict(good[0], **{key: wrong}) for wrong in (7, [], {}, None))
        damaged.append(dict(good[0], chosen_kind="whichever"))
        damaged.append(dict(good[0], keep_disabled_sha256="0" * 64))
        self.assertGreater(len(damaged), 20, "fixture premise")
        for bad in damaged:
            with self.subTest(bad=str(bad)[:80]):
                path.write_text(json.dumps(good + [bad]))
                self.assertEqual(self.view().status, odl.DECISION_UNREADABLE)
        self.assertTrue(self.health()["capability_decision"]["read_error"])


class AnAnswerIsAnEventNotItsWording(Base):

    def test_the_SAME_words_in_the_SAME_second_are_still_a_new_answer(self):
        frozen = lambda: "2026-12-30T00:00:00Z"  # noqa: E731
        self.addCleanup(setattr, kd, "_now_iso_z", kd._now_iso_z)
        kd._now_iso_z = frozen
        root = str(self.root)

        def ask():
            ra.begin_reapproval(root, CAP, decision_ref=self._ref(),
                                operator_confirmation=WORDS_BACK)

        def off():
            kd.keep_capability_disabled(root, CAP, decision_ref=self._ref(),
                                        operator_confirmation=WORDS_OFF)

        for again, chosen in ((ask, odl.EVENT_KEEP_DISABLED), (off, odl.EVENT_BEGIN_REAPPROVAL)):
            with self.subTest(chosen=chosen):
                ask()
                off()
                view = self.view()
                odl.resolve_conflict(
                    root, CAP, chosen_kind=chosen, operator_confirmation=WORDS_SETTLE,
                    keep_disabled_sha256=view.evidence["keep_disabled_sha256"],
                    reapproval_sha256=view.evidence["reapproval_sha256"])
                self.assertNotEqual(self.view().status, odl.DECISION_CONFLICT, "fixture premise")
                again()
                self.assertEqual(self.view().status, odl.DECISION_CONFLICT)


class OneReportNeverSaysBothThings(Base):

    def _what_the_rule_was_given(self):
        """The conditions overlap, so the result alone cannot show that each one is passed."""
        real, seen = capability_health._nothing_needs_the_operator, {}
        self.addCleanup(setattr, capability_health, "_nothing_needs_the_operator", real)

        def spy(**conditions):
            seen.update(conditions)
            return real(**conditions)

        capability_health._nothing_needs_the_operator = spy
        return seen

    def test_an_answer_recorded_WHILE_health_runs_cannot_yield_nothing_needs_you(self):
        self.leave_off()
        real = capability_health.check_capabilities_with_self_heal
        real_heal = capability_health.self_heal_and_check
        done = []

        def after(result):
            if not done:
                done.append(1)
                ra.begin_reapproval(str(self.root), CAP, decision_ref=self._ref(),
                                    operator_confirmation=WORDS_BACK)
            return result

        self.addCleanup(setattr, capability_health, "check_capabilities_with_self_heal", real)
        self.addCleanup(setattr, capability_health, "self_heal_and_check", real_heal)
        capability_health.check_capabilities_with_self_heal = lambda root: after(real(root))
        capability_health.self_heal_and_check = lambda root: after(real_heal(root))
        seen = self._what_the_rule_was_given()
        status = capability_health.overall_status(str(self.root))
        self.assertEqual((seen["decision_pending"], seen["unsettled"]), ([CAP], [CAP]))
        self.assertTrue(done, "the interleaving never happened, so this proved nothing")
        self.assertEqual(status["capability_decision"]["pending"], [CAP], "fixture premise")
        self.assertFalse(status["normal_status_allowed"])
        self.assertEqual(status["settled_exceptions"]["statement"], "")

    def test_an_unreadable_decision_record_withholds_normal(self):
        self.settle(odl.EVENT_KEEP_DISABLED)
        self.assertTrue(self.health()["normal_status_allowed"], "fixture premise")
        (self.root / odl.RESOLUTIONS_REL).write_text("{not json")
        self.assertFalse(self.health()["normal_status_allowed"])
        seen = self._what_the_rule_was_given()
        capability_health.overall_status(str(self.root))
        self.assertTrue(seen["decision_read_error"])

    def test_a_decided_off_capability_with_no_pause_record_is_named_and_withholds_normal(self):
        """The repair pass that restores the record can fail to run, e.g. while a lock is held."""
        self.leave_off()
        for marker in (self.root / _fx.PAUSED_DIR_REL).glob("demo*"):
            marker.unlink()

        def busy(*_a, **_k):
            raise RuntimeError("lock held")

        self.addCleanup(setattr, capability_health, "reconcile_project",
                        capability_health.reconcile_project)
        capability_health.reconcile_project = busy
        status = capability_health.overall_status(str(self.root))
        self.assertEqual(status["paused_capabilities"], [], "fixture premise")
        self.assertEqual(status["operator_disabled_capabilities"], [CAP], "fixture premise")
        self.assertEqual(status["settled_exceptions"]["switched_off_by_choice"], [CAP])
        self.assertFalse(status["normal_status_allowed"],
                         "decided off, and nothing on disk is holding it off")


class EachConditionWithholdsTheAllClearByItself(unittest.TestCase):
    """The conditions overlap on real data, so a whole-report test cannot tell when one is gone."""

    CONDITIONS = ("red", "unsettled", "decision_pending", "decision_read_error", "orphaned",
                  "bypass_blocking", "trial_outstanding", "suppression_outstanding")

    def test_the_rule_names_exactly_these_conditions(self):
        import inspect
        self.assertEqual(
            tuple(inspect.signature(capability_health._nothing_needs_the_operator).parameters),
            self.CONDITIONS)

    def test_none_of_them_allows_it_and_any_one_withholds_it(self):
        clear = dict.fromkeys(self.CONDITIONS)
        self.assertTrue(capability_health._nothing_needs_the_operator(**clear))
        for name in self.CONDITIONS:
            with self.subTest(name):
                self.assertFalse(capability_health._nothing_needs_the_operator(
                    **dict(clear, **{name: ["x"]})))

    def test_settled_means_decided_on_both_reads_and_held_off(self):
        unsettled = capability_health._unsettled_capabilities
        self.assertEqual(unsettled(["a"], ["a"], {"a"}), [])
        self.assertEqual(unsettled(["a"], [], {"a"}), ["a"], "red or undecided at the first read")
        self.assertEqual(unsettled(["a"], ["a"], set()), ["a"], "no longer decided at the second")
        self.assertEqual(unsettled([], ["a"], {"a"}), ["a"], "nothing on disk holds it off")


class ADecisionOwedAgainSaysWhy(Base):

    def test_a_lapsed_answer_explains_itself_and_offers_both_directions(self):
        self.settle(odl.EVENT_BEGIN_REAPPROVAL)
        source = self.root / _fx.CAP_RELPATH
        source.write_text(source.read_text() + "\n# edited\n")
        action = self.health()["capability_decision"]["actions"][CAP]
        self.assertIn("no longer applies", action)
        commands = [l for l in action.splitlines() if l.startswith("python3 ")]
        self.assertEqual(len(commands), 2)
        self.assertIn(kd.KEEP_DISABLED_ENTRYPOINT_REL, commands[0])
        self.assertIn(ra.REAPPROVAL_ENTRYPOINT_REL, commands[1])
        for command in commands:
            done = self.sh(command)
            self.assertIn("still the blank", done.stdout + done.stderr)
            self.assertNotIn("Traceback", done.stderr)


class RecordingAnAnswerSaysWhetherItSettledAnything(Base):

    def test_an_unopposed_decision_still_says_it_is_settled(self):
        self.assertIn("This is settled", self.leave_off())

    def test_keep_disabled_after_a_request_does_not_claim_to_be_settled(self):
        self.ask_back()
        said = self.leave_off()
        self.assertNotIn("This is settled", said)
        self.assertIn(odl.RESOLVE_ENTRYPOINT_REL, said)

    def test_an_answer_whose_effect_cannot_be_confirmed_does_not_claim_to_be_settled(self):
        path = self.root / odl.RESOLUTIONS_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        for said in (self.leave_off(), self.ask_back()):
            self.assertNotIn("This is settled", said)
            self.assertNotIn("nothing further for you to do", said)
            self.assertIn("could not be confirmed", said)

    def test_a_request_after_keep_disabled_does_not_claim_nothing_is_left_to_do(self):
        self.leave_off()
        said = self.ask_back()
        self.assertNotIn("nothing further for you to do", said)
        self.assertIn(odl.RESOLVE_ENTRYPOINT_REL, said)


if __name__ == "__main__":
    unittest.main()
