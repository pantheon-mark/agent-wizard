"""The PRE-APPLY open-run fence: refuse to change a project's safety library out
from under a run that is still open.

WHY IT IS PRE-APPLY, and this is the whole placement decision. The upgrade's own
post-apply reconcile step says in its first line that it runs AFTER the new layer
has been delivered, and it is best-effort by the name of its only caller — two
independent reasons it cannot host a check that must decide whether the delivery
happens at all. This one runs inside ``apply_upgrade``'s gate sequence, before the
first staged write, on BOTH apply paths (the operator's foundation-bundle apply and
the toolkit self-update's apply), because both go through that one function.

WHAT IT IS FOR. A foundation-bundle apply replaces the project's copy of the
external-write kernel, including the blast-radius record's reader. A newer reader
REFUSES an earlier-format record rather than reading it as a count — the right
answer, and a behaviour change underneath any run that is still open. An operator
whose run is mid-flight should get to close it under the library they already have,
which can still read the record, rather than discover afterwards that the window is
no longer usable.

WHAT "OPEN" MEANS HERE, because it is the load-bearing definition and the obvious
answer is wrong. It is NOT "the run is not marked finished". A run's state lives in
its run-envelope record, that directory is deliberately not kept in version control,
and a run whose envelope is gone leaves a blast-radius record nothing can join to a
run at all. Treating those as open would refuse the upgrade for every long-lived
project, permanently, with no action the operator could take to clear it — a
blast-radius record cannot be turned back into a run record. So "open" means
SPENDABLE: the run's envelope is on disk, approved, budgeted and not finished, which
is exactly the predicate the write path itself re-checks against disk before every
operation. A window that is not spendable cannot spend under the library installed
today and cannot spend under the one arriving, so the upgrade is not what closed it,
and the fence says so rather than claiming the run finished.

NOTHING PASSES BY DEFAULT. What lets an open run through is a POSITIVE finding: its
record is absent (nothing was ever set aside), or it decodes cleanly in the current
format. Every other outcome — an earlier-format record, an unreadable one, a
directory that exists and could not be listed, a run record that could not be read —
refuses. Concluding "no open runs" from evidence that could not be read is the exact
fail-open this whole line of work exists to remove.

ONE DECODER, ONE PATH DERIVATION, ONE SPENDABILITY PREDICATE. This module implements
none of them. It imports the toolkit's own copy of the external-write package — the
same trusted-infrastructure channel the reconcile step already uses for the bypass
scanner and the lifecycle primitives, and never a channel for operator-authored code
— and asks the shipped decoder, the shipped ledger class and the shipped envelope
record for their answers.

IT WRITES NOTHING. Every call in here reads. A record belonging to a finished run is
classified and left byte-untouched: it is the operator's audit evidence, and
rewriting closed, fully-spent safety data to make a format tidy loses the evidence
and gains nothing.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

# The two project-root-relative directories this fence reads. Spelled here rather
# than imported because the cheap pre-check below runs BEFORE any external_write
# import — see `survey_ledger_epoch`. They are pinned equal to the package's own
# DEFAULT_ENVELOPE_DIR / DEFAULT_LEDGER_DIR by a test, never left to drift.
RUN_ENVELOPE_DIR_REL = "security/run_envelopes"
LEDGER_DIR_REL = "security/invocation_ledgers"


# --- Condition tokens ------------------------------------------------------
# One token per finding, so a caller (and a test) joins on a typed value rather
# than on a sentence. BLOCKING_* refuses the upgrade; RETAINED_* never does.

BLOCKING_OPEN_RUN_EARLIER_FORMAT = "open_run_holds_an_earlier_format_record"
BLOCKING_OPEN_RUN_RECORD_UNREADABLE = "open_run_record_could_not_be_read"
BLOCKING_OPEN_RUNS_NOT_ESTABLISHED = "open_runs_could_not_be_established"
BLOCKING_RUN_RECORD_UNREADABLE = "run_record_could_not_be_read"
BLOCKING_RUN_RECORD_MISPLACED = "run_record_is_not_where_its_own_identity_puts_it"
BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE = "open_run_identity_could_not_be_built"
BLOCKING_SAFETY_CODE_UNAVAILABLE = "safety_code_could_not_be_loaded"

RETAINED_FINALIZED_V1 = "retained_finalized_v1"
RETAINED_V1_RUN_NOT_RESUMABLE = "retained_v1_run_not_resumable"
RETAINED_V1_WITHOUT_A_RUN_RECORD = "retained_v1_without_a_run_record"
# Two tokens, because the run record being ON DISK and being GONE are different
# facts and this is a join key. One token said "without a run record" of a record
# whose run record was present and readable, which is a claim the next consumer
# would have joined on.
RETAINED_UNREADABLE_RUN_NOT_RESUMABLE = "retained_unreadable_run_not_resumable"
RETAINED_UNREADABLE_WITHOUT_A_RUN_RECORD = "retained_unreadable_without_a_run_record"
RETAINED_RECORDS_NOT_LISTED = "retained_records_could_not_be_listed"


@dataclass(frozen=True)
class LedgerEpochFinding:
    """One classified thing the fence found. ``condition`` is the join key;
    ``subject`` is the run id or the record path the operator needs named."""
    condition: str
    subject: str
    detail: str = ""


@dataclass(frozen=True)
class LedgerEpochSurvey:
    """Everything the fence established, split by what it does about it.

    ``blocking`` is the ONLY input to the refusal. ``retained`` is what the fence
    looked at and deliberately left alone — on a real operator estate that is
    every record there is, and it is why this classification is exercised on real
    data rather than only on a state nobody has."""
    blocking: Tuple[LedgerEpochFinding, ...] = ()
    retained: Tuple[LedgerEpochFinding, ...] = ()

    @property
    def refuses(self) -> bool:
        return bool(self.blocking)


def _lstat_state(path: Path) -> str:
    """``absent`` / ``present`` / ``unreadable`` for one path, told apart with
    ``os.lstat``. Absent is the one sound absence; ``isdir``/``exists`` would fold
    a permission failure and a link to nothing into it, and those are not evidence
    that nothing is there."""
    try:
        os.lstat(str(path))
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unreadable"
    return "present"


def _external_write(build_repo_root: Path):
    """Import the toolkit's OWN external-write modules through the one sanctioned
    channel. Returns ``(run_envelope, write_gate)``.

    Resolution is delegated to the reconcile module's existing helper rather than
    re-spelled here: there is one canonical answer to "where does this toolkit keep
    its agents/lib", and a second copy of that path join is a second thing to keep
    in step across the two checkout layouts an operator's upgrade can run from.

    WHICH COPY ANSWERS, stated exactly, because the stronger claim is false. This
    asks the copy in the tree THIS TOOLKIT runs from — the copy the same upgrade is
    about to deliver — and never the (possibly older) copy already sitting in the
    operator's project. And that helper resolves through ``importlib.import_module``,
    so once anything in the process has imported the package the module comes from
    the import cache and the root no longer decides which file answers. In the real
    upgrade flow that first import IS this call, from this root, so the answer is
    the shipped decoder; the argument is not a per-call guarantee.

    IMPORTED LAZILY, INSIDE THE FUNCTION, and only after the caller has established
    that this project holds run state at all. The reconcile module is large and
    pulls in most of the toolkit; a fence that imported it at module scope would put
    that whole import graph in front of every apply, including the ones with nothing
    to check."""
    from upgrade_reconcile import _external_write_module  # type: ignore
    return (_external_write_module(build_repo_root, "run_envelope"),
            _external_write_module(build_repo_root, "write_gate"))


def survey_ledger_epoch(operator_project_dir, build_repo_root) -> LedgerEpochSurvey:
    """Classify every open run and every blast-radius record this project holds.

    Reads only. Never raises: a caller in the middle of a gate sequence needs a
    verdict it can compose, and an exception escaping here would reach an operator
    as a traceback, which this project's own rule forbids at a refusal surface.

    THE INPUT SET IS SCOPED, deliberately. If neither run-state directory exists,
    this returns an empty survey without importing anything — so a freshly emitted
    project, which has no such directories at all, cannot be blocked by this check
    and cannot be blocked by a failure to load the code that implements it. That
    also bounds the blast radius of the check itself: a fail-closed check whose own
    prerequisites can fail is a check that can brick every upgrade, and this one can
    only refuse a project that actually holds run state."""
    project = Path(operator_project_dir)
    env_dir = project / RUN_ENVELOPE_DIR_REL
    led_dir = project / LEDGER_DIR_REL
    env_state = _lstat_state(env_dir)
    led_state = _lstat_state(led_dir)

    if env_state == "absent" and led_state == "absent":
        # THE FRESH-EMIT PATH, and the one absence that is positive evidence: no
        # run has ever been minted and nothing has ever been set aside.
        return LedgerEpochSurvey()

    blocking: List[LedgerEpochFinding] = []
    retained: List[LedgerEpochFinding] = []

    if env_state == "unreadable":
        # The directory that says which runs are open exists and could not be
        # examined. "No open runs" is not available from here.
        return LedgerEpochSurvey(blocking=(LedgerEpochFinding(
            BLOCKING_OPEN_RUNS_NOT_ESTABLISHED, str(env_dir),
            "the folder holding this system's run records exists and could not "
            "be examined"),))

    try:
        run_envelope, write_gate = _external_write(build_repo_root)
    except Exception as e:  # noqa: BLE001 — the whole point is that nothing escapes
        return LedgerEpochSurvey(blocking=(LedgerEpochFinding(
            BLOCKING_SAFETY_CODE_UNAVAILABLE, str(build_repo_root),
            f"{e.__class__.__name__}"),))

    matched_record_paths = set()
    # An ABSENT run-record directory establishes the full run set (there is none);
    # a present one establishes it only if every entry was read. The retained
    # classification below says of a record that nothing can resume the work it
    # belongs to, and that claim is only available when the run set is known.
    runs_fully_established = True

    if env_state == "present":
        survey = run_envelope.survey_run_envelopes(envelope_dir=str(env_dir))
        runs_fully_established = survey.fully_established
        if survey.directory_unreadable:
            blocking.append(LedgerEpochFinding(
                BLOCKING_OPEN_RUNS_NOT_ESTABLISHED, str(env_dir),
                "the folder holding this system's run records could not be listed"))
        for name in survey.unreadable_names:
            blocking.append(LedgerEpochFinding(
                BLOCKING_RUN_RECORD_UNREADABLE, str(env_dir / name),
                "a run record exists and could not be read, so whether that run "
                "is still open is unknown"))
        for summary in survey.summaries:
            _classify_run(summary, run_envelope=run_envelope, write_gate=write_gate,
                          env_dir=env_dir, led_dir=led_dir,
                          blocking=blocking, retained=retained,
                          matched_record_paths=matched_record_paths)

    if runs_fully_established:
        _classify_unjoined_records(write_gate=write_gate, led_dir=led_dir,
                                   led_state=led_state, retained=retained,
                                   matched_record_paths=matched_record_paths)

    return LedgerEpochSurvey(blocking=tuple(blocking), retained=tuple(retained))


def _classify_run(summary, *, run_envelope, write_gate, env_dir: Path,
                  led_dir: Path, blocking: List[LedgerEpochFinding],
                  retained: List[LedgerEpochFinding],
                  matched_record_paths: set) -> None:
    """One run: is it still able to spend, and can its record be read?"""
    env = run_envelope.load_run_envelope(summary.run_id, envelope_dir=str(env_dir))
    # THE LOADER RESOLVES BY IDENTITY, THE SURVEY BY DIRECTORY ENTRY, and if those
    # two disagree the loader silently answers about a file that is not the one the
    # survey saw — returning the fail-closed EMPTY envelope, which reads as "closed".
    # For a fence that is the fail-open direction, so the disagreement refuses here
    # rather than resolving to the quieter of the two answers.
    if not os.path.exists(run_envelope._envelope_path(summary.run_id, str(env_dir))):
        blocking.append(LedgerEpochFinding(
            BLOCKING_RUN_RECORD_MISPLACED, summary.run_id,
            "a run record names a run that has no record of its own"))
        return

    spendable = env.is_spendable()
    try:
        scope = env.ledger_scope
    except Exception:  # noqa: BLE001 — a blank identity field refuses at construction
        if spendable:
            blocking.append(LedgerEpochFinding(
                BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE, summary.run_id,
                "a run that can still make changes has an incomplete identity, so "
                "the record of what it has already used cannot be located"))
        return

    ledger = write_gate.PersistentInvocationLedger(scope, ledger_dir=str(led_dir))
    matched_record_paths.add(os.path.abspath(ledger.path))
    decode = write_gate.decode_ledger_file(ledger.path, expected_scope=scope)
    if decode.decoded:
        # Positive: absent (nothing set aside) or a record in the current format.
        return

    condition = decode.refusal.condition
    earlier_format = condition in _earlier_format_conditions(write_gate)
    if spendable:
        blocking.append(LedgerEpochFinding(
            BLOCKING_OPEN_RUN_EARLIER_FORMAT if earlier_format
            else BLOCKING_OPEN_RUN_RECORD_UNREADABLE,
            summary.run_id, condition))
        return
    if not earlier_format:
        # A closed run whose record cannot be read changes nothing about the
        # upgrade: no code path can spend under it either way. Its run record IS on
        # disk — that is how we got here — so this is not the orphaned token.
        retained.append(LedgerEpochFinding(
            RETAINED_UNREADABLE_RUN_NOT_RESUMABLE, ledger.path, condition))
        return
    retained.append(LedgerEpochFinding(
        RETAINED_FINALIZED_V1 if summary.run_state == run_envelope.RUN_STATE_FINALIZED
        else RETAINED_V1_RUN_NOT_RESUMABLE,
        ledger.path, condition))


def _classify_unjoined_records(*, write_gate, led_dir: Path, led_state: str,
                               retained: List[LedgerEpochFinding],
                               matched_record_paths: set) -> None:
    """Every blast-radius record that no run on disk claims.

    These are read and reported rather than skipped, because the alternative is a
    fence that never looks at the records a long-lived project actually has. They
    never block: no run can spend under a window with no run record, under the
    library installed today or the one arriving, so refusing the upgrade over one
    would create a state with no exit — the record cannot be turned back into a run.

    Only names ending in the ledger writer's own declared record suffix are read.
    The same directory holds one zero-byte lock file per record; handing those to
    the decoder produces one unreadable-record finding per window a project has
    ever used."""
    if led_state == "absent":
        return
    try:
        names = sorted(os.listdir(str(led_dir)))
    except OSError:
        retained.append(LedgerEpochFinding(
            RETAINED_RECORDS_NOT_LISTED, str(led_dir),
            "the folder holding this system's blast-radius records could not be "
            "listed; no run on disk can spend under one either way"))
        return
    for name in names:
        if not name.endswith(write_gate.LEDGER_FILE_SUFFIX):
            continue
        path = os.path.join(str(led_dir), name)
        if os.path.abspath(path) in matched_record_paths:
            continue
        decode = write_gate.decode_ledger_file(path, expected_scope=None)
        if decode.decoded:
            continue
        condition = decode.refusal.condition
        retained.append(LedgerEpochFinding(
            RETAINED_V1_WITHOUT_A_RUN_RECORD
            if condition in _earlier_format_conditions(write_gate)
            else RETAINED_UNREADABLE_WITHOUT_A_RUN_RECORD,
            path, condition))


def _earlier_format_conditions(write_gate) -> frozenset:
    """Every refusal condition the decoder produces for an earlier-format record,
    DERIVED from the decoder's own module rather than listed here.

    A list would be a second enumeration of the decoder's conditions and would go
    quietly stale the next time one is added — the wrong direction, since an
    unlisted earlier-format condition would fall through to the unreadable branch
    and change which sentence an operator is handed."""
    return frozenset(
        value for name, value in vars(write_gate).items()
        if name.startswith("LEDGER_REFUSAL_LEGACY_") and isinstance(value, str)
    ) | {write_gate.LEDGER_REFUSAL_SCHEMA_LEGACY_V1}


# ★ THE CLAUSE EVERY REFUSAL CARRIES. It used to sit on ONE of the two shapes, and
# not the one that asked the operator to act. See ledger_epoch_refusal_sentence.
RECORDS_ARE_NOT_TO_BE_DELETED = (
    "Nothing in this system's security folder should be deleted: those files are "
    "the record of what this system changed outside itself.")

# --- One repair per finding ------------------------------------------------
# Findings are grouped by THE REPAIR THAT CLEARS THEM, never by which branch of the
# sentence they happened to fall into. Every group present gets its own clause, so a
# project with one open run AND one unreadable record is told about both instead of
# having the second silently folded into the first.

_GROUP_OPEN_WORK = "open_work"
_GROUP_UNREADABLE_EVIDENCE = "unreadable_evidence"
_GROUP_DAMAGED_RECORD = "damaged_record"
_GROUP_UPDATE_TOOL = "update_tool"

# The order the operator reads them in. This is also the ONE declared list of the
# conditions the sentence knows how to speak about — the group order is derived
# from it rather than spelled a second time.
_CONDITION_ORDER = (
    BLOCKING_OPEN_RUN_EARLIER_FORMAT,
    BLOCKING_OPEN_RUN_RECORD_UNREADABLE,
    BLOCKING_OPEN_RUNS_NOT_ESTABLISHED,
    BLOCKING_RUN_RECORD_UNREADABLE,
    BLOCKING_RUN_RECORD_MISPLACED,
    BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE,
    BLOCKING_SAFETY_CODE_UNAVAILABLE,
)

_REPAIR_GROUP_BY_CONDITION = {
    BLOCKING_OPEN_RUN_EARLIER_FORMAT: _GROUP_OPEN_WORK,
    BLOCKING_OPEN_RUN_RECORD_UNREADABLE: _GROUP_OPEN_WORK,
    BLOCKING_OPEN_RUNS_NOT_ESTABLISHED: _GROUP_UNREADABLE_EVIDENCE,
    BLOCKING_RUN_RECORD_UNREADABLE: _GROUP_UNREADABLE_EVIDENCE,
    BLOCKING_RUN_RECORD_MISPLACED: _GROUP_DAMAGED_RECORD,
    BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE: _GROUP_DAMAGED_RECORD,
    BLOCKING_SAFETY_CODE_UNAVAILABLE: _GROUP_UPDATE_TOOL,
}

_GROUP_ORDER = tuple(dict.fromkeys(
    _REPAIR_GROUP_BY_CONDITION[c] for c in _CONDITION_ORDER))

_FINDING_CLAUSE = {
    BLOCKING_OPEN_RUN_EARLIER_FORMAT: (
        "There is work that was started and has not been closed out: {subjects}. "
        "The record of how much that work has already used is in an earlier "
        "format. The safety code this system has now can read it; a newer version "
        "cannot, which is why an update is held back until the work is closed "
        "out."),
    BLOCKING_OPEN_RUN_RECORD_UNREADABLE: (
        "There is work that was started and has not been closed out: {subjects}. "
        "The record of how much that work has already used could not be read, so "
        "how much of its limit is left cannot be established, and an update is "
        "held back until the work is closed out."),
    BLOCKING_OPEN_RUNS_NOT_ESTABLISHED: (
        "The folder holding this system's record of work that may still be open "
        "could not be read: {subjects}."),
    BLOCKING_RUN_RECORD_UNREADABLE: (
        "A record of work that may still be open could not be read, or is not in "
        "the shape this system writes: {subjects}."),
    BLOCKING_RUN_RECORD_MISPLACED: (
        "A record of work is stored under a name that does not match the work it "
        "says it is, so what is still open cannot be established: {subjects}."),
    BLOCKING_OPEN_RUN_IDENTITY_UNUSABLE: (
        "Work that can still make changes is described by a record this system "
        "cannot make sense of, so the record of how much it has already used "
        "cannot be found: {subjects}."),
    BLOCKING_SAFETY_CODE_UNAVAILABLE: (
        "This system could not load the safety code that the update tool itself "
        "carries, so what is still open cannot be established. The update tool is "
        "at: {subjects}."),
}

_REPAIR_CLAUSE = {
    # Finishing is real. STOPPING IS NOT — see the docstring below.
    _GROUP_OPEN_WORK: (
        "Finish that work using the system exactly as it is now, then run this "
        "update again."),
    # ★ EVERY CLAUSE THAT OFFERS A RESTORE SAYS WHAT THE RESTORE COSTS. The
    # do-not-delete clause below guards the DELETE half only, and a restore reaches
    # the same place by a slower road: these records carry how much of an approved
    # run's allowance has already been spent, that count only ever rises, and an
    # older copy of it hands the spent part back with nothing able to tell that it
    # happened. Offered bare, beside a sentence warning against deletion, a restore
    # reads as the sanctioned safe action. Two operator documents this system ships
    # promise the cost is stated at the moment the restore is offered; the wording
    # here is theirs, so the promise is kept in the one place the operator meets it.
    _GROUP_UNREADABLE_EVIDENCE: (
        "Make those readable — they are inside this system's own security folder "
        "— and run this update again. If one of them is damaged rather than "
        "unreadable, restoring this project's security folder from a backup is "
        "what clears it — but an older copy hands back allowance that was already "
        "used, so treat that as the last way out rather than a clean fix."),
    _GROUP_DAMAGED_RECORD: (
        "This system cannot repair that on its own. If you have a backup of this "
        "project's security folder from before this happened, restoring it will "
        "clear this; then run this update again. An older copy hands back "
        "allowance that was already used, so treat that as the last way out "
        "rather than a clean fix."),
    _GROUP_UPDATE_TOOL: (
        "Refresh the update tool on this machine, then run this update again."),
}

# A condition this module gains WITHOUT a clause of its own still has to reach the
# operator. Silence would hand them a refusal that names nothing to act on, which is
# the same failure as naming an action that does not exist.
_UNNAMED_FINDING_CLAUSE = (
    "Something this system checks before an update could not be established: "
    "{subjects}.")
_UNNAMED_REPAIR_CLAUSE = "Run this update again once that is resolved."


def _named(findings) -> str:
    """The subjects of these findings, in order, without repeats. Capped, and the
    cap is disclosed rather than silent."""
    subjects: List[str] = []
    for finding in findings:
        if finding.subject and finding.subject not in subjects:
            subjects.append(finding.subject)
    return ", ".join(subjects[:5]) + (" and others" if len(subjects) > 5 else "")


def ledger_epoch_refusal_sentence(survey: LedgerEpochSurvey) -> str:
    """The operator-facing refusal. Plain language, names the subjects, names the
    action that clears each finding, and says what was NOT touched.

    ★ IT NAMES NO ACTION THIS SYSTEM CANNOT PERFORM. An earlier draft told the
    operator to finish the open work "or stop it". Finishing is real and a test
    performs it. There is no stop: nothing in the shipped system closes out a run
    that cannot be completed, so half the named repair had no command behind it. An
    operator who is told to do something and cannot find the command improvises, and
    the improvisation available at a folder of safety records is to delete one —
    which clears this fence AND resets the count of what that window has already
    used to zero. That is the reading-zero-when-the-truth-is-more failure this check
    exists to prevent, reached by an operator doing what the system told them to.
    Saying nothing about stopping is defensible and true; naming it is not.

    ★ EVERY REFUSAL CARRIES THE DO-NOT-DELETE CLAUSE. It used to sit on one of two
    shapes, and not the one that asked the operator to act — silence about deletion
    is not the same as a warning against it, and the silent branch was the one that
    sent them looking for something to do.

    ONE REPAIR PER FINDING, not one sentence per branch. The selection used to be
    "is any open run among the findings", so a single open run routed EVERY finding
    into the open-run sentence: a run record that could not be read was named as
    work that had been started, and the repair that fits it was suppressed
    entirely. Telling an operator to close out a run when the actual problem is that
    a folder is unreadable is the class of instruction this project bans — the one
    that cannot work for the state it is handed to — and choosing per branch
    produced exactly that whenever the two arrived together. Findings are grouped by
    the repair that CLEARS them, and every group present gets its own clause.

    NO CLAIM ABOUT WHAT THIS PARTICULAR UPDATE DELIVERS. An earlier draft said the
    update "would replace the safety code that is keeping track of it", which this
    function cannot know: it is not given the target and not every version carries
    that code. What it says instead is true of the records themselves — the format
    they are in, and which readers can read it — and true whatever the target turns
    out to be."""
    by_condition = {}
    for finding in survey.blocking:
        by_condition.setdefault(finding.condition, []).append(finding)

    parts = ["this update is held back. Nothing was changed."]
    for group in _GROUP_ORDER:
        clauses = [
            _FINDING_CLAUSE[condition].format(
                subjects=_named(by_condition.pop(condition)))
            for condition in _CONDITION_ORDER
            if _REPAIR_GROUP_BY_CONDITION[condition] == group
            and condition in by_condition
        ]
        if clauses:
            parts.extend(clauses)
            parts.append(_REPAIR_CLAUSE[group])
    leftover = [f for findings in by_condition.values() for f in findings]
    if leftover:
        parts.append(_UNNAMED_FINDING_CLAUSE.format(subjects=_named(leftover)))
        parts.append(_UNNAMED_REPAIR_CLAUSE)
    parts.append(RECORDS_ARE_NOT_TO_BE_DELETED)

    # THE COUNT IS OF RECORDS, and the claim made about them is the one property
    # every retained class shares. An earlier draft said they "belong to runs that
    # are already closed", which is true of only one of the four classes; measured
    # on a real operator estate with its run records withheld, that sentence would
    # have told an operator something false about all fifteen of their records.
    records = [f for f in survey.retained
               if f.condition != RETAINED_RECORDS_NOT_LISTED]
    retained_note = ""
    if records:
        retained_note = (
            f" {len(records)} other blast-radius record(s) were checked and left "
            "exactly as they are — nothing can resume the work they belong to.")
    if len(records) != len(survey.retained):
        retained_note += (" Some records could not be listed and were not "
                          "examined.")
    return " ".join(parts) + retained_note
