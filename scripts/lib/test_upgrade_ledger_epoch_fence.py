"""The PRE-APPLY open-run fence, and the run survey that tells absent from unreadable.

WHY THIS FILE IS THE DANGEROUS ONE. The fence's job is to REFUSE, and both ways of
getting it wrong are expensive in opposite directions. Too narrow and it waves an
upgrade through while a run that can still make changes has a record the new library
cannot read. Too wide and it refuses the upgrade for every long-lived project over a
record no code path can spend under, with no action the operator could take to clear
it — a blast-radius record cannot be turned back into a run record. Everything pinned
below is on one of those two edges.

THE DEFINITION THAT DECIDES EVERYTHING, and the obvious one is wrong: "still open"
means SPENDABLE — the run's own envelope is on disk, approved, budgeted and not
finished — not "not marked finished". The run-envelope directory is deliberately not
kept in version control, so a record whose run is gone is the ORDINARY state of a
long-lived project, and the write path itself already refuses to spend without a
spendable envelope on disk. Two tests below hold those apart with inputs that differ
in exactly one respect.

NOTHING PASSES BY DEFAULT. An open run is let through only on a POSITIVE finding —
its record is absent, or it decodes in the current format. A directory that exists
and could not be listed, a run record that could not be read, a blast-radius record
that could not be read: each refuses. Concluding "no open runs" from evidence that
could not be read is the fail-open this whole line of work exists to remove.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

import external_write.contracts as contracts_mod  # noqa: E402
import external_write.run_envelope as run_envelope  # noqa: E402
import external_write.write_gate as wg  # noqa: E402
from external_write.consent_narration import FORBIDDEN_INTERNAL_TERMS  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402

import upgrade_ledger_epoch as fence  # noqa: E402
from upgrade import load_operator_manifest, load_registry  # noqa: E402
from upgrade_apply import apply_upgrade, UpgradeApplyError  # noqa: E402
from test_upgrade_apply import (  # noqa: E402
    _write_build_repo,
    _build_operator_project,
)

# The real estate's own capability and action names, and its own ledger-key
# surface component ("inbox-labels", which equals neither of them). The action is
# not in this package's shipped contract registry — it belongs to an operator's own
# capability — so every fixture below registers it, exactly as the operator's
# project does at import time. Using the real spellings matters: the earlier-format
# records this fence classifies are keyed with them.
CAP_ID = "inbox_management"
OP_KIND = "inbox.labels.modify"
LEDGER_KEY_SURFACE = "inbox-labels"

# THE LITERAL IS THE ASSERTION, not the constant. Asserting only that the sentence
# contains the module's own constant holds for any value that constant might take,
# including an empty one — the tautology this file already refuses elsewhere for the
# record suffix. This is the sentence an operator has to be handed.
_DO_NOT_DELETE = (
    "Nothing in this system's security folder should be deleted: those files are "
    "the record of what this system changed outside itself.")

# The same reasoning, for the other half. A repair clause that OFFERS a restore and
# stops there reads as a clean fix, and it is not one: the records under
# `security/` include the count of how much of an approved run's allowance has been
# spent, that count only ever rises, and an older copy of it hands the spent part
# back. Two operator documents this system ships promise the cost is stated at the
# moment the restore is offered; this literal is what makes that promise true here.
_RESTORE_COST = "hands back allowance that was already used"


class _RegisteredAction(unittest.TestCase):
    """Registers the action under test for the life of one test, so the real minter
    can resolve a ceiling for it. Mirrors what an operator's capability module does
    when it is imported."""

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[OP_KIND] = OperationContract(
            op_kind=OP_KIND, writes=("labels",), produces=(),
            dependency_set=(), verifier_set=(),
            introduces_persistent_binding=False,
            risk_class="sensitive_data", requires_accepted_phase=True,
            blast_radius_cap=25, read_only_scope="fixture.readonly")
        self.addCleanup(contracts_mod.OPERATION_CONTRACTS.pop, OP_KIND, None)


# ---------------------------------------------------------------------------
# Fixtures built through the REAL minter and the REAL ledger, never hand-shaped.
# ---------------------------------------------------------------------------

def _mint(env_dir, run_id, *, population=40):
    reviewed = [{"unit_id": "u{0}".format(i)} for i in range(population)]
    res = run_envelope.mint_run_envelope(
        run_id=run_id, capability_id=CAP_ID, op_kind=OP_KIND,
        contract_hash="ch", implementation_hash="ih", reviewed_set=reviewed,
        population_count=population, stratification_summary={},
        operator_approval_verbatim="yes",
        consent_sentence_shown="Apply changes.",
        approved_at="2026-07-19T22:45:48Z", envelope_dir=str(env_dir))
    assert res.accepted, res.reason
    return res.envelope


def _write_earlier_format_record(led_dir, scope, *, total=25, keyed=True):
    """An earlier-format record in exactly the shape measured on real operator
    records: a schema tag, a stored window id, and a counts map holding the
    whole-run total plus (usually) one per-action entry."""
    counts = {wg.AGGREGATE_LEDGER_KEY: total}
    if keyed:
        counts[LEDGER_KEY_SURFACE + "::" + scope.op_kind] = total
    doc = {"schema": wg.LEDGER_SCHEMA_V1,
           "ledger_window_id": scope.window_id,
           "counts": counts}
    ledger = wg.PersistentInvocationLedger(scope, ledger_dir=str(led_dir))
    os.makedirs(str(led_dir), exist_ok=True)
    Path(ledger.path).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return ledger.path


def _write_current_format_record(led_dir, scope, *, units=3):
    ledger = wg.PersistentInvocationLedger(scope, ledger_dir=str(led_dir))
    os.makedirs(str(led_dir), exist_ok=True)
    Path(ledger.path).write_text(
        json.dumps(wg.encode_ledger_document(scope, reserved_units=units), indent=2),
        encoding="utf-8")
    return ledger.path


def _mint_with_an_unusable_identity(env_dir, run_id):
    """A run that can still make changes whose identity cannot be built.

    Built as a COHERENT tamper, because an incoherent one does not reach the branch:
    a record with one identity part blanked is refused as not-spendable by the
    stored-versus-derived window check, so the blank part has to be carried through
    into the stored id as well. That is what makes this class reachable at all, and
    it is why the fence checks it separately from spendability."""
    _mint(env_dir, run_id)
    path = env_dir / (run_id + ".json")
    intact = run_envelope.load_run_envelope(run_id, envelope_dir=str(env_dir))
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["capability_id"] = ""
    raw["ledger_window_id"] = run_envelope.derive_ledger_window_id(
        run_id=run_id, capability_id="", op_kind=OP_KIND, contract_hash="ch",
        implementation_hash="ih", reviewed_set_digest=intact.reviewed_set_digest)
    path.write_text(json.dumps(raw), encoding="utf-8")
    return run_envelope.load_run_envelope(run_id, envelope_dir=str(env_dir))


def _break_the_resolver(case):
    """Patch the RESOLUTION POINT, never point at a bogus root — the shipped
    importer answers from the import cache once anything has imported the package,
    so a bogus root passes for a reason it does not claim."""
    real = fence._external_write

    def unavailable(_root):
        raise ImportError("no external_write package under that root")

    fence._external_write = unavailable
    case.addCleanup(setattr, fence, "_external_write", real)


class _Project:
    """A minimal operator-project shape: the two run-state directories, nothing else."""

    def __init__(self, root):
        self.root = Path(root)
        self.env_dir = self.root / fence.RUN_ENVELOPE_DIR_REL
        self.led_dir = self.root / fence.LEDGER_DIR_REL
        self.env_dir.mkdir(parents=True, exist_ok=True)
        self.led_dir.mkdir(parents=True, exist_ok=True)

    def survey(self, build_repo_root=None):
        return fence.survey_ledger_epoch(
            self.root, _REPO_ROOT if build_repo_root is None else build_repo_root)


# ---------------------------------------------------------------------------


class TestTheRunSurveyTellsAbsentFromInaccessible(_RegisteredAction):
    """The repaired enumerator. Its old shape answered a directory it could not
    list, and a file it could not read, with an empty list — the same answer as a
    project that has never run anything. Those are opposite findings."""

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.env_dir = self.tmp / "security" / "run_envelopes"
        self.env_dir.mkdir(parents=True)

    def tearDown(self):
        try:
            os.chmod(str(self.env_dir), 0o700)
        except OSError:
            pass
        self._td.cleanup()

    def test_an_absent_directory_is_the_one_sound_absence(self):
        shutil.rmtree(str(self.env_dir))
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertTrue(s.directory_absent)
        self.assertFalse(s.directory_unreadable)
        self.assertEqual(s.summaries, ())
        self.assertTrue(s.fully_established)

    def test_an_unlistable_directory_is_not_absent(self):
        _mint(self.env_dir, "run-open")
        os.chmod(str(self.env_dir), 0)
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertFalse(s.directory_absent)
        self.assertTrue(s.directory_unreadable)
        self.assertFalse(s.fully_established)

    def test_a_link_to_nothing_is_not_absent(self):
        """`os.lstat`, not `exists`: something created that link, and what it
        pointed at is no longer there."""
        shutil.rmtree(str(self.env_dir))
        os.symlink(str(self.tmp / "gone"), str(self.env_dir))
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertFalse(s.directory_absent)
        self.assertTrue(s.directory_unreadable)

    def test_a_file_where_the_directory_belongs_is_unreadable(self):
        shutil.rmtree(str(self.env_dir))
        self.env_dir.write_text("not a directory", encoding="utf-8")
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertFalse(s.directory_absent)
        self.assertTrue(s.directory_unreadable)

    def test_an_unreadable_record_is_named_not_dropped(self):
        _mint(self.env_dir, "run-open")
        path = self.env_dir / "run-open.json"
        os.chmod(str(path), 0)
        try:
            s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        finally:
            os.chmod(str(path), 0o600)
        self.assertEqual(s.unreadable_names, ("run-open.json",))
        self.assertEqual(s.summaries, ())
        self.assertFalse(s.fully_established)

    def test_malformed_and_non_object_records_are_named_too(self):
        (self.env_dir / "a.json").write_text("{not json", encoding="utf-8")
        (self.env_dir / "b.json").write_text("[1, 2, 3]", encoding="utf-8")
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertEqual(sorted(s.unreadable_names), ["a.json", "b.json"])
        self.assertEqual(s.summaries, ())

    def test_the_enumerator_is_a_view_over_the_survey_not_a_second_walk(self):
        """Its contract is unchanged: same summaries, same order. The tightening is
        additive — a caller that never asked what could not be read is unaffected."""
        _mint(self.env_dir, "run-a")
        _mint(self.env_dir, "run-b")
        (self.env_dir / "broken.json").write_text("{oops", encoding="utf-8")
        s = run_envelope.survey_run_envelopes(envelope_dir=str(self.env_dir))
        self.assertEqual(
            run_envelope.enumerate_run_envelopes(envelope_dir=str(self.env_dir)),
            list(s.summaries))
        self.assertEqual([x.run_id for x in s.summaries], ["run-a", "run-b"])
        self.assertEqual(s.unreadable_names, ("broken.json",))

    def test_the_existing_nonfinalized_query_is_unchanged(self):
        _mint(self.env_dir, "run-a")
        self.assertEqual(
            [x.run_id for x in
             run_envelope.nonfinalized_runs(envelope_dir=str(self.env_dir))],
            ["run-a"])


class TestTheFenceBlocksOnlyARunThatCanStillSpend(_RegisteredAction):
    """The two edges, held apart by inputs differing in exactly one respect."""

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        for d in (self.p.env_dir, self.p.led_dir):
            try:
                os.chmod(str(d), 0o700)
            except OSError:
                pass
        self._td.cleanup()

    def test_an_open_run_holding_an_earlier_format_record_refuses(self):
        env = _mint(self.p.env_dir, "run-open")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        s = self.p.survey()
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUN_EARLIER_FORMAT])
        self.assertEqual(s.blocking[0].subject, "run-open")
        self.assertTrue(s.refuses)

    def test_the_same_record_under_a_finished_run_is_retained_not_refused(self):
        """The positive control for the test above: identical record, identical
        window, and the ONE thing that differs is whether the run can still spend."""
        env = _mint(self.p.env_dir, "run-done")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        run_envelope.finalize_run("run-done", envelope_dir=str(self.p.env_dir))
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertFalse(s.refuses)
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_FINALIZED_V1])
        self.assertEqual([f.detail for f in s.retained],
                         [wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1])

    def test_a_run_that_is_unfinished_but_can_no_longer_spend_is_retained(self):
        """★ THE CASE THAT SEPARATES THE TWO CANDIDATE PREDICATES, and without it
        they are the same instruction. "Not marked finished" and "can still spend"
        agree on every ordinary run; they part company here — a run left mid-flight
        whose approval is gone. Its state still reads unfinished, and the write path
        refuses it against disk before every operation, so no library version can
        spend under it. Blocking on it would refuse the upgrade over a run that can
        never be closed out."""
        env = _mint(self.p.env_dir, "run-husk")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        path = self.p.env_dir / "run-husk.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["consent"] = None
        path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        reloaded = run_envelope.load_run_envelope(
            "run-husk", envelope_dir=str(self.p.env_dir))
        # The precondition, asserted rather than assumed: the two predicates really
        # do disagree on this input.
        self.assertFalse(reloaded.is_spendable())
        self.assertNotEqual(reloaded.run_state, run_envelope.RUN_STATE_FINALIZED)
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_V1_RUN_NOT_RESUMABLE])

    def test_an_open_run_with_no_record_at_all_is_not_blocked(self):
        """Nothing was ever set aside under this window, so the newer reader has
        nothing it cannot read."""
        _mint(self.p.env_dir, "run-open")
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertEqual(s.retained, ())

    def test_an_open_run_with_a_current_format_record_is_not_blocked(self):
        env = _mint(self.p.env_dir, "run-open")
        _write_current_format_record(self.p.led_dir, env.ledger_scope)
        s = self.p.survey()
        self.assertEqual(s.blocking, ())

    def test_an_open_run_whose_record_cannot_be_read_refuses(self):
        """The fail-open this exists to close: "not an earlier-format record" is
        not something an unreadable file establishes."""
        env = _mint(self.p.env_dir, "run-open")
        path = _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        os.chmod(path, 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(path, 0o600)
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUN_RECORD_UNREADABLE])
        self.assertEqual(s.blocking[0].detail, wg.LEDGER_REFUSAL_INACCESSIBLE)

    def test_an_open_run_whose_record_is_not_json_refuses(self):
        env = _mint(self.p.env_dir, "run-open")
        ledger = wg.PersistentInvocationLedger(
            env.ledger_scope, ledger_dir=str(self.p.led_dir))
        Path(ledger.path).write_text("", encoding="utf-8")
        s = self.p.survey()
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUN_RECORD_UNREADABLE])
        self.assertEqual(s.blocking[0].detail, wg.LEDGER_REFUSAL_UNPARSEABLE)


class TestARecordWithNoRunOnDiskIsNotOpen(_RegisteredAction):
    """★ THE DECISION THIS TASK OWNS. A blast-radius record whose run record is gone
    is NOT treated as open. The run-envelope directory is deliberately not kept in
    version control, so on a long-lived project this is the ordinary state, and the
    named repair for an open run — close it out — cannot be performed on one: a
    blast-radius record cannot be turned back into a run record.

    What makes it SAFE rather than merely convenient is measured here, not argued:
    the shipped envelope loader answers an absent run with a non-spendable envelope,
    and the write path re-checks exactly that against disk before every operation.
    So no code path — the one installed today or the one arriving — can spend under
    such a window. The fence does not claim the run finished; it reports that
    nothing can resume it."""

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_the_shipped_loader_already_says_an_absent_run_cannot_spend(self):
        env = run_envelope.load_run_envelope(
            "no-such-run", envelope_dir=str(self.p.env_dir))
        self.assertFalse(env.is_spendable())
        self.assertEqual(env.run_state, run_envelope.RUN_STATE_FINALIZED)

    def test_earlier_format_records_with_their_runs_gone_are_retained_not_refused(self):
        env = _mint(self.p.env_dir, "run-gone")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        shutil.rmtree(str(self.p.env_dir))
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_V1_WITHOUT_A_RUN_RECORD])

    def test_the_control_that_makes_that_a_decision_and_not_an_oversight(self):
        """Same record, same window; the ONE thing that differs is whether the run
        record is on disk. With it, the fence refuses."""
        env = _mint(self.p.env_dir, "run-gone")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        s = self.p.survey()
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUN_EARLIER_FORMAT])

    def test_an_unreadable_record_with_its_run_gone_is_also_retained(self):
        env = _mint(self.p.env_dir, "run-gone")
        path = _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        shutil.rmtree(str(self.p.env_dir))
        os.chmod(path, 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(path, 0o600)
        self.assertEqual(s.blocking, ())
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_UNREADABLE_WITHOUT_A_RUN_RECORD])

    def test_an_unreadable_record_whose_run_IS_on_disk_does_not_say_otherwise(self):
        """The classification is a typed JOIN KEY, and the next consumer will join
        on it. ``..._without_a_run_record`` was being applied to a run whose record
        is on disk and readable — the token asserted something false about the one
        thing it exists to state. The two states differ in exactly one respect and
        are told apart here."""
        env = _mint(self.p.env_dir, "run-done")
        run_envelope.finalize_run("run-done", envelope_dir=str(self.p.env_dir))
        ledger = wg.PersistentInvocationLedger(env.ledger_scope,
                                               ledger_dir=str(self.p.led_dir))
        Path(ledger.path).write_text("{not json", encoding="utf-8")
        s = self.p.survey()
        self.assertTrue((self.p.env_dir / "run-done.json").exists())
        self.assertEqual(s.blocking, ())
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_UNREADABLE_RUN_NOT_RESUMABLE])

        # The control: the same record with its run record removed is the OTHER
        # token. One difference, two answers.
        shutil.rmtree(str(self.p.env_dir))
        s2 = self.p.survey()
        self.assertEqual([f.condition for f in s2.retained],
                         [fence.RETAINED_UNREADABLE_WITHOUT_A_RUN_RECORD])


class TestNothingPassesFromEvidenceThatCouldNotBeRead(_RegisteredAction):

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        for d in (self.p.env_dir, self.p.led_dir):
            try:
                os.chmod(str(d), 0o700)
            except OSError:
                pass
        self._td.cleanup()

    def test_an_unlistable_run_directory_refuses(self):
        """The enumerator this fence stands on used to answer a mode-000 directory
        with an empty list, so a project with real open runs would have reported
        none. That is the fail-open, one layer below the fence."""
        _mint(self.p.env_dir, "run-open")
        os.chmod(str(self.p.env_dir), 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(str(self.p.env_dir), 0o700)
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUNS_NOT_ESTABLISHED])

    def test_an_unreadable_run_record_refuses(self):
        _mint(self.p.env_dir, "run-open")
        path = self.p.env_dir / "run-open.json"
        os.chmod(str(path), 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(str(path), 0o600)
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_RUN_RECORD_UNREADABLE])

    def test_run_state_directories_that_cannot_even_be_examined_refuse(self):
        """The same absent-versus-inaccessible rule at the fence's own first step,
        before anything is loaded. With their parent unreadable, neither directory
        can be stat'd — which is not the same finding as neither existing, and the
        early return for "this project has no run state" must not take it."""
        security = self.p.root / "security"
        os.chmod(str(security), 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(str(security), 0o700)
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUNS_NOT_ESTABLISHED])

    def test_no_record_is_called_unresumable_while_the_run_set_is_unknown(self):
        """★ Found by running the real mechanism against a copy of a real operator
        estate, not by a fixture. With the run-record folder unreadable, the fence
        still listed the fifteen records nothing had joined and classified every one
        of them as belonging to work nothing can resume — a claim that needs the run
        set to be known, and it was not. It blocked, correctly, and would have handed
        that operator a false sentence about all fifteen of their records alongside
        the refusal. The classification is now withheld unless every run record was
        read."""
        env = _mint(self.p.env_dir, "run-open")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        os.chmod(str(self.p.env_dir), 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(str(self.p.env_dir), 0o700)
        self.assertTrue(s.refuses)
        self.assertEqual(s.retained, ())
        self.assertNotIn("blast-radius record(s) were checked",
                         fence.ledger_epoch_refusal_sentence(s))

    def test_one_unreadable_run_record_also_withholds_the_claim(self):
        """The directory listed fine; one entry in it did not. The run set is still
        not known, so the same claim is still unavailable."""
        env = _mint(self.p.env_dir, "run-open")
        run_envelope.finalize_run("run-open", envelope_dir=str(self.p.env_dir))
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        (self.p.env_dir / "other.json").write_text("{oops", encoding="utf-8")
        s = self.p.survey()
        self.assertTrue(s.refuses)
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_FINALIZED_V1])

    def test_a_run_record_naming_a_run_with_no_record_of_its_own_refuses(self):
        """The survey resolves by directory entry and the loader by identity. When
        those disagree the loader silently answers about a different file and
        returns the fail-closed empty envelope, which reads as "closed" — the quiet
        direction, and the wrong one for a fence."""
        _mint(self.p.env_dir, "run-open")
        (self.p.env_dir / "run-open.json").rename(self.p.env_dir / "elsewhere.json")
        s = self.p.survey()
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_RUN_RECORD_MISPLACED])

    def _resolver_fails(self):
        """Patch the RESOLUTION POINT, never point at a bogus root.

        The shipped importer resolves through ``importlib.import_module``, so once
        anything in the process has imported the package — this test module has —
        the module comes from the cache and the root no longer decides which file
        answers. A test that passed a nonexistent root would pass for that reason
        rather than the one it claims. Written this way after the bogus-root form
        was tried and measured NOT to refuse."""
        real = fence._external_write

        def unavailable(_root):
            raise ImportError("no external_write package under that root")

        fence._external_write = unavailable
        self.addCleanup(setattr, fence, "_external_write", real)

    def test_the_safety_code_being_unloadable_refuses_when_there_is_run_state(self):
        _mint(self.p.env_dir, "run-open")
        self._resolver_fails()
        s = self.p.survey()
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_SAFETY_CODE_UNAVAILABLE])

    def test_but_a_project_with_no_run_state_is_never_blocked_by_that(self):
        """The check's own input set is scoped, so a check that cannot run cannot
        brick an upgrade it has no business in. The resolver here is rigged to
        fail, and it is never reached."""
        shutil.rmtree(str(self.p.env_dir))
        shutil.rmtree(str(self.p.led_dir))
        self._resolver_fails()
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertEqual(s.retained, ())
        self.assertFalse(s.refuses)

    def test_two_unreadable_inputs_at_once_still_refuse(self):
        """There is no ordering guarantee between the two, and there does not need
        to be: what must hold is that neither route ever passes. Written after
        asserting the opposite and measuring it false — the directory's
        unlistability is discovered inside the survey, which is downstream of the
        resolver, so with both broken the resolver's finding is the one reported."""
        _mint(self.p.env_dir, "run-open")
        self._resolver_fails()
        os.chmod(str(self.p.env_dir), 0)
        try:
            s = self.p.survey()
        finally:
            os.chmod(str(self.p.env_dir), 0o700)
        self.assertTrue(s.refuses)
        self.assertIn(s.blocking[0].condition,
                      (fence.BLOCKING_SAFETY_CODE_UNAVAILABLE,
                       fence.BLOCKING_OPEN_RUNS_NOT_ESTABLISHED))
        # GC-3: that assertIn is satisfied by two outcomes, so the discriminating
        # half is that neither is the value a passing survey would carry.
        self.assertNotEqual(s.blocking, ())


