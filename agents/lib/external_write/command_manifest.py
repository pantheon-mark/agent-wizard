"""The operator-invocable command manifest (Task C1, Cut 1.1 Cluster C / F-78).

Why this exists
----------------
During the estate dogfood run, a non-technical operator could not run the
emitted verify/scan/self-QA tools: they were blocked by Claude Code's
auto-mode permission classifier, needed interpreter-hunting, or required a
hand-authored python one-liner to drive. F-78's fix is a settings-allowlist
(Task C2's `.claude/settings.json` `permissions.allow`) plus a PreToolUse
auto-approve hook (Task C2) plus an operator-facing blast-radius disclosure
(Task C3/C4) -- and every one of those three consumers needs the SAME
answer to one question: is THIS command read-only (safe to run without
interrupting the operator) or a live write (must always ask)?

This module is that single source. It classifies every operator-invocable
command this project ships by ROLE, not by a hardcoded per-vendor/per-op-kind
name -- "capability_invariants" and "bulk-review" mean the same thing in a
Gmail-backed project or an Acme-CRM-backed one; only the concrete script
underneath varies. Task C2 (settings-allowlist + PreToolUse hook) and Task C3
(the `bulk-verify`/`status` command this manifest reserves a slot for below)
both read this module rather than re-deriving their own classification --
exactly the same "one canonical source, every consumer reads it, none
re-implements it" discipline `capability_invariants.py`'s own checks
already follow for the primitives THEY compose.

The one invariant that matters most: allowlist eligibility
------------------------------------------------------------
A `live_write` command must NEVER be allowlist-eligible. `is_allowlist_eligible`
below is the single predicate every consumer must call -- it is computed FRESH
from `command_class` + `writes_external` every time, never a stored per-entry
boolean a manifest author (or a careless future edit) could flip independently
of the fields that actually describe the command's behavior. See that
function's own docstring for exactly why this holds even for a malformed or
duck-typed entry that does not go through `CommandEntry.__post_init__`'s own
construction-time guard.

Stdlib only -- no third-party dependencies. Ships into the operator's own
runtime, `agents/lib/external_write/`, alongside every other module this
package's docstrings describe as "ships into the operator's own runtime".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# The command classes, and what each one MEANS AS PRACTISED -- written down here
# because the practised meaning is narrower than the label, and the next person
# should not have to re-derive it from a sweep of the entries the way it was
# derived when the fourth class was added.
#
#   READ_ONLY       Changes NOTHING in the operator's project. Measured over
#                   every entry carrying this class at the time the fourth class
#                   was added: none of them writes into the project at all (two
#                   contain no write call whatsoever, one opens files read-only,
#                   and one writes exclusively inside an isolated temporary copy
#                   of the project that it then discards). That is the standard
#                   a new READ_ONLY entry has to meet -- "it only writes things
#                   that do not matter much" is a different claim and belongs in
#                   PROJECT_LOCAL_WRITE below.
#   READ_ONLY_PII   As READ_ONLY, but its output can surface personal data, so a
#                   consumer may want to treat where that output goes with more
#                   care. Same eligibility as READ_ONLY.
#   LIVE_WRITE      MUST ALWAYS ASK. Either it can write to an external system,
#                   or it acts on the AUTHORIZATION path -- it records the
#                   operator's own decision, or it removes what was holding a
#                   live write back. An entry in this class must also declare
#                   writes_external=True (see `CommandEntry.__post_init__`), and
#                   several entries do so for the authorization reason rather
#                   than because they touch a vendor; each says so at its own
#                   comment. Over-stating risk here costs a prompt, and
#                   under-stating it costs the operator's authority.
#   PROJECT_LOCAL_WRITE
#                   Writes ONLY inside the operator's own project, never to an
#                   external system, and authorizes nothing. It is not READ_ONLY,
#                   because it changes files; it is not LIVE_WRITE, because
#                   nothing it does reaches a vendor or records a decision, and
#                   forcing it into that class would mean declaring
#                   writes_external=True about a command that provably writes
#                   nothing external -- a false statement in the one field the
#                   eligibility predicate is built to keep honest.
#
#                   It is NOT allowlist-eligible, and note HOW: by being absent
#                   from `_ELIGIBLE_CLASSES` below, not by a rule written for it.
#                   `is_allowlist_eligible` allows only the classes it was told
#                   to allow, so a class nobody has thought about is refused --
#                   forgetting is the safe direction. A future class gets the
#                   same treatment for free.
#
# The first three were the locked design (Cut 1.1 Cluster C plan, Task C1).
# PROJECT_LOCAL_WRITE amends that design deliberately, on the build lead's
# ruling, because a command this manifest had to classify fitted none of them.
# ---------------------------------------------------------------------------
READ_ONLY = "read_only"
READ_ONLY_PII = "read_only_pii"
LIVE_WRITE = "live_write"
PROJECT_LOCAL_WRITE = "project_local_write"

_VALID_CLASSES = frozenset({READ_ONLY, READ_ONLY_PII, LIVE_WRITE, PROJECT_LOCAL_WRITE})
#: Deliberately NOT every valid class. A class that is not named here is
#: ineligible without anything being written to make it so.
_ELIGIBLE_CLASSES = frozenset({READ_ONLY, READ_ONLY_PII})

#: The operator's own re-run of the upgrade safety check.
#:
#: ONE SPELLING FOR EVERY CONSUMER IN THIS PACKAGE, AND NOT MORE THAN THAT --
#: the bound is stated because the wider claim would be false and would invite
#: exactly the edit it is meant to prevent. Inside this package the check that
#: names this command as a repair IMPORTS it from here rather than typing it
#: again, for the same reason the routing check takes its repair from the one
#: renderer that owns it and the take-an-approval-back command is imported
#: rather than re-typed: a named repair spelled twice is how a refusal comes to
#: name a command that no longer exists.
#:
#: ★ OUTSIDE THIS PACKAGE THE COMMAND IS ALSO SPELLED BY HAND, AND CHANGING THIS
#: CONSTANT ALONE WILL NOT MOVE THOSE. Whoever edits this must move them too, or
#: they will go on naming the old command while this one names the new. They are
#: named by SYMBOL rather than by line, because a line number written down here
#: is wrong the next time anything above it is edited:
#:
#:   * the upgrade CLI's ``_run_reconcile_best_effort`` -- the note printed when
#:     the safety check could not finish;
#:   * the reconcile engine's ``record_capability_compatibility_state`` -- the
#:     re-run clause of the durable entry for a pass that recorded nothing;
#:   * the reconcile engine's ``record_reconcile_incomplete`` -- the same, for a
#:     pass that did not finish.
#:
#: Those three are operator-facing. Instrument, so this can be re-measured rather
#: than trusted: ``/usr/bin/grep -rn`` for the command text over the toolkit and
#: this package, excluding tests and released bundle snapshots; that search also
#: returns one docstring and one comment, which carry no operator-facing claim.
#:
#: They are deliberately NOT converted to import this constant, and the reason is
#: worth writing down: they live on the far side of the toolkit / operator-runtime
#: boundary, and making toolkit code depend on a module that ships INTO an
#: operator's project -- where it can be edited -- would put the authority for
#: what the command is inside the thing being repaired.
#:
#: This is the shim on the operator's PATH, not a project-relative script, which
#: is why it does not share the `python3 agents/lib/...` shape of the entries
#: around it: the tool that runs it is installed alongside the project, not
#: inside it.
RECONCILE_COMMAND = "wizard reconcile"

#: The manifest name for the entry carrying that command. A consumer that wants
#: the entry asks `find_command(RECONCILE_COMMAND_NAME)` rather than matching on
#: the prefix text, so the lookup does not break when the invocation changes.
RECONCILE_COMMAND_NAME = "reconcile"


class CommandManifestError(ValueError):
    """Raised when a manifest entry's own declared fields are not well-formed
    (an unrecognized `command_class`, or a `live_write` entry that does not
    also declare `writes_external=True`) -- caught at construction time,
    never silently accepted. See `CommandEntry.__post_init__`."""


@dataclass(frozen=True)
class CommandEntry:
    """One operator-invocable command's classification.

    name:            the logical command role (e.g. "capability_invariants",
                      "bulk-review") -- op-kind-agnostic; the same name means
                      the same role in every emitted project regardless of
                      which vendor/capability the underlying script targets.
    command_prefix:  the invocable command-line prefix a consumer (Task C2's
                      settings-allowlist / PreToolUse hook) matches against.
                      For a fixed, always-shipped lib script this is the real,
                      literal prefix (verified against this project's own
                      emitted CLI entrypoints -- see the module docstring's
                      cross-references below). For a per-capability-generated
                      command (the live-write role, whose concrete script name
                      is decided per capability at scaffold time) this is a
                      representative, documented shape, not a literal
                      standing invocation -- Task C2 never needs to MATCH a
                      live_write prefix to grant an allow-rule (a live_write
                      command is never allow-eligible in the first place; see
                      `is_allowlist_eligible`), so a representative shape is
                      sufficient here.
    command_class:   one of READ_ONLY / READ_ONLY_PII / LIVE_WRITE.
    writes_external: True iff running this command can perform a live write to
                      an external system (a vendor mailbox, a sheet, ...).
    allowed_outputs: plain-language description(s) of what this command may
                      print/produce -- the same disclosure Task C3/C4's
                      operator-facing blast-radius text reads from, so that
                      text is never hand-authored out of sync with what the
                      manifest actually classifies.
    """

    name: str
    command_prefix: str
    command_class: str
    writes_external: bool
    allowed_outputs: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.command_class not in _VALID_CLASSES:
            raise CommandManifestError(
                f"command {self.name!r} declares command_class={self.command_class!r}, "
                f"which is not one of {sorted(_VALID_CLASSES)}"
            )
        # A live_write entry must also honestly declare writes_external=True --
        # the two fields describe the same underlying fact (this command can
        # perform a real external write) and must agree. This is a
        # construction-time hardening layer, not the thing that actually makes
        # eligibility safe: is_allowlist_eligible below denies a live_write
        # command regardless of writes_external's value, and denies a
        # writes_external=True command regardless of command_class's value --
        # see that function's own docstring for why the predicate itself, not
        # this guard, is the load-bearing invariant.
        if self.command_class == LIVE_WRITE and not self.writes_external:
            raise CommandManifestError(
                f"command {self.name!r} is declared command_class=live_write but "
                "writes_external is False -- a live-write command must also "
                "declare writes_external=True (fix this manifest entry)."
            )


def is_allowlist_eligible(entry) -> bool:
    """The ONE predicate every consumer of this manifest -- Task C2's
    settings-allowlist build, Task C2's PreToolUse auto-approve hook, and the
    operator-facing blast-radius disclosure -- must call to decide whether a
    command may ever be auto-approved. Never re-derive this logic at the call
    site; read this function.

    `entry` only needs `.command_class` and `.writes_external` attributes (a
    `CommandEntry`, or any duck-typed object with those two fields) -- this is
    deliberate: the guarantee below must hold even for an entry that never
    passed through `CommandEntry.__post_init__`'s construction-time guard.

    By construction, NOT a stored per-entry flag:
      * `entry.command_class not in {read_only, read_only_pii}` alone is
        sufficient to return False -- a `live_write` entry is excluded here
        regardless of what its own `writes_external` field says (even a
        malformed entry that somehow carries command_class=live_write with
        writes_external=False -- impossible to construct as a real
        `CommandEntry` per `__post_init__`, but not impossible for an
        arbitrary duck-typed object -- still resolves ineligible).
      * `entry.writes_external` being True alone is ALSO sufficient to return
        False -- a mistakenly-mislabeled entry (command_class=read_only but
        writes_external=True) is excluded here too, regardless of its class.
    There is no single field whose value alone GRANTS eligibility; both
    conditions must hold, and either one alone is enough to deny it. This is
    what makes "you cannot mark a live-write command allowlist-eligible" true
    of the predicate itself, not merely of well-behaved manifest authoring.
    """
    return entry.command_class in _ELIGIBLE_CLASSES and not entry.writes_external


# ---------------------------------------------------------------------------
# Baseline commands (Task C1). Every prefix below for an ALREADY-SHIPPED
# lib script is the real, verified invocation this project's own skills
# already document (see skills/next-phase.md, skills/rebuild-paused-
# capability.md, and each module's own "CLI entrypoint" docstring section) --
# not invented here. `bulk-review` is the estate dogfood's own name for the
# scan/review role (F-78's "runner.py bulk-review (scan)"); this project's
# real equivalent for that role is `scan.py`, the AST bypass scanner. Kept
# distinct from `capability_invariants`/`capability_health` (this project's own
# additional read-only self-QA commands) so the manifest covers every
# operator-invocable read-only tool, not only the ones the plan named.
#
# `bulk-verify` (Task C3, forthcoming): reserved here, read_only, so Task C2's
# allowlist and Task C3's actual implementation agree on the same prefix from
# the start -- Task C3 must build `bulk_verify.py` at the path named below,
# not invent its own.
#
# `bulk-apply --target live` represents the live-write role every scaffolded
# capability's own `run_approved`/`run_bulk_approved` entrypoint exposes (see
# scripts/lib/capability_code_scaffold.py's rendered `target: str = "live"`
# parameter) -- the concrete script name is decided per capability at scaffold
# time, so `command_prefix` here is representative, not a literal standing
# invocation (see `CommandEntry.command_prefix`'s own docstring for why that is
# sufficient: a live_write entry is never allow-eligible, so nothing needs to
# prefix-match it to grant an allow-rule).
#
# `operator-acceptance` is the paste-safe operator-acceptance entrypoint
# (`operator_acceptance.py`'s CLI, V15-2): the single-line command that flips a
# capability's descriptor to live-authorized. It is a LIVE_WRITE entry
# (`writes_external=True`) precisely because that flip authorizes real external
# writes -- so it is never allow-eligible and always prompts. It is enumerated
# here so the manifest covers the operator's real acceptance invocation, not
# only the read-only self-QA tools; nothing needs to prefix-match it.
#
# `trial-recovery` is the operator's exit from an interrupted trial
# (`trial_recovery.py`'s CLI): it brings every possibly-outstanding unit of a
# crashed trial back to its prior state and confirms it by reading the real
# surface. LIVE_WRITE / writes_external=True, for the same reason
# `operator-acceptance` is -- it issues the registered adapter's own `undo_one`
# against the operator's real record, so it is never allow-eligible and always
# prompts. That is the correct posture even though the write it performs is a
# RESTORE: an absolute-state restore is still a real external write, it consumes
# a rate/ledger slot, and it appears in the vendor's own audit log. Classifying
# a restore as read-only because its intent is benign is exactly the kind of
# by-intent reasoning this manifest exists to replace with by-behaviour
# reasoning.
#
# `acknowledge-writer` is the operator's only sanctioned exit from a flagged writer
# the rebuild flow cannot rewrite -- a file that needs a person. Until this entry
# existed the exit existed only as a Python function, so a real, tested way out was
# named by nothing an operator or their assistant reads. It is LIVE_WRITE /
# writes_external=True, so it is never allow-eligible and always prompts.
#
# That classification needs stating precisely, because taken literally the command
# performs NO external write: it appends a record to a local JSON file under
# security/. It is classified live-write for the same reason `operator-acceptance`
# above is -- what it does is on the AUTHORIZATION path: it removes the last thing
# holding live-enable back for the whole project. And there is a second reason that
# applies to this command alone: the record it writes IS the operator's consent, in
# their own words. An allow-eligible entry would let an agent record an operator's
# accepted-risk decision without ever asking them, which is forged consent, not a
# convenience. This manifest has no fourth class for "writes a local consent record
# and must never be auto-approved"; LIVE_WRITE is the conservative fit, and
# over-stating RISK is the safe direction here (it costs a prompt), where
# understating it would cost the operator's authority.
#
# `repudiate-acceptance` is the operator taking an approval BACK
# (`acceptance_repudiation.py`'s CLI): it switches a capability off, puts their withdrawal on
# record in the acceptance log, and queues a fresh trial. LIVE_WRITE / writes_external=True.
#
# Same two reasons as `acknowledge-writer` above, and they are worth stating rather than
# inheriting. Taken literally the command performs no external write -- it edits a local
# descriptor file and appends a local log line. It is classified live-write because it acts on
# the AUTHORIZATION path (it is the inverse of `operator-acceptance`, which is enrolled here for
# exactly that reason), and because what it records IS the operator's decision, in their own
# words. An allow-eligible entry would let an agent record a withdrawal the operator never made
# -- and, symmetrically, the same surface an agent could use to record one they did not want.
# Over-stating risk here costs a prompt; understating it costs the operator's authority.
#
# `trial-run` is the operator's way IN to the trial protocol (`trial_executor.py`'s
# CLI): it carries one change a capability proposes through on the operator's real
# record, checks it landed, puts it back, checks it came back, and writes what it
# observed as the evidence the acceptance step requires. LIVE_WRITE /
# writes_external=True, for the same reason `trial-recovery` is -- it issues the
# registered adapter's own `apply_one` and `undo_one` against the operator's real
# record, so it is never allow-eligible and always prompts.
#
# That classification needs stating precisely for this one, because the argument
# for a softer class is available and wrong: a trial ALWAYS reverts, so its net
# effect on the record is nothing. What it does on the way there is two real
# external writes per unit, each consuming a rate/ledger slot and each appearing
# in the vendor's own audit log -- and between them a window in which the
# operator's record IS changed. Classifying it by its intended net effect instead
# of its behaviour is precisely the by-intent reasoning this manifest exists to
# replace, and it is the same call already made for `trial-recovery`'s restore.
#
# `record-trial-declaration` is the operator saying a capability may be TRIALLED
# (`capability_registration.py`'s trial-declaration mode): it records, on the operator's
# own words, that a capability may undergo a real bounded write to the live record which
# is then put back. LIVE_WRITE / writes_external=True.
#
# Same two reasons as `acknowledge-writer` and `repudiate-acceptance`, and stated rather
# than inherited. Taken literally it performs no external write -- it adds a declaration to
# a local descriptor file. It is classified live-write because it sits on the AUTHORIZATION
# path (it is the declaration a bounded live write is authorized against, and without it
# the gate refuses), and because what it records IS the operator's decision, in their own
# words. An allow-eligible entry would let an agent declare a capability trialable without
# ever asking them -- forged consent, at the surface that authorizes a real change to the
# operator's own record.
#
# The prefix names the MODULE, not the mode, so it also covers that module's other
# operator-invocable mode (landing a capability's first declaration), which writes the same
# trust file and was previously unclassified. Over-stating risk costs a prompt; understating
# it costs the operator's authority.
#
# `reconcile` is the operator's own re-run of the upgrade safety check against the
# version they already have (no apply, and no newer version needed). It is enrolled
# because a refusal now NAMES it: a capability's recorded structural check is tied to
# that capability's exact bytes, so editing the capability -- the ordinary case,
# since editing it is the point -- retires the check, and the way back is to run it
# again. A refusal that names a command belongs in the manifest of commands this
# project has, or nothing records what that command is allowed to do.
#
# PROJECT_LOCAL_WRITE / writes_external=False, and the classification was measured
# rather than reasoned. Run against a copy of a real operator project it added or
# changed FOUR files -- this project's record of that check, an impact notice, a
# withdrawn-claim correction, and the pending-migration queue -- so READ_ONLY would
# be false of it, and would also hand it a standing auto-approval. It reaches no
# external system, records no operator decision, and authorizes nothing, so
# LIVE_WRITE would be false of it in the other direction, and the class demands
# writes_external=True, which this command cannot honestly declare. What it writes
# is this project's own machine-kept state.
#
# On the direction of what it changes, stated as what was measured rather than as a
# guarantee: across the 91 functions its entry point reaches inside its own module,
# nothing sets a capability's `accepted` flag to true (one sets it to FALSE), and
# the single marker-deleting site is a legacy-identity migration whose own comment
# records that it deliberately leaves a marker in place rather than silently
# un-pausing a writer. That instrument does not follow calls into other modules, so
# read it as a measured direction of travel, not as proof that nothing anywhere can
# lift a block -- this command does clear blocking entries of its own once the
# condition behind them is repaired, which is the whole point of naming it as a
# repair.
#
# Not allowlist-eligible, by omission from `_ELIGIBLE_CLASSES` rather than by a rule
# aimed at it -- see that constant and `is_allowlist_eligible`. So this command
# always asks, which is the right side to err on for a command that edits the
# project, and it costs one prompt on a step the operator has just been told to
# take.
#
# The prefix is the `wizard` shim as an operator types it, not a project-relative
# script: unlike every entry above, the tool that runs it is installed alongside the
# project rather than inside it. Its prefix is taken from `RECONCILE_COMMAND` rather
# than typed here, and so is the in-package check that names this command as a repair:
# one spelling for every consumer in this package. THAT BOUND IS THE PACKAGE, NOT THE
# TREE -- outside it the same command is spelled by hand, and editing the constant will
# not move those spellings. Before changing the prefix, read `RECONCILE_COMMAND`'s own
# block above: it names the outside carriers and states the instrument to re-measure
# them with. Deliberately not restated here -- a second enumeration is a second thing
# that has to be kept true.
#
# `trial-recovery`'s prefix -- naming its subject, because the paragraphs above are
# about a different entry -- is hand-spelled here, like the five above, rather than
# imported from `trial_recovery.RECOVERY_ENTRYPOINT_REL`: this module is loaded by the
# settings-allowlist build and the PreToolUse hook, and importing it from here
# would pull the whole recovery stack (the adapter registry, the read facade, the
# trial executor) into those paths for a string. The agreement is pinned at build
# time instead -- see test_command_manifest's
# `test_the_enrolled_prefix_agrees_with_the_modules_own_constant`, which fails if
# the two ever diverge.
# ---------------------------------------------------------------------------
#: The session-start health read, and the ONE spelling of it for any module in this
#: package that has to tell an operator to run it.
#:
#: WHY IT IS DECLARED HERE rather than in ``capability_health`` itself, which is where
#: it would naturally live: ``lifecycle_state`` names this command in the re-trial
#: entry's own next-step text, and ``capability_health`` imports ``lifecycle_state`` at
#: module scope -- so the constant cannot live in the module it points at without making
#: that import a cycle. This module imports NOTHING from the package (it is a leaf by
#: construction, so any module may import it), and it already owns the prefix half.
#: ``capability_health`` re-exports it and asserts, in its own tests, that its own
#: ``--overall`` flag really is a token of it -- the pin that fails on drift, which is the
#: only thing that makes a spelling in two files safe.
HEALTH_COMMAND_PREFIX = "python3 agents/lib/external_write/capability_health.py"
#: The full invocation an operator is told to run: the project root, then the composite
#: session-start status. The flag is spelled here and pinned against
#: ``capability_health.CLI_FLAG_OVERALL`` by test, never assumed to agree.
HEALTH_OVERALL_COMMAND = HEALTH_COMMAND_PREFIX + " . --overall"

BASELINE_COMMANDS: Tuple[CommandEntry, ...] = (
    CommandEntry(
        name="capability_invariants",
        command_prefix="python3 agents/lib/external_write/capability_invariants.py",
        command_class=READ_ONLY,
        writes_external=False,
        allowed_outputs=(
            "a plain-language structural pass/fail report for one capability, to stdout",
        ),
    ),
    CommandEntry(
        name="capability_health",
        command_prefix=HEALTH_COMMAND_PREFIX,
        command_class=READ_ONLY,
        writes_external=False,
        allowed_outputs=(
            "a plain-language capability health report (JSON) to stdout",
        ),
    ),
    CommandEntry(
        name="bulk-review",
        command_prefix="python3 agents/lib/external_write/scan.py",
        command_class=READ_ONLY,
        writes_external=False,
        allowed_outputs=(
            "a structural safety-scan violation report to stdout",
        ),
    ),
    CommandEntry(
        name="bulk-verify",
        command_prefix="python3 agents/lib/external_write/bulk_verify.py",
        command_class=READ_ONLY,
        writes_external=False,
        allowed_outputs=(
            "reconciled totals + recoverability, from durable records only "
            "(Task C3 builds this command against this reserved prefix)",
        ),
    ),
    CommandEntry(
        name="bulk-apply --target live",
        command_prefix="python3 agents/<capability>.py bulk-apply --target live",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="operator-acceptance",
        command_prefix="python3 agents/lib/external_write/operator_acceptance.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="trial-recovery",
        command_prefix="python3 agents/lib/external_write/trial_recovery.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="trial-run",
        command_prefix="python3 agents/lib/external_write/trial_executor.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="acknowledge-writer",
        command_prefix="python3 agents/lib/external_write/writer_acknowledgement.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="repudiate-acceptance",
        command_prefix="python3 agents/lib/external_write/acceptance_repudiation.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    # The operator's terminal KEEP-DISABLED decision about a capability whose approval was
    # revoked for a CONSENT reason. LIVE_WRITE for the authorization reason, not because it
    # touches a vendor: what it writes is a record of the operator's own decision, and this
    # class means "must always ask". It switches nothing on -- it records a decision to leave
    # a capability switched off -- but under-stating a command that writes consent costs the
    # operator's authority, which is the trade this class's own comment settles.
    CommandEntry(
        name="keep-capability-disabled",
        command_prefix="python3 agents/lib/external_write/capability_keep_disabled.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    # The operator's explicit request to BEGIN EARNING a capability's approval back -- the
    # other half of the same decision the entry above settles the other way. Same class, and
    # for the same reason: what it writes is a record of the operator's own decision, and
    # LIVE_WRITE means "must always ask". It switches nothing on and grants no live authority
    # -- what a recorded request permits is that reconciliation may stop re-asserting a pause,
    # and only where the enforced policy proves ordinary live execution still requires an
    # accepted descriptor. Under-stating a command that writes consent costs the operator's
    # authority, which is the trade this class's own comment settles.
    CommandEntry(
        name="begin-capability-reapproval",
        command_prefix="python3 agents/lib/external_write/capability_reapproval.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    # Settling an imported conflict between the two decisions above -- the only exit from a
    # state where both were found binding at once and neither can be shown to have come first.
    # LIVE_WRITE for the same authorization reason as its two siblings: what it writes is a
    # record of the operator's own decision, and this class means "must always ask". It switches
    # nothing on either way -- choosing the re-approval direction records a request, exactly as
    # the entry above does, and grants no live authority. IT MUST BE HERE RATHER THAN
    # UNCLASSIFIED: the reducer RENDERS this command to the operator as the way out of that
    # state, and this manifest feeds the allowlist build and the pre-invocation hook, so a
    # command that is rendered and not enrolled is a repair the operator is told to perform and
    # is then prevented from performing.
    CommandEntry(
        name="resolve-capability-decision-conflict",
        command_prefix="python3 agents/lib/external_write/operator_decision_log.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name="record-trial-declaration",
        command_prefix="python3 agents/lib/external_write/capability_registration.py",
        command_class=LIVE_WRITE,
        writes_external=True,
        allowed_outputs=(),
    ),
    CommandEntry(
        name=RECONCILE_COMMAND_NAME,
        command_prefix=RECONCILE_COMMAND,
        command_class=PROJECT_LOCAL_WRITE,
        writes_external=False,
        allowed_outputs=(
            "a plain-language report of what the safety re-check found, to stdout",
            "this project's own record of which capabilities have had their "
            "structural check done, and what it said",
            "this project's own list of things queued for repair, and its notes "
            "about what the re-check found",
            "switch-offs: it can stop a mechanism from writing externally, and it "
            "can clear a hold it put there itself once the cause is fixed",
        ),
    ),
)


def find_command(name: str, commands: Tuple[CommandEntry, ...] = BASELINE_COMMANDS) -> Optional[CommandEntry]:
    """The `CommandEntry` named `name` in `commands` (default: the shipped
    `BASELINE_COMMANDS`), or `None` if no entry carries that name. Linear scan
    over a handful of entries -- no index worth maintaining at this size."""
    for entry in commands:
        if entry.name == name:
            return entry
    return None


def allowlist_eligible_prefixes(commands: Tuple[CommandEntry, ...] = BASELINE_COMMANDS) -> Tuple[str, ...]:
    """The `command_prefix` of every entry in `commands` for which
    `is_allowlist_eligible` is True, in manifest order. Task C2's
    settings.json `permissions.allow` build reads THIS -- it must never
    re-derive eligibility itself (see `is_allowlist_eligible`'s own
    docstring)."""
    return tuple(entry.command_prefix for entry in commands if is_allowlist_eligible(entry))


def manifest_as_dicts(commands: Tuple[CommandEntry, ...] = BASELINE_COMMANDS) -> list:
    """A plain, JSON-serializable projection of `commands` -- a list of dicts
    keyed exactly per the locked design (`class`, `writes_external`,
    `allowed_outputs`, plus `name` and `command_prefix`). This is how a
    non-python consumer (Task C2's `.sh` PreToolUse hook) reads this manifest:
    `python3 -c "import json, command_manifest as m; print(json.dumps(m.manifest_as_dicts()))"`
    -- the same python3-subprocess convention `receipt_gate.sh` already uses
    for its own decision logic, rather than maintaining a second, independently
    -driftable copy of this data as a static file on disk."""
    return [
        {
            "name": entry.name,
            "command_prefix": entry.command_prefix,
            "class": entry.command_class,
            "writes_external": entry.writes_external,
            "allowed_outputs": list(entry.allowed_outputs),
            "allowlist_eligible": is_allowlist_eligible(entry),
        }
        for entry in commands
    ]