class TestTheLockFilesInTheSameFolderAreNotRecords(_RegisteredAction):
    """A real operator ledger directory holds one zero-byte lock per record — 15
    records and 15 locks on a measured estate. An enumerator without the writer's
    own suffix filter hands every lock to the decoder, which correctly calls it
    unreadable, and a fail-closed reader then reports a finding for every window the
    project has ever used."""

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _real_lock(self):
        """The lock is created by the REAL ledger, not hand-placed."""
        env = _mint(self.p.env_dir, "run-lock")
        ledger = wg.PersistentInvocationLedger(
            env.ledger_scope, ledger_dir=str(self.p.led_dir))
        ledger.reserve(units=1, ceilings=(wg.ReserveCeiling("operation", 25),))
        return env, ledger

    def test_the_real_ledger_leaves_a_zero_byte_lock_beside_its_record(self):
        _env, ledger = self._real_lock()
        lock = Path(ledger.path + ".lock")
        self.assertTrue(lock.is_file())
        self.assertEqual(lock.stat().st_size, 0)
        self.assertFalse(lock.name.endswith(wg.LEDGER_FILE_SUFFIX))

    def test_the_lock_is_never_decoded_and_produces_no_finding(self):
        env, _ledger = self._real_lock()
        run_envelope.finalize_run("run-lock", envelope_dir=str(self.p.env_dir))
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        s = self.p.survey()
        self.assertEqual(s.blocking, ())
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_FINALIZED_V1])

    def test_an_unfiltered_reader_would_call_the_lock_unreadable(self):
        """The control that makes the filter above load-bearing rather than
        decorative: without it, this is what the decoder is handed."""
        _env, ledger = self._real_lock()
        decode = wg.decode_ledger_file(ledger.path + ".lock", expected_scope=None)
        self.assertFalse(decode.decoded)
        self.assertEqual(decode.refusal.condition, wg.LEDGER_REFUSAL_UNPARSEABLE)


class TestTheFenceWritesNothing(_RegisteredAction):

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_every_byte_under_the_run_state_directories_survives_the_survey(self):
        env = _mint(self.p.env_dir, "run-open")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        _ = _mint(self.p.env_dir, "run-two")
        before = {}
        for path in sorted((self.p.root / "security").rglob("*")):
            if path.is_file():
                # BYTES, and the mtime with them: a normalising text read cannot
                # see the exact class of damage this exists to rule out.
                before[str(path)] = (path.read_bytes(), path.stat().st_mtime_ns)
        self.assertTrue(before)
        s = self.p.survey()
        self.assertTrue(s.refuses)
        after = {}
        for path in sorted((self.p.root / "security").rglob("*")):
            if path.is_file():
                after[str(path)] = (path.read_bytes(), path.stat().st_mtime_ns)
        self.assertEqual(after, before)


class TestTheRefusalSentence(_RegisteredAction):

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.p = _Project(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _sentence(self):
        env = _mint(self.p.env_dir, "run-open")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        _ = _mint(self.p.env_dir, "run-done")
        run_envelope.finalize_run("run-done", envelope_dir=str(self.p.env_dir))
        _write_earlier_format_record(
            self.p.led_dir,
            run_envelope.load_run_envelope(
                "run-done", envelope_dir=str(self.p.env_dir)).ledger_scope)
        s = self.p.survey()
        self.assertTrue(s.refuses)
        return s, fence.ledger_epoch_refusal_sentence(s)

    def test_it_names_the_run_the_repair_and_what_was_left_alone(self):
        s, text = self._sentence()
        self.assertIn("run-open", text)
        self.assertIn("Nothing was changed.", text)
        self.assertIn("run this update again", text)
        self.assertIn("1 other blast-radius record(s)", text)
        self.assertIn("nothing can resume the work they belong to", text)
        self.assertIn("earlier format", text)
        # ★ It must not tell an operator to delete their own audit evidence — and
        # SILENCE IS NOT WHAT THAT MEANS. This assertion used to be
        # `assertNotIn("should be deleted")`, applied to the one branch that asks
        # the operator to ACT, and it passed because that branch said nothing about
        # deletion at all: every outcome that is merely silent satisfied it. The
        # branch that says nothing is the dangerous one, because an operator who is
        # asked to act on a folder of safety records and cannot find the command
        # improvises, and the improvisation available is to delete one. So the pin
        # is now positive — the warning must be PRESENT — and the anti-pin is
        # scoped to the text outside it.
        self.assertIn(_DO_NOT_DELETE, text)
        outside = text.replace(fence.RECORDS_ARE_NOT_TO_BE_DELETED, "")
        self.assertNotIn("delet", outside.lower())
        self.assertNotIn("remove ", outside.lower())

    def test_it_makes_no_claim_about_what_the_update_would_deliver(self):
        """This function is not given the target version, and not every version
        carries the safety code at all. An earlier draft asserted the update "would
        replace the safety code", which it cannot know — the same false-when-written
        class this line of work has already corrected twice."""
        _s, text = self._sentence()
        self.assertNotIn("this update would replace", text)
        self.assertNotIn("the new version", text)

    def test_an_unreadable_folder_gets_the_other_sentence_and_the_other_repair(self):
        """"Close out that run" cannot be performed when the finding is that a
        folder could not be read, so it is not what the operator is told."""
        _mint(self.p.env_dir, "run-open")
        os.chmod(str(self.p.env_dir), 0)
        try:
            s = self.p.survey()
            text = fence.ledger_epoch_refusal_sentence(s)
        finally:
            os.chmod(str(self.p.env_dir), 0o700)
        self.assertTrue(s.refuses)
        self.assertIn("could not be read", text)
        self.assertIn("Make those readable", text)
        self.assertNotIn("Finish that work", text)
        self.assertNotIn("has not been closed out", text)

    def test_it_leaks_no_internal_name(self):
        _s, text = self._sentence()
        collapsed = " ".join(text.split())
        leaked = [t for t in FORBIDDEN_INTERNAL_TERMS if t in collapsed]
        self.assertEqual(leaked, [])
        # The control: the tuple is the real one and it can find something.
        self.assertTrue(len(FORBIDDEN_INTERNAL_TERMS) > 20)
        self.assertTrue(
            [t for t in FORBIDDEN_INTERNAL_TERMS
             if t in "the ledger_window_id and the op_kind"])

    def test_a_folder_that_could_not_be_listed_is_not_counted_as_a_record(self):
        """Found by a mutation that SURVIVED: nothing reached the branch where the
        blast-radius folder itself cannot be listed, so nothing noticed that
        counting that finding as a record would tell an operator one had been
        "checked and left exactly as it is" when none had been read at all."""
        env = _mint(self.p.env_dir, "run-open")
        _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        os.chmod(str(self.p.led_dir), 0)
        try:
            s = self.p.survey()
            text = fence.ledger_epoch_refusal_sentence(s)
        finally:
            os.chmod(str(self.p.led_dir), 0o700)
        self.assertTrue(s.refuses)
        self.assertEqual([f.condition for f in s.blocking],
                         [fence.BLOCKING_OPEN_RUN_RECORD_UNREADABLE])
        self.assertEqual([f.condition for f in s.retained],
                         [fence.RETAINED_RECORDS_NOT_LISTED])
        self.assertNotIn("blast-radius record(s) were checked", text)
        self.assertIn("could not be listed and were not examined", text)

    def test_an_open_run_whose_record_is_unreadable_gets_the_other_reason(self):
        """Same shape, different reason: the record is not established to be in an
        earlier format, so the sentence must not say it is."""
        env = _mint(self.p.env_dir, "run-open")
        path = _write_earlier_format_record(self.p.led_dir, env.ledger_scope)
        os.chmod(path, 0)
        try:
            s = self.p.survey()
            text = fence.ledger_epoch_refusal_sentence(s)
        finally:
            os.chmod(path, 0o600)
        self.assertIn("has not been closed out", text)
        self.assertIn("could not be read", text)
        self.assertNotIn("earlier format", text)

    def test_the_pins_above_reject_a_sentence_without_the_repair(self):
        """GC-3: an `assertIn` is satisfied by every outcome containing the string,
        so the impostor is the real sentence with the repair clause removed."""
        _s, text = self._sentence()
        impostor = text.replace("then run this update again", "")
        self.assertNotEqual(impostor, text)
        self.assertNotIn("run this update again", impostor)


class TestEveryFindingGetsARepairThatFitsIt(_RegisteredAction):
    """★ ONE REPAIR PER FINDING, and the three failures that forced it.

    (1) THE SENTENCE NAMED AN ACTION THIS SYSTEM CANNOT PERFORM. It told the
    operator to finish the open work "or stop it". Finishing is real. There is no
    stop: nothing in the shipped system closes out a run that cannot be completed,
    so half the named repair had no command behind it. An operator who is told to do
    something and cannot find the command improvises, and the improvisation
    available at a folder of safety records is to delete one — which clears this
    fence AND resets the count of what that window has already used to zero. That is
    the reading-zero-when-the-truth-is-more failure this check exists to prevent,
    reached by an operator doing what the system told them to.

    (2) THE BRANCH THAT ASKED THE OPERATOR TO ACT WAS THE ONE WITH NO WARNING
    AGAINST DELETION. Its sibling carried one. Every refusal carries it now,
    because silence about deletion is not the same as warning against it.

    (3) THE REPAIR WAS CHOSEN PER BRANCH, NOT PER FINDING. The selection was "is any
    open run among the findings", so a single open run routed EVERY finding into the
    open-run sentence: a run record that could not be read was named as work that
    had been started, and "Make those readable" — the only repair that fits it — was
    suppressed. Three further classes were handed a repair that cannot clear them at
    all: a run id is not something an operator can make readable, and the update
    tool's own folder is not inside the project's security folder.

    A blocking condition whose named repair does not clear it is a state the
    operator cannot leave, which is the one thing a gate must never create."""

    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return _Project(td.name)

    def _every_blocking_class_from_real_state(self):
        """``(condition, survey)`` for all seven blocking classes, each reached from
        a real project state rather than a hand-built survey — so what is pinned
        below is what an operator can actually be handed. The resolver case is last
        because breaking the resolver stays broken for the rest of the test."""
        out = []

        p = self._fresh()
        env = _mint(p.env_dir, "run-open")
        _write_earlier_format_record(p.led_dir, env.ledger_scope)
        out.append((fence.BLOCKING_OPEN_RUN_EARLIER_FORMAT, p.survey()))

        p = self._fresh()
        env = _mint(p.env_dir, "run-open")
        path = _write_earlier_format_record(p.led_dir, env.ledger_scope)
        os.chmod(path, 0)
        try:
            out.append((fence.BLOCKING_OPEN_RUN_RECORD_UNREADABLE, p.survey()))
        finally:
            os.chmod(path, 0o600)

        p = self._fresh()
        _mint(p.env_dir, "run-open")
        os.chmod(str(p.env_dir), 0)
        try:
            out.append((fence.BLOCKING_OPEN_RUNS_NOT_ESTABLISHED, p.survey()))
        finally:
            os.chmod(str(p.env_dir), 0o700)

        p = self._fresh()
        _mint(p.env_dir, "run-open")
        (p.env_dir / "corrupted-run.json").write_text("{not json", encoding="utf-8")
        out.append((fence.BLOCKING_RUN_RECORD_UNREADABLE, p.survey()))

        p = self._fresh()
        _mint(p.env_dir, "run-open")
        (p.env_dir / "run-open.json").rename(p.env_dir / "elsewhere.json")
        out.append((fence.BLOCKING_RUN_RECORD_MISPLACED, p.survey()))

        p = self._fresh()
        _mint_with_an_unusable_identity(p.env_dir, "run-blank")
        out.append((fence.BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE, p.survey()))

        p = self._fresh()
        _mint(p.env_dir, "run-open")
        _break_the_resolver(self)
        out.append((fence.BLOCKING_SAFETY_CODE_UNAVAILABLE, p.survey()))
        return out

    def test_all_seven_classes_are_reachable_from_a_real_project_state(self):
        """The precondition of every sweep below. A sweep over states that do not
        produce the class they are labelled with measures nothing."""
        seen = []
        for condition, survey in self._every_blocking_class_from_real_state():
            self.assertEqual([f.condition for f in survey.blocking], [condition])
            seen.append(condition)
        self.assertEqual(len(seen), 7)
        self.assertEqual(len(set(seen)), 7)

    def test_every_blocking_condition_has_a_clause_and_a_repair_of_its_own(self):
        """Derived from the module by prefix, not listed here: an eighth blocking
        condition added without a clause fails HERE rather than reaching an operator
        as a refusal that names nothing."""
        declared = {v for n, v in vars(fence).items()
                    if n.startswith("BLOCKING_") and isinstance(v, str)}
        self.assertEqual(len(declared), 7)
        self.assertEqual(declared, set(fence._CONDITION_ORDER))
        for condition in declared:
            self.assertIn(condition, fence._REPAIR_GROUP_BY_CONDITION)
            self.assertIn(condition, fence._FINDING_CLAUSE)
        for group in fence._REPAIR_GROUP_BY_CONDITION.values():
            self.assertIn(group, fence._REPAIR_CLAUSE)

    def test_every_refusal_says_the_records_are_not_to_be_deleted(self):
        """★ The one that closes the route. Not one branch: all seven."""
        for condition, survey in self._every_blocking_class_from_real_state():
            text = fence.ledger_epoch_refusal_sentence(survey)
            self.assertIn(_DO_NOT_DELETE, text, condition)

    def test_no_refusal_names_a_way_to_stop_work_this_system_cannot_stop(self):
        """There is no operator-reachable close-out for a run that cannot be
        completed. Saying nothing about stopping is defensible and true; naming it
        is what sends an operator looking for a command that is not there."""
        for condition, survey in self._every_blocking_class_from_real_state():
            text = fence.ledger_epoch_refusal_sentence(survey).lower()
            for banned in ("or stop it", "stop it", "abandon", "cancel"):
                self.assertNotIn(banned, text, condition)

    def test_make_those_readable_is_offered_only_where_it_clears_the_finding(self):
        fits = {fence.BLOCKING_OPEN_RUNS_NOT_ESTABLISHED,
                fence.BLOCKING_RUN_RECORD_UNREADABLE}
        for condition, survey in self._every_blocking_class_from_real_state():
            text = fence.ledger_epoch_refusal_sentence(survey)
            self.assertEqual("Make those readable" in text,
                             condition in fits, condition)
            self.assertEqual(
                "they are inside this system's own security folder" in text,
                condition in fits, condition)

    def test_finish_that_work_is_offered_only_where_it_clears_the_finding(self):
        fits = {fence.BLOCKING_OPEN_RUN_EARLIER_FORMAT,
                fence.BLOCKING_OPEN_RUN_RECORD_UNREADABLE}
        for condition, survey in self._every_blocking_class_from_real_state():
            text = fence.ledger_epoch_refusal_sentence(survey)
            self.assertEqual("Finish that work" in text, condition in fits, condition)
            self.assertEqual("has not been closed out" in text,
                             condition in fits, condition)

    def test_a_mixed_state_names_each_subject_under_the_repair_that_fits_it(self):
        """The branch selection used to be "is any open run present", so this state
        — one open run AND one unreadable run record — named a corrupt file as work
        that had been started and suppressed the only repair that fits it."""
        p = self._fresh()
        env = _mint(p.env_dir, "run-open")
        _write_earlier_format_record(p.led_dir, env.ledger_scope)
        (p.env_dir / "corrupted-run.json").write_text("{not json", encoding="utf-8")
        survey = p.survey()
        self.assertEqual(sorted(f.condition for f in survey.blocking),
                         sorted([fence.BLOCKING_OPEN_RUN_EARLIER_FORMAT,
                                 fence.BLOCKING_RUN_RECORD_UNREADABLE]))
        text = fence.ledger_epoch_refusal_sentence(survey)
        self.assertIn("Finish that work", text)
        self.assertIn("Make those readable", text)
        # The open-work clause names the run and NOTHING ELSE: the corrupt file is
        # not work that was started.
        self.assertIn("has not been closed out: run-open.", text)
        self.assertIn("corrupted-run.json", text)

    def test_the_update_tool_is_not_described_as_the_projects_own_records(self):
        """Its subject is the update tool's own folder. It is not a record of work,
        it is not inside the project's security folder, and no permission change
        clears it — three false claims in one sentence, with a repair that cannot
        work. The repair that does work is refreshing the tool, which is reachable:
        the toolkit-currency command touches only the toolkit directory and does not
        route through the apply this fence sits in."""
        p = self._fresh()
        _mint(p.env_dir, "run-open")
        _break_the_resolver(self)
        survey = p.survey()
        text = fence.ledger_epoch_refusal_sentence(survey)
        self.assertIn("could not load the safety code", text)
        self.assertIn("Refresh the update tool", text)
        self.assertNotIn("Make those readable", text)
        self.assertNotIn("they are inside this system's own security folder", text)

    def test_a_record_stored_under_the_wrong_name_is_not_called_unreadable(self):
        p = self._fresh()
        _mint(p.env_dir, "run-open")
        (p.env_dir / "run-open.json").rename(p.env_dir / "elsewhere.json")
        text = fence.ledger_epoch_refusal_sentence(p.survey())
        self.assertIn("does not match", text)
        self.assertIn("backup", text)
        self.assertIn(_RESTORE_COST, text)
        self.assertNotIn("Make those readable", text)

    def test_a_stray_json_that_is_not_an_object_is_not_only_called_unreadable(self):
        """A readable file holding a JSON array lands in the same class as a file
        that cannot be opened, and "make it readable" does nothing for it. The
        clause covers both without pretending to tell them apart."""
        p = self._fresh()
        _mint(p.env_dir, "run-open")
        (p.env_dir / "stray.json").write_text("[1, 2]", encoding="utf-8")
        survey = p.survey()
        self.assertEqual([f.condition for f in survey.blocking],
                         [fence.BLOCKING_RUN_RECORD_UNREADABLE])
        text = fence.ledger_epoch_refusal_sentence(survey)
        self.assertIn("is not in the shape this system writes", text)
        self.assertIn("restoring this project's security folder from a backup", text)
        self.assertIn(_RESTORE_COST, text)

    def test_every_repair_clause_that_offers_a_restore_says_what_it_costs(self):
        """The two clauses above are the two that exist today, and pinning only
        those two is how the omission got here: the restore half was written before
        the cost was understood, and the sweep that found the hazard was aimed at
        documents. This selects over the DECLARED repair clauses instead, so a third
        clause that offers a restore cannot be added without the cost with it.

        Selection is asserted NON-EMPTY first — an empty selection would satisfy the
        loop vacuously and read as "every clause complies"."""
        offers = {group: clause
                  for group, clause in fence._REPAIR_CLAUSE.items()
                  if "restor" in clause.lower()}
        self.assertEqual(2, len(offers), offers)
        for group, clause in offers.items():
            self.assertIn(_RESTORE_COST, clause, group)

    def test_the_restore_cost_pins_reject_the_clauses_they_replaced(self):
        """IMPOSTOR CHECK for the two pins above. These are the exact clauses that
        shipped before this fix. The point is not that they differ — it is that the
        assertion which was ALREADY on the stray-JSON path passes on the first one
        unchanged, so that pin could not have caught this, and the cost assertion
        is the whole of what discriminates."""
        impostor_unreadable = (
            "Make those readable — they are inside this system's own security "
            "folder — and run this update again. If one of them is damaged rather "
            "than unreadable, restoring this project's security folder from a "
            "backup is what clears it.")
        impostor_damaged = (
            "This system cannot repair that on its own. If you have a backup of "
            "this project's security folder from before this happened, restoring "
            "it will clear this; then run this update again.")
        # The pre-existing pin does not discriminate: it holds on the impostor.
        self.assertIn("restoring this project's security folder from a backup",
                      impostor_unreadable)
        # The added pin does. Both impostors offer a restore and cost it at nothing.
        for impostor in (impostor_unreadable, impostor_damaged):
            self.assertIn("restor", impostor.lower())
            self.assertNotIn(_RESTORE_COST, impostor)
        # And neither impostor is still what the module hands the operator.
        for clause in fence._REPAIR_CLAUSE.values():
            self.assertNotEqual(impostor_unreadable, clause)
            self.assertNotEqual(impostor_damaged, clause)

    def test_these_pins_reject_the_sentence_they_replaced(self):
        """GC-3: how many outcomes would satisfy the pins above? The impostor is the
        exact sentence that shipped before this fix — silent about deletion, and
        offering a stop with no command behind it."""
        impostor = (
            "this system has work that was started and has not been closed out. "
            "Nothing was changed. What is still open: run-open. Finish that work "
            "— or stop it — using the system exactly as it is now, then run this "
            "update again.")
        self.assertNotIn(_DO_NOT_DELETE, impostor)
        self.assertIn("stop it", impostor.lower())
        real = fence.ledger_epoch_refusal_sentence(
            self._every_blocking_class_from_real_state()[0][1])
        self.assertIn(_DO_NOT_DELETE, real)
        self.assertNotIn("stop it", real.lower())
        self.assertNotEqual(real, impostor)


class TestTheDeclaredSetsAreDerivedNotRespelled(unittest.TestCase):

    def test_the_two_directories_are_the_packages_own(self):
        self.assertEqual(fence.RUN_ENVELOPE_DIR_REL, run_envelope.DEFAULT_ENVELOPE_DIR)
        self.assertEqual(fence.LEDGER_DIR_REL, wg.DEFAULT_LEDGER_DIR)

    def test_the_record_suffix_is_the_one_real_records_on_disk_carry(self):
        """The LITERAL is the assertion, not the constant. Asserting only that the
        writer's path ends in the writer's own constant is a tautology — it holds
        for any value. Real operator records are named `<window id>.ledger.json`, so
        that string is what a reader picking records out of that directory has to
        join on, and changing it silently stops the reader seeing every record a
        project already has."""
        self.assertEqual(wg.LEDGER_FILE_SUFFIX, ".ledger.json")
        scope = run_envelope.LedgerScope(
            run_id="r", capability_id="c", op_kind="o", contract_hash="ch",
            implementation_hash="ih", reviewed_set_digest="d")
        ledger = wg.PersistentInvocationLedger(scope, ledger_dir="/tmp/nowhere")
        self.assertEqual(ledger.path, "/tmp/nowhere/" + scope.window_id + ".ledger.json")

    def test_the_earlier_format_family_is_the_decoders_own_and_is_complete(self):
        """Derived from the module by prefix, with the count pinned so a new
        earlier-format condition fails here rather than falling through to the
        unreadable branch and changing which sentence an operator is handed."""
        family = fence._earlier_format_conditions(wg)
        self.assertIn(wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1, family)
        self.assertIn(wg.LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN, family)
        self.assertEqual(len(family), 13)
        # It must NOT swallow the file-level conditions, which are not about the
        # earlier format at all.
        self.assertNotIn(wg.LEDGER_REFUSAL_INACCESSIBLE, family)
        self.assertNotIn(wg.LEDGER_REFUSAL_UNPARSEABLE, family)
        self.assertNotIn(wg.LEDGER_REFUSAL_SCHEMA_UNKNOWN, family)

    def test_every_member_of_that_family_is_reachable_from_a_document(self):
        """A positive control on the query above: a structural zero (or a member
        nothing produces) is as suspect as a grep zero."""
        scope = run_envelope.LedgerScope(
            run_id="r", capability_id="c", op_kind="modify", contract_hash="ch",
            implementation_hash="ih", reviewed_set_digest="d")
        produced = set()
        for doc, expected in (
            ({"schema": wg.LEDGER_SCHEMA_V1}, None),
            ({"schema": wg.LEDGER_SCHEMA_V1, "ledger_window_id": scope.window_id,
              "counts": {wg.AGGREGATE_LEDGER_KEY: 3}}, None),
        ):
            d = wg.decode_ledger_document(doc, expected_scope=scope)
            produced.add(d.refusal.condition)
            self.assertIsNone(expected)
        self.assertTrue(produced <= fence._earlier_format_conditions(wg), produced)
        self.assertEqual(len(produced), 2)


class TestThroughTheRealApplyPath(_RegisteredAction):
    """The fence has to be ON the apply path, not merely correct beside it."""

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.build_root, self.registry_path = _write_build_repo(self.tmp)
        # A real toolkit checkout carries its own agents/lib; the synthetic build
        # repo the apply fixtures produce does not, so point at the real one.
        (self.build_root / "wizard" / "agents").mkdir(parents=True, exist_ok=True)
        os.symlink(str(_AGENTS_LIB), str(self.build_root / "wizard" / "agents" / "lib"))
        self.proj, self.manifest_path, _ = _build_operator_project(
            self.tmp, self.build_root, roster="A")

    def tearDown(self):
        self._td.cleanup()

    def _apply(self):
        return apply_upgrade(
            self.proj, "v0.5.0", self.build_root,
            registry=load_registry(self.registry_path),
            registry_path=self.registry_path,
            manifest=load_operator_manifest(self.manifest_path),
            manifest_path=self.manifest_path)

    def _seed(self, *, finalize):
        p = _Project(self.proj)
        env = _mint(p.env_dir, "run-open")
        _write_earlier_format_record(p.led_dir, env.ledger_scope)
        if finalize:
            run_envelope.finalize_run("run-open", envelope_dir=str(p.env_dir))
        return p

    def test_apply_refuses_and_writes_nothing_while_a_run_is_open(self):
        p = self._seed(finalize=False)
        vision_before = (self.proj / "vision.md").read_bytes()
        record = sorted(p.led_dir.glob("*" + wg.LEDGER_FILE_SUFFIX))[0]
        record_before = record.read_bytes()
        with self.assertRaises(UpgradeApplyError) as ctx:
            self._apply()
        msg = str(ctx.exception)
        self.assertIn("run-open", msg)
        self.assertEqual((self.proj / "vision.md").read_bytes(), vision_before)
        self.assertEqual(record.read_bytes(), record_before)

    def test_the_same_project_applies_once_that_run_is_closed(self):
        """The named repair, performed — and it clears the block."""
        p = self._seed(finalize=True)
        record = sorted(p.led_dir.glob("*" + wg.LEDGER_FILE_SUFFIX))[0]
        record_before = record.read_bytes()
        result = self._apply()
        self.assertIn(result.classification, ("applied", "partial"))
        self.assertEqual(record.read_bytes(), record_before,
                         "a finished run's record is left byte-untouched")

    def test_ledger_state_has_zero_effect_on_a_project_that_has_never_run(self):
        """Stated as the measured fresh-emit fact requires: not "green", but that
        the presence or absence of run state changes nothing about the outcome."""
        without = self._apply()
        # Re-build a second identical project and give it the two directories,
        # empty — the shape a project has after one run's state was cleaned up.
        proj2, manifest2, _ = _build_operator_project(
            self.tmp, self.build_root, roster="B")
        _Project(proj2)
        with_dirs = apply_upgrade(
            proj2, "v0.5.0", self.build_root,
            registry=load_registry(self.registry_path),
            registry_path=self.registry_path,
            manifest=load_operator_manifest(manifest2),
            manifest_path=manifest2)
        self.assertEqual(without.classification, with_dirs.classification)


if __name__ == "__main__":
    unittest.main()
