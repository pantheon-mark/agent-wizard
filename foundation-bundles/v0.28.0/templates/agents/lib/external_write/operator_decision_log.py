"""THE ONE AUTHORITY for what the operator has decided about a capability staying off.

Why this module exists, in one paragraph
----------------------------------------
Two operator decisions used to live in two independent files with two independent readers. The
terminal "leave it switched off" decision was read only by the health surface; the "I want to earn
it back" request was read only by reconciliation. Neither reader read the other store, and neither
store defined supersession over the other -- so both records could bind to one capability at once
and each surface answered from its own half. A mechanism that released a deny marker on the
strength of the re-approval record alone was deleted from this package for exactly that reason.
Deleting the consumer removed the symptom; it did not make the two stores one decision.

The line this module holds
---------------------------
**One append-only log of operator decisions, one reducer, and one typed view.** Every consumer
reads the view. No consumer re-derives a direction from records, because two implementations of one
authorization decision is the shape this package keeps finding at the bottom of its defects.

SEVEN STATES, AND EACH PAIR IS DISTINCT FOR A MEASURED REASON
--------------------------------------------------------------
``NONE`` -- the log is established and this capability has no decision.

``KEEP_DISABLED`` / ``REAPPROVAL_REQUESTED`` -- a binding decision in one direction.

``CONFLICT`` -- an imported legacy pair whose direction cannot be established. The old stores carry
no reliable total order, so comparing their timestamps would FABRICATE a direction. And the
restrictive branch is not available as a tiebreak either: the terminal decision has no programmatic
reversal anywhere, so choosing it from ambiguous evidence would be a machine making an irreversible
decision on the operator's behalf about the one thing the ambiguity is -- which direction they last
expressed. ``CONFLICT`` is the option that is both safe and reversible: the capability stays off and
the operator still decides.

``REDECISION_REQUIRED`` -- readable, well-formed log whose latest direction NO LONGER BINDS. This is
the state that prevents a silent revival: when the latest event is invalidated the reducer must
never fall back to an older one, because an older event is a decision the operator did not re-make.

``UNREADABLE`` -- the log exists and cannot be trusted. It must never read as ``NONE``: a broken
store and an undecided capability are opposite facts.

``NOT_ESTABLISHED`` -- no log exists yet. Distinct from ``UNREADABLE`` on purpose, and the
distinction is the one thing that decides whether falling back to the legacy stores is legitimate.
Collapsing the two would make that fallback either impossible or accidental.

TRUSTWORTHY AND NORMAL-STATUS-ALLOWED ARE DIFFERENT QUESTIONS
-------------------------------------------------------------
``trustworthy`` asks "may this log be used as the authority?" -- false for ``NOT_ESTABLISHED`` as
well as for a broken log, because an authority that does not exist cannot answer.

``normal_status_allowed`` asks "should this withhold the project's ordinary status?" -- and it is
withheld ONLY for a log that exists and is broken. **An absent log must not withhold it**, because
every project installed before this log existed has an absent one, and a check that turns every
installed project red is the check that bricks everything. A ``CONFLICT`` does not withhold it
either: one legacy import must not turn a whole project red.

What this module deliberately does NOT do
------------------------------------------
It does not switch anything on. It does not clear a marker. It does not decide anything -- it
reports what the operator decided, and refuses when it cannot establish that. Nothing here is a
path by which a capability becomes runnable.

Fail-closed, and validation happens before the lock
----------------------------------------------------
Shape checks VALIDATE and never coerce: a caller passing a string where a list belongs is refused
rather than exploded into its characters, because that coercion silently shrinks a set at a
safety-relevant surface. They run outside the lock so a malformed request never makes another
writer wait and never reaches a point where a partial write is conceivable.

Stdlib only.
"""

import json
import os
import shlex
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

# sys.path bootstrap (mirrors ``capability_keep_disabled.py`` / ``capability_reapproval.py``): the
# operator runs this file directly from the project root, which puts THIS directory on
# ``sys.path`` rather than its parent. Without it the printed command could not import its own
# package, and nothing noticed, because the tests imported the module instead of running it.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in sys.path:
        sys.path.insert(0, _pkg_parent)

from external_write import durable_write  # noqa: E402

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - POSIX only; the lock below fails closed
    _fcntl = None


__all__ = [
    "OperatorDecisionLogError",
    "OperatorDecisionView",
    "LOG_REL",
    "RESOLUTIONS_REL",
    "conflict_exit_text",
    "changed_mind_text",
    "effect_of_recording_text",
    "decision_owed_again_text",
    "SCHEMA",
    "EVENT_KEEP_DISABLED",
    "EVENT_BEGIN_REAPPROVAL",
    "EVENT_LEGACY_CONFLICT_DETECTED",
    "EVENT_LEGACY_DECISION_IMPORTED",
    "EVENT_CONFLICT_RESOLVED",
    "STATUS_OK",
    "STATUS_ABSENT",
    "STATUS_UNREADABLE",
    "STATUS_MALFORMED",
    "DECISION_NONE",
    "DECISION_KEEP_DISABLED",
    "DECISION_REAPPROVAL_REQUESTED",
    "DECISION_CONFLICT",
    "DECISION_REDECISION_REQUIRED",
    "DECISION_UNREADABLE",
    "DECISION_NOT_ESTABLISHED",
    "SOURCE_LOG",
    "SOURCE_LEGACY",
    "decision_for",
    "project_decisions",
    "ProjectDecisionsView",
    "UNAVAILABLE",
    "establish_log",
    "append_events",
    "reduce_for",
    "legacy_conflict_event",
    "legacy_decision_event",
    "conflict_resolution_event",
    "parse_conflict_resolution_args",
    "resolve_conflict",
    "USAGE",
    "CONFIRMATION_PLACEHOLDER",
    "main",
]


LOG_REL = "security/capability_consent_decisions.json"
_LOCK_REL = "security/.capability_consent_decisions.lock"
SCHEMA = "capability-operator-decision-log/v1"

#: Settlements of a conflict between the two older stores, for a project with no log -- which is
#: every installed one. SEPARATE FROM THE LOG ON PURPOSE: both decision commands still write only
#: the older stores, and those stop being read the moment the log exists, so creating the log as a
#: side effect of settling one conflict would make every LATER decision invisible. A settlement
#: binds to the exact pair of records it settled, so any newer answer un-binds it.
RESOLUTIONS_REL = "security/capability_decision_conflict_resolutions.json"
RESOLUTION_SCHEMA = "capability-decision-conflict-resolution-v1"

EVENT_KEEP_DISABLED = "keep_disabled"
EVENT_BEGIN_REAPPROVAL = "begin_reapproval"
EVENT_LEGACY_CONFLICT_DETECTED = "legacy_conflict_detected"
EVENT_LEGACY_DECISION_IMPORTED = "legacy_decision_imported"
EVENT_CONFLICT_RESOLVED = "conflict_resolved"

#: The two directions an operator can express. Membership decides which shape rules apply and
#: which pairs are OPPOSED, so it is a positive frozenset rather than a denylist: a denylist
#: would make every future event kind a valid direction by default.
_DIRECTIONS = frozenset({EVENT_KEEP_DISABLED, EVENT_BEGIN_REAPPROVAL})
_ALL_KINDS = frozenset({
    EVENT_KEEP_DISABLED, EVENT_BEGIN_REAPPROVAL, EVENT_LEGACY_CONFLICT_DETECTED,
    EVENT_LEGACY_DECISION_IMPORTED, EVENT_CONFLICT_RESOLVED,
})

STATUS_OK = "ok"
STATUS_ABSENT = "absent"
STATUS_UNREADABLE = "unreadable"
STATUS_MALFORMED = "malformed"

DECISION_NONE = "none"
DECISION_KEEP_DISABLED = "keep_disabled"
DECISION_REAPPROVAL_REQUESTED = "reapproval_requested"
DECISION_CONFLICT = "conflict"
DECISION_REDECISION_REQUIRED = "redecision_required"
DECISION_UNREADABLE = "unreadable"
DECISION_NOT_ESTABLISHED = "not_established"

class _Unavailable:
    """A value that was ASKED FOR and could not be established.

    Distinct from ``None`` on purpose, and the distinction is the whole reason it exists.
    ``None`` means "not supplied, do not check this binding", whose disposition is to treat the
    recorded decision as still binding -- the conservative reading when nobody asked. "Asked, and
    the current value cannot be computed" has the OPPOSITE conservative reading: the legacy
    readers either raise or drop the record, so the decision stops binding and the operator is
    asked again. One value carrying both meanings would make the safe case and the unsafe case
    indistinguishable at the branch that decides between them.
    """

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostic only
        return "UNAVAILABLE"


#: The one instance. Compared with ``is``, never with ``==``.
UNAVAILABLE = _Unavailable()

#: Which store answered a read. Named constants rather than bare strings because a consumer
#: branching on the source is branching on trust, and a typo in a bare string fails open.
SOURCE_LOG = "log"
SOURCE_LEGACY = "legacy"

#: The command an operator runs to resolve an imported conflict. Named here as one constant
#: because the rendered string and the parser must not spell it twice.
RESOLVE_ENTRYPOINT_REL = "agents/lib/external_write/operator_decision_log.py"
RESOLVE_COMMAND_NAME = "resolve-capability-decision-conflict"
FLAG_CAPABILITY = "--capability"
FLAG_CHOOSE = "--choose"
FLAG_KEEP_DISABLED_DIGEST = "--keep-disabled-digest"
FLAG_REAPPROVAL_DIGEST = "--reapproval-digest"
FLAG_CONFIRMATION = "--operator-confirmation"
CONFIRMATION_PLACEHOLDER = "<what you said, word for word>"
CHOICE_PLACEHOLDER = f"<{EVENT_KEEP_DISABLED}|{EVENT_BEGIN_REAPPROVAL}>"

EXIT_RECORDED = 0
EXIT_REFUSED = 1
EXIT_BAD_ARGS = 2

USAGE = (
    f"Usage: python3 {RESOLVE_ENTRYPOINT_REL} {FLAG_CAPABILITY} <the capability's name> "
    f"{FLAG_CHOOSE} {CHOICE_PLACEHOLDER} "
    f"{FLAG_KEEP_DISABLED_DIGEST} <the digest the command showed you> "
    f"{FLAG_REAPPROVAL_DIGEST} <the digest the command showed you> "
    f"{FLAG_CONFIRMATION} '{CONFIRMATION_PLACEHOLDER}'\n\n"
    "This settles an imported decision conflict: two opposed decisions were found for one "
    "capability in records that carry no reliable order, so the machine will not guess which "
    "one you meant. Choosing "
    f"{EVENT_KEEP_DISABLED} leaves the capability switched off. Choosing "
    f"{EVENT_BEGIN_REAPPROVAL} records that you want to start earning its approval back -- it "
    "does not switch anything on by itself.\n\n"
    "Both digests come from the command you were shown. They are there so you cannot settle a "
    "different conflict from the one you read.")


class OperatorDecisionLogError(Exception):
    """Raised for every refusal. A refusal always means nothing was written."""


class OperatorDecisionView:
    """ONE immutable answer per evaluation, projected by every consumer rather than re-derived.

    The three health questions -- is this capability operator-disabled, what operator actions are
    pending, and what settled records should be rendered -- are three different questions and are
    NOT interchangeable. They are answered by projecting one of these, constructed once per
    top-level evaluation, so they cannot disagree with each other.
    """

    __slots__ = (
        "status", "capability_id", "retrial_cycle_id", "effective_event_id",
        "capability_head_event_id", "log_head_event_id", "envelope_status", "reason",
        "resolution_command", "resolution_commands", "evidence", "source", "source_unreadable",
    )

    def __init__(self, *, status: str, capability_id: str, envelope_status: str,
                 retrial_cycle_id: Optional[str] = None,
                 effective_event_id: Optional[str] = None,
                 capability_head_event_id: Optional[str] = None,
                 log_head_event_id: Optional[str] = None,
                 reason: str = "",
                 resolution_command: Optional[str] = None,
                 resolution_commands: Optional[Dict[str, str]] = None,
                 evidence: Optional[Dict[str, Any]] = None,
                 source: str = SOURCE_LOG,
                 source_unreadable: bool = False) -> None:
        self.status = status
        self.capability_id = capability_id
        self.envelope_status = envelope_status
        self.retrial_cycle_id = retrial_cycle_id
        self.effective_event_id = effective_event_id
        self.capability_head_event_id = capability_head_event_id
        self.log_head_event_id = log_head_event_id
        self.reason = reason
        self.resolution_command = resolution_command
        #: One complete command PER DIRECTION, so the operator picks a line rather than editing one.
        self.resolution_commands = dict(resolution_commands or {})
        self.evidence = dict(evidence or {})
        #: Which store answered. ``legacy`` means this log is not established here and the
        #: answer was PROJECTED read-only from the two pre-existing stores. Recorded on the view
        #: so no consumer has to infer it, and so a surface that must not act on a projection
        #: can tell without re-reading anything.
        self.source = source
        #: A store that EXISTS and could not be read. Distinct from ``envelope_status`` because
        #: on the legacy path the log is legitimately ABSENT while a legacy store is broken --
        #: two different objects, and collapsing them would report a broken project as a fine one.
        self.source_unreadable = source_unreadable

    @property
    def trustworthy(self) -> bool:
        """May this log be used as THE authority for this capability's decision?

        False for a log that does not exist as well as for one that cannot be read. An authority
        that has not been established cannot answer, and a caller that wants the legacy projection
        must ask for it deliberately rather than receive it because a check happened to pass.
        """
        return self.envelope_status == STATUS_OK

    @property
    def normal_status_allowed(self) -> bool:
        """Should this withhold the project's ordinary status?

        Withheld ONLY for a log that EXISTS and cannot be read. An absent log must not withhold it
        -- every project installed before this log existed has an absent one, and withholding there
        would turn every installed project red on upgrade. A ``CONFLICT`` does not withhold it
        either: one legacy import must not turn a whole project red.

        ★ A BROKEN LEGACY STORE DOES **NOT** WITHHOLD IT, and that is a re-scoping made against
        a measured precedent rather than a preference. An earlier form of this property returned
        ``False`` whenever ``source_unreadable`` was set -- a value derived from ONE file. The
        consuming health surface carries a correction in its own docstring recording that exactly
        that fold once turned an unrelated, perfectly healthy capability RED, because a one-file
        value was OR'd into every record, and concluding that a fail-closed check whose input set
        is one file must not be able to brick a whole project's health read.

        SO THE TWO QUESTIONS ARE SEPARATED RATHER THAN THE FACT DROPPED. The unreadability is
        reported on :attr:`decision_read_error`, scoped to the surface it is about, and the
        decision itself still refuses with ``UNREADABLE`` -- a consumer branching on status never
        sees ``NONE`` for a store it could not read. What is withheld project-wide is withheld
        only for the object whose scope IS the project: this log.
        """
        return self.envelope_status in (STATUS_OK, STATUS_ABSENT)

    @property
    def decision_read_error(self) -> bool:
        """SCOPED: a decision store that exists and could not be read. Report it HERE.

        Deliberately NOT folded into :attr:`normal_status_allowed`. The consuming health surface
        carries a measured correction saying that exact fold once turned an unrelated, perfectly
        healthy capability RED, because a value computed from ONE file was OR'd into every record
        -- and that a fail-closed check whose input set is one file must not be able to brick a
        whole project's health read. The unreadability is not swallowed; it is reported on the
        surface it is actually about.
        """
        return self.source_unreadable or self.envelope_status in (
            STATUS_UNREADABLE, STATUS_MALFORMED)

    @property
    def is_decided_off(self) -> bool:
        """The projection the health surface uses for per-capability operator-disabled.

        A ``CONFLICT`` is NOT decided off, and that is deliberate: the capability is off, but the
        DECISION is unresolved, and reporting a decision the operator has not made is the forged
        -consent direction. Off-ness comes from the marker; this reports the decision.
        """
        return self.status == DECISION_KEEP_DISABLED

    @property
    def awaits_operator(self) -> bool:
        """The projection the pending-actions surface uses.

        True where the operator has something to do: an unresolved conflict, or a decision whose
        binding moved and must be re-made. False for ``NOT_ESTABLISHED`` -- nothing is pending
        merely because this authority has not been created yet.
        """
        return self.status in (DECISION_CONFLICT, DECISION_REDECISION_REQUIRED)

    def __repr__(self) -> str:  # pragma: no cover - diagnostic only
        return (f"OperatorDecisionView(status={self.status!r}, "
                f"capability_id={self.capability_id!r}, "
                f"envelope_status={self.envelope_status!r})")


def _log_path(project_root: str) -> Path:
    return Path(project_root) / LOG_REL


def _atomic_write(path: Path, text: str) -> None:
    """This log's name for the ONE durable replacement. See ``durable_write``.

    Why the append must be durable rather than merely atomic: without the parent-directory fsync
    the rename that publishes the bytes is not guaranteed across a crash, so a committed decision
    can vanish while its temporary file is already gone -- an operator decision with nothing on
    disk recording it.
    """
    durable_write.durable_replace(path, text, tmp_prefix=".operator_decision_log.")


@contextmanager
def _exclusive(project_root: str):
    """FAILS CLOSED when POSIX advisory locking is unavailable.

    An unlocked read-modify-write can lose an append, and a lost append here is an operator
    decision that never became durable. Refusing to record is the safe outcome; recording into a
    race is not.
    """
    if _fcntl is None:
        raise OperatorDecisionLogError(
            "the operator decision log refuses to record a decision without a cross-process "
            "lock: POSIX fcntl.flock is unavailable on this platform, so an atomic update cannot "
            "be guaranteed. Nothing was written.")
    lock_path = _log_path(project_root).parent / os.path.basename(_LOCK_REL)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(lock_path), "w", encoding="utf-8") as handle:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
        try:
            yield
        finally:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)


def _read_envelope(project_root: str) -> Tuple[str, List[Any], str]:
    """Returns ``(status, events, reason)``. Never raises for an ordinary bad file."""
    path = _log_path(project_root)
    if not path.exists():
        return STATUS_ABSENT, [], "no operator decision log exists in this project yet"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return (STATUS_UNREADABLE, [],
                f"the operator decision log could not be read or parsed: {exc!r}")
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return (STATUS_MALFORMED, [],
                f"the operator decision log does not declare schema {SCHEMA!r}, so its shape "
                "cannot be established")
    events = raw.get("events")
    if not isinstance(events, list):
        return STATUS_MALFORMED, [], "the operator decision log's events are not a list"
    return STATUS_OK, events, ""


def _digest_field(event: Dict[str, Any], key: str) -> Optional[str]:
    value = event.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _render_resolution_command(capability_id: str, keep_disabled_sha256: str,
                               reapproval_sha256: str, *,
                               choice: str = CHOICE_PLACEHOLDER) -> str:
    """The operator's way out of a ``CONFLICT``, bound to BOTH source digests.

    Both digests are in the rendered line so the operator cannot resolve a conflict other than the
    one they were shown: the append re-checks them against the conflict event on disk and refuses a
    mismatch. A state whose exit is described but not rendered is not an exit, so this returns a
    complete paste-ready line or the caller has no business reporting ``CONFLICT``.

    EVERY interpolated value is quoted. An unquoted ``<a|b>`` is a redirect and a pipe to a shell,
    so the line failed before Python started.
    """
    parts = ("python3", RESOLVE_ENTRYPOINT_REL, FLAG_CAPABILITY, capability_id,
             FLAG_CHOOSE, choice, FLAG_KEEP_DISABLED_DIGEST, keep_disabled_sha256,
             FLAG_REAPPROVAL_DIGEST, reapproval_sha256, FLAG_CONFIRMATION, CONFIRMATION_PLACEHOLDER)
    return " ".join(shlex.quote(part) for part in parts)


def _render_resolution_commands(capability_id: str, keep_disabled_sha256: str,
                                reapproval_sha256: str) -> Dict[str, str]:
    return {direction: _render_resolution_command(
                capability_id, keep_disabled_sha256, reapproval_sha256, choice=direction)
            for direction in (EVENT_KEEP_DISABLED, EVENT_BEGIN_REAPPROVAL)}


def conflict_exit_text(view: "OperatorDecisionView") -> str:
    """What the operator is shown for a ``CONFLICT``: their two answers, then one line per choice.

    It does not say which is newer or suggest one. The recorded times are SHOWN, because they help
    a person remember, and never compared, because ordering them is the decision being asked for.
    """
    def answer(record: Any, when_key: str, meaning: str) -> str:
        record = record if isinstance(record, dict) else {}
        when = record.get(when_key) or "at a time that was not recorded"
        words = record.get("operator_confirmation") or "(your words were not recorded)"
        return f'- {when}: {meaning} -- "{words}"'

    return "\n".join((
        f"You have two opposite answers on file about {view.capability_id}, and nothing here will "
        "guess which one you meant. It stays switched off until you say. Your answers were:",
        answer(view.evidence.get("keep_disabled_record"), "decided_at", "leave it switched off"),
        answer(view.evidence.get("reapproval_record"), "requested_at",
               "start earning its approval back"),
        "Run ONE of these from your project's top folder, with your own words in place of the "
        "blank at the end.",
        "To leave it switched off:",
        view.resolution_commands.get(EVENT_KEEP_DISABLED, ""),
        "To start earning its approval back (this does not switch it on):",
        view.resolution_commands.get(EVENT_BEGIN_REAPPROVAL, "")))


def changed_mind_text(view: "OperatorDecisionView", keep_disabled_command: str) -> str:
    """What the operator is shown while their request to earn an approval back is on file.

    They have ANSWERED, so this is not a question: it says where the request stands, and how to
    take the other answer if they have changed their mind.
    """
    record = view.evidence.get("source_record")
    record = record if isinstance(record, dict) else {}
    when = record.get("requested_at") or "an unrecorded date"
    words = record.get("operator_confirmation") or "(your words were not recorded)"
    return "\n".join((
        f"You asked on {when} to start earning {view.capability_id}'s approval back -- "
        f'"{words}". The supervised test run that needs is not available yet, so it stays '
        "switched off and there is nothing more for you to do about that request now.",
        "If you have changed your mind and want it left off for good, run this from your "
        "project's top folder with your own words in place of the blank. You will be asked to "
        "confirm once more, because your two answers are opposite:",
        keep_disabled_command))


def _events_for(events: List[Any], capability_id: str) -> List[Dict[str, Any]]:
    return [e for e in events
            if isinstance(e, dict) and e.get("capability_id") == capability_id]


def _direction_of(event: Dict[str, Any]) -> Optional[str]:
    """Which direction does one durable event express, if any?

    ``LEGACY_CONFLICT_DETECTED`` expresses NONE deliberately -- it is a fact about the evidence,
    never a decision, and there is no field on it for a caller to mistake for one.
    """
    kind = event.get("kind")
    if kind in _DIRECTIONS:
        return kind
    if kind == EVENT_LEGACY_DECISION_IMPORTED:
        imported = event.get("imported_kind")
        return imported if imported in _DIRECTIONS else None
    if kind == EVENT_CONFLICT_RESOLVED:
        chosen = event.get("chosen_kind")
        return chosen if chosen in _DIRECTIONS else None
    return None


def _binding_source(mine: List[Dict[str, Any]], direction: str) -> Dict[str, Any]:
    """The object that says what the latest decision was BOUND to.

    A live decision carries it. An imported one carries the original record, which does; and a
    settled conflict points at the conflict event, which carries both. Looking only at the latest
    event found nothing for the last two, and "nothing to compare" was read as "still binds" --
    so an imported request survived any change to the code it was made against. ``{}`` when it
    cannot be found, which compares unequal to every real value and therefore lapses.
    """
    latest = mine[-1]
    if latest.get("kind") in _DIRECTIONS:
        return latest
    if latest.get("kind") == EVENT_LEGACY_DECISION_IMPORTED:
        source = latest.get("source_record")
        return source if isinstance(source, dict) else {}
    for event in reversed(mine[:-1]):
        if event.get("kind") == EVENT_LEGACY_CONFLICT_DETECTED and all(
                event.get(key) == latest.get(key)
                for key in ("keep_disabled_sha256", "reapproval_sha256")):
            source = event.get("keep_disabled_record" if direction == EVENT_KEEP_DISABLED
                               else "reapproval_record")
            return source if isinstance(source, dict) else {}
    return {}


def _reduce_for_capability(events: List[Any], capability_id: str, envelope_status: str,
                           envelope_reason: str, *,
                           current_snapshot_sha256: Optional[str],
                           current_retrial_event: Optional[Dict[str, Any]]) -> OperatorDecisionView:
    """REDUCE FIRST, THEN VALIDATE -- and never fall back to an older event.

    The reduction is over the whole ordered event list for this capability and yields exactly the
    LATEST event. Validation then applies to that result alone. Doing it the other way round --
    walking backwards for the newest event that still validates -- is the silent revival: an
    invalidated re-approval would quietly restore an earlier terminal decision the operator never
    re-made.
    """
    log_head = None
    for e in events:
        if isinstance(e, dict) and isinstance(e.get("event_id"), str):
            log_head = e["event_id"]

    if envelope_status == STATUS_ABSENT:
        return OperatorDecisionView(
            status=DECISION_NOT_ESTABLISHED, capability_id=capability_id,
            envelope_status=envelope_status, reason=envelope_reason, log_head_event_id=log_head)
    if envelope_status != STATUS_OK:
        return OperatorDecisionView(
            status=DECISION_UNREADABLE, capability_id=capability_id,
            envelope_status=envelope_status, reason=envelope_reason, log_head_event_id=log_head)

    mine = _events_for(events, capability_id)
    if not mine:
        return OperatorDecisionView(
            status=DECISION_NONE, capability_id=capability_id, envelope_status=envelope_status,
            log_head_event_id=log_head,
            reason="this capability has no recorded operator decision")

    latest = mine[-1]
    head_id = latest.get("event_id") if isinstance(latest.get("event_id"), str) else None
    cycle = latest.get("retrial_cycle_id")
    cycle = cycle if isinstance(cycle, str) and cycle.strip() else None

    if latest.get("kind") == EVENT_LEGACY_CONFLICT_DETECTED:
        kd = _digest_field(latest, "keep_disabled_sha256")
        ra = _digest_field(latest, "reapproval_sha256")
        rendered = None
        if kd and ra:
            rendered = _render_resolution_command(capability_id, kd, ra)
        return OperatorDecisionView(
            status=DECISION_CONFLICT, capability_id=capability_id,
            envelope_status=envelope_status, retrial_cycle_id=cycle,
            effective_event_id=head_id, capability_head_event_id=head_id,
            log_head_event_id=log_head, resolution_command=rendered,
            resolution_commands=(_render_resolution_commands(capability_id, kd, ra)
                                 if rendered else None),
            reason=("two opposed legacy decisions were imported for this capability and their "
                    "order cannot be established, so the operator decides which one stands"),
            evidence={"keep_disabled_sha256": kd, "reapproval_sha256": ra,
                      "keep_disabled_record": latest.get("keep_disabled_record"),
                      "reapproval_record": latest.get("reapproval_record")})

    direction = _direction_of(latest)
    if direction is None:
        # A well-formed envelope holding an event this reducer cannot interpret is untrustworthy
        # rather than undecided. Silence must refuse.
        return OperatorDecisionView(
            status=DECISION_UNREADABLE, capability_id=capability_id,
            envelope_status=envelope_status, capability_head_event_id=head_id,
            log_head_event_id=log_head,
            reason=(f"the latest decision event for this capability declares kind "
                    f"{latest.get('kind')!r}, which this reducer cannot interpret"))

    # --- VALIDATE THE RESULT, and only the result ---------------------------------------------
    binding = _binding_source(mine, direction)
    if direction == EVENT_BEGIN_REAPPROVAL:
        bound = _digest_field(binding, "authorization_snapshot_sha256")
        if current_snapshot_sha256 is UNAVAILABLE:
            return OperatorDecisionView(
                status=DECISION_REDECISION_REQUIRED, capability_id=capability_id,
                envelope_status=envelope_status, retrial_cycle_id=cycle,
                effective_event_id=head_id, capability_head_event_id=head_id,
                log_head_event_id=log_head,
                reason=("the authorization this request was bound to cannot be established at "
                        "all now, so whether the request still binds cannot be shown and the "
                        "operator decides again"))
        if current_snapshot_sha256 is not None and current_snapshot_sha256 != bound:
            return OperatorDecisionView(
                status=DECISION_REDECISION_REQUIRED, capability_id=capability_id,
                envelope_status=envelope_status, retrial_cycle_id=cycle,
                effective_event_id=head_id, capability_head_event_id=head_id,
                log_head_event_id=log_head,
                reason=("the authorization this request was bound to has changed, so the request "
                        "no longer binds and the operator decides again"))
    else:
        bound_event = binding.get("retrial_event")
        if current_retrial_event is UNAVAILABLE:
            return OperatorDecisionView(
                status=DECISION_REDECISION_REQUIRED, capability_id=capability_id,
                envelope_status=envelope_status, retrial_cycle_id=cycle,
                effective_event_id=head_id, capability_head_event_id=head_id,
                log_head_event_id=log_head,
                reason=("the re-trial entry this decision was bound to cannot be established at "
                        "all now, so whether the decision still binds cannot be shown and the "
                        "operator decides again"))
        if current_retrial_event is not None and current_retrial_event != bound_event:
            return OperatorDecisionView(
                status=DECISION_REDECISION_REQUIRED, capability_id=capability_id,
                envelope_status=envelope_status, retrial_cycle_id=cycle,
                effective_event_id=head_id, capability_head_event_id=head_id,
                log_head_event_id=log_head,
                reason=("the re-trial entry this decision was bound to has changed, so the "
                        "decision no longer binds and the operator decides again"))

    status = (DECISION_KEEP_DISABLED if direction == EVENT_KEEP_DISABLED
              else DECISION_REAPPROVAL_REQUESTED)
    return OperatorDecisionView(
        status=status, capability_id=capability_id, envelope_status=envelope_status,
        retrial_cycle_id=cycle, effective_event_id=head_id, capability_head_event_id=head_id,
        log_head_event_id=log_head,
        reason="", evidence={"kind": direction, "source_record": {
            "requested_at": latest.get("at"),
            "operator_confirmation": latest.get("operator_confirmation")}})


def reduce_for(project_root: str, capability_id: str, *,
               current_snapshot_sha256: Optional[str] = None,
               current_retrial_event: Optional[Dict[str, Any]] = None) -> OperatorDecisionView:
    """THE reader. Every consumer calls this and projects the result.

    ``current_snapshot_sha256`` and ``current_retrial_event`` are the CURRENT values of the things
    each direction binds to. Supplying them is what lets an invalidated decision be reported as
    ``REDECISION_REQUIRED``; omitting them means the reducer cannot test the binding and reports the
    latest decision as binding, which is the conservative direction -- a decision reported as live
    when it may be stale over-blocks, while the converse under-blocks.
    """
    if not (isinstance(capability_id, str) and capability_id.strip()):
        raise OperatorDecisionLogError(
            "reducing an operator decision needs a capability id; nothing was read")
    status, events, reason = _read_envelope(project_root)
    return _reduce_for_capability(
        events, capability_id, status, reason,
        current_snapshot_sha256=current_snapshot_sha256,
        current_retrial_event=current_retrial_event)


def _read_settlements(project_root: str) -> List[Dict[str, Any]]:
    """Every settlement on file. An absent store is ``[]``; an unreadable one RAISES.

    SO DOES ONE HOLDING A RECORD THAT IS NOT A SETTLEMENT. Skipping a damaged record is not
    neutral: the settlement it damaged stops applying, and the answer the operator REJECTED may
    still bind, so the reader would report that one with no error at all.
    """
    from external_write import capability_keep_disabled as _kd
    what = f"the record of settled decision conflicts ({RESOLUTIONS_REL})"
    records = _kd._read_json_list(Path(project_root) / RESOLUTIONS_REL, what)
    for record in records:
        if not _is_settlement(record):
            raise _kd.CapabilityKeepDisabledError(
                f"{what} holds an entry that is damaged or incomplete. Nothing was changed. Ask "
                "your assistant to look at that file with you.")
    return records


def _is_settlement(record: Any) -> bool:
    """Is this a complete settlement, whose digests really are those of the answers it carries?"""
    from external_write import capability_keep_disabled as _kd
    if not isinstance(record, dict) or record.get("schema") != RESOLUTION_SCHEMA:
        return False
    if any(_digest_field(record, key) is None for key in (
            "resolution_id", "capability_id", "operator_confirmation", "resolved_at")):
        return False
    # The type first: a list or object is unhashable, so testing membership with one RAISES.
    if _digest_field(record, "chosen_kind") not in _DIRECTIONS:
        return False
    return all(
        isinstance(record.get(source), dict)
        and record.get(digest) == _kd.snapshot_digest(record[source])
        for source, digest in (("keep_disabled_record", "keep_disabled_sha256"),
                               ("reapproval_record", "reapproval_sha256")))


def _latest_settlement(project_root: str, capability_id: str) -> Optional[Dict[str, Any]]:
    """The last one recorded for this capability. Whether it still BINDS is the caller's test."""
    mine = [r for r in _read_settlements(project_root) if r.get("capability_id") == capability_id]
    return mine[-1] if mine else None


def effect_of_recording_text(project_root: str, capability_id: str,
                             expected_status: str) -> Optional[str]:
    """What to print after recording an answer when it did NOT take effect as given, else ``None``.

    ``None`` only on positive confirmation. "No conflict was found" is not that: a store that
    cannot be read finds no conflict either.
    """
    view = decision_for(project_root, capability_id)
    if view.status == expected_status:
        return None
    if view.status == DECISION_CONFLICT:
        return conflict_exit_text(view)
    return (f"Your answer about {capability_id} is on file, but whether it is the one that stands "
            f"could not be confirmed. {view.reason or 'Its status reads ' + view.status}\n"
            "It stays switched off. Ask your assistant to look at this with you.")


def decision_owed_again_text(view: "OperatorDecisionView", decision_ref: str,
                             keep_disabled_command: str) -> str:
    """Why a decision the operator already made is being asked for again, with both ways to answer.

    Both commands carry the SAME ``decision_ref``: it names the situation they are deciding about,
    and each command refuses if that has moved.
    """
    from external_write import capability_reapproval as _ra
    return "\n".join((
        f"You decided about {view.capability_id} before, and it needs deciding again: "
        f"{view.reason}. It stays switched off until you do. Run ONE of these from your project's "
        "top folder, with your own words in place of the blank at the end.",
        "To leave it switched off:",
        keep_disabled_command,
        "To start earning its approval back (this does not switch it on):",
        _ra.reapproval_command(view.capability_id, decision_ref=decision_ref)))


def _legacy_projection(project_root: str, capability_id: str) -> OperatorDecisionView:
    """PROJECT the two pre-existing stores, READ-ONLY, while this log is not established.

    WHY A PROJECTION AND NOT A LAZY MIGRATION. Writing the log on a status read is a crash
    window: a read is the most frequent path there is, and a half-written authority created by
    one is permanent, since this module never merges into a log whose head it did not read.
    Migration is an explicit act; this is what answers until it happens.

    IT RE-DERIVES NO BINDING. Both legacy readers already apply their own -- the terminal
    decision binds to the re-trial event, the request binds to the whole authorization snapshot
    -- and both RAISE on a store that exists and cannot be read. So this composes their bound
    answers rather than reimplementing the two binding rules, which would be two more copies of
    a decision that already has exactly one implementation each.

    ONE SEMANTIC DIFFERENCE FROM THE LOG, AND IT IS THE LOG THAT IS BETTER. A legacy record that
    has stopped binding simply does not appear in its reader's output, so it projects as "nothing
    decided" -- the invalidation is silent. The log RETAINS the event and reports
    ``REDECISION_REQUIRED``, which is why that state exists. This function cannot recover what
    the old stores never kept, and it does not pretend to.
    """
    from external_write import capability_keep_disabled as _kd
    from external_write import capability_reapproval as _ra

    try:
        settled = _kd.settled_capability_decisions(project_root)
    except _kd.CapabilityKeepDisabledError as exc:
        return OperatorDecisionView(
            status=DECISION_UNREADABLE, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY, source_unreadable=True,
            reason=("this project's record of switched-off decisions exists and cannot be read, "
                    f"so what the operator decided cannot be established: {exc}"))
    try:
        requests = _ra.reapproval_requests(project_root)
    except _ra.CapabilityReapprovalError as exc:
        return OperatorDecisionView(
            status=DECISION_UNREADABLE, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY, source_unreadable=True,
            reason=("this project's record of re-approval requests exists and cannot be read, "
                    f"so what the operator decided cannot be established: {exc}"))

    kd_record = settled.get(capability_id)
    ra_record = requests.get(capability_id)
    kd_digest = _kd.snapshot_digest(kd_record) if kd_record is not None else None
    ra_digest = _kd.snapshot_digest(ra_record) if ra_record is not None else None

    settlement = None
    if kd_record is not None or ra_record is not None:
        try:
            settlement = _latest_settlement(project_root, capability_id)
        except _kd.CapabilityKeepDisabledError as exc:
            return OperatorDecisionView(
                status=DECISION_UNREADABLE, capability_id=capability_id,
                envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY, source_unreadable=True,
                reason=("this project's record of how conflicting decisions were settled exists "
                        f"and cannot be read, so what the operator decided cannot be "
                        f"established: {exc}"))
    chosen = settlement.get("chosen_kind") if settlement else None

    if (chosen in _DIRECTIONS and kd_digest is not None and ra_digest is not None
            and settlement.get("keep_disabled_sha256") == kd_digest
            and settlement.get("reapproval_sha256") == ra_digest):
        # SETTLED, and only for this exact pair. Dropping the losing record is what the operator
        # said to do; the arms below then answer as if it had never been in the way.
        if chosen == EVENT_KEEP_DISABLED:
            ra_record = None
        else:
            kd_record = None
    elif ((chosen == EVENT_BEGIN_REAPPROVAL and ra_record is None and kd_digest is not None
           and settlement.get("keep_disabled_sha256") == kd_digest)
          or (chosen == EVENT_KEEP_DISABLED and kd_record is None and ra_digest is not None
              and settlement.get("reapproval_sha256") == ra_digest)):
        # THE CHOSEN ANSWER LAPSED AND ONLY THE REJECTED ONE STILL BINDS. Answering with the
        # survivor would silently revive a decision the operator set aside.
        return OperatorDecisionView(
            status=DECISION_REDECISION_REQUIRED, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY,
            reason=("the answer you settled on no longer applies because something about this "
                    "capability changed, so the operator decides again"))

    if kd_record is not None and ra_record is not None:
        # BOTH BIND. This is the state the two stores could reach and neither could see. It is
        # reported unordered, because the stores carry no reliable total order and one of them
        # REPLACES its per-capability record on every write, so no history exists to recover one
        # from -- and the restrictive branch is terminal with no programmatic reversal, so
        # picking it from ambiguous evidence would be a machine making an irreversible decision
        # about the one thing the ambiguity is.
        return OperatorDecisionView(
            status=DECISION_CONFLICT, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY,
            resolution_command=_render_resolution_command(
                capability_id, kd_digest, ra_digest),
            resolution_commands=_render_resolution_commands(
                capability_id, kd_digest, ra_digest),
            reason=("two opposed decisions are on file for this capability and neither can be "
                    "shown to have come first, so the operator decides which one stands"),
            evidence={"keep_disabled_sha256": kd_digest, "reapproval_sha256": ra_digest,
                      "keep_disabled_record": kd_record, "reapproval_record": ra_record})

    if kd_record is not None:
        return OperatorDecisionView(
            status=DECISION_KEEP_DISABLED, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY,
            evidence={"kind": EVENT_KEEP_DISABLED,
                      "source_sha256": _kd.snapshot_digest(kd_record)})
    if ra_record is not None:
        return OperatorDecisionView(
            status=DECISION_REAPPROVAL_REQUESTED, capability_id=capability_id,
            envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY,
            evidence={"kind": EVENT_BEGIN_REAPPROVAL,
                      "source_sha256": _kd.snapshot_digest(ra_record),
                      "source_record": ra_record})
    return OperatorDecisionView(
        status=DECISION_NONE, capability_id=capability_id,
        envelope_status=STATUS_ABSENT, source=SOURCE_LEGACY,
        reason="no operator decision is on file for this capability")


def decision_for(project_root: str, capability_id: str, *,
                 current_snapshot_sha256: Optional[str] = None,
                 current_retrial_event: Optional[Dict[str, Any]] = None) -> OperatorDecisionView:
    """★ THE ONE READER EVERY CONSUMER CALLS. Nothing else reads a decision store.

    The log when it is established; the read-only projection of the two legacy stores when it is
    not. A consumer never chooses between them and never sees a raw record: the view carries
    ``source`` so a surface that must not act on a projection can tell, without re-reading
    anything and without a second implementation of the choice.

    Both paths answer the SAME QUESTION with the SAME TYPE, which is the whole point. The defect
    this closes was not that either store was wrong -- each was right about its own half. It was
    that two surfaces asked two different halves and neither knew the other existed.
    """
    view = reduce_for(project_root, capability_id,
                      current_snapshot_sha256=current_snapshot_sha256,
                      current_retrial_event=current_retrial_event)
    if view.status != DECISION_NOT_ESTABLISHED:
        return view
    return _legacy_projection(project_root, capability_id)


class ProjectDecisionsView:
    """ONE evaluation of every capability that has an operator decision, projected many ways.

    Built because the three consuming questions -- which capabilities are decided off, who still
    owes a decision, and what the settled records say -- are three DIFFERENT questions that were
    each answered by their own read. Answering them from one evaluation is what makes it
    impossible for them to disagree with each other, which is the defect this whole unit exists
    to close, one layer up from the two stores.
    """

    __slots__ = ("views", "source", "read_error", "normal_status_allowed", "reason")

    def __init__(self, *, views: Dict[str, OperatorDecisionView], source: str,
                 read_error: bool, normal_status_allowed: bool, reason: str = "") -> None:
        self.views = dict(views)
        self.source = source
        self.read_error = read_error
        self.normal_status_allowed = normal_status_allowed
        self.reason = reason

    @property
    def decided_off_ids(self) -> "FrozenSet[str]":
        """The membership question: which capabilities the operator has decided stay off.

        A CONFLICT is NOT in this set, and that is a deliberate behaviour change in the
        conservative direction. Two records binding at once used to read as a clean settled-off,
        which suppressed the pending-migration notice for that capability. It now reads as an
        unresolved decision, so the notice comes back -- nothing becomes green that was not, and
        something stops being green that should not have been.
        """
        return frozenset(cid for cid, v in self.views.items() if v.is_decided_off)

    @property
    def awaiting_operator_ids(self) -> "FrozenSet[str]":
        """Capabilities where the operator has something to do: an unresolved conflict, or a
        decision whose binding moved and must be re-made."""
        return frozenset(cid for cid, v in self.views.items() if v.awaits_operator)


def _current_bindings(project_root: str, capability_id: str):
    """The CURRENT values the two directions bind to, from the modules that own them.

    Returns ``(retrial_event, snapshot_digest)``, each either the real value or
    :data:`UNAVAILABLE`. Never ``None``: this function was asked, so "could not establish" is a
    different answer from "nobody asked" and must not be spelled the same way.

    Both are derived through the owning module's own helpers rather than re-read here. The
    snapshot builder legitimately REFUSES for a capability whose module it cannot see, and that
    refusal is read as unavailable rather than swallowed -- which is the same disposition the
    legacy reader already takes for it.
    """
    from external_write import capability_keep_disabled as _kd

    try:
        event = _kd.retrial_event_of(_kd.retrial_entry_for(project_root, capability_id))
        event = event if event is not None else UNAVAILABLE
    except _kd.CapabilityKeepDisabledError:
        event = UNAVAILABLE
    try:
        digest = _kd.snapshot_digest(
            _kd.authorization_snapshot(project_root, capability_id))
    except _kd.CapabilityKeepDisabledError:
        digest = UNAVAILABLE
    return event, digest


def project_decisions(project_root: str) -> ProjectDecisionsView:
    """Evaluate every capability that has a decision, ONCE, and let consumers project it.

    THE CANDIDATE POPULATION IS DERIVED, NEVER ENUMERATED HERE. From the log's own events when it
    is established; from the two legacy readers' BOUND output when it is not. A capability present
    in neither source has no decision to report, so it is absent rather than listed as undecided --
    an enumeration of every capability in the project would be a list of things this authority has
    nothing to say about.

    AN UNREADABLE LOG ENUMERATES NOTHING AND SAYS SO. It must never read as "nothing decided",
    which is the direction that hides a decision the operator owes.
    """
    status, events, reason = _read_envelope(project_root)

    if status in (STATUS_UNREADABLE, STATUS_MALFORMED):
        return ProjectDecisionsView(
            views={}, source=SOURCE_LOG, read_error=True,
            normal_status_allowed=False, reason=reason)

    if status == STATUS_OK:
        candidates = sorted({e["capability_id"] for e in events
                             if isinstance(e, dict)
                             and isinstance(e.get("capability_id"), str)
                             and e["capability_id"].strip()})
        views = {}
        for cid in candidates:
            event, digest = _current_bindings(project_root, cid)
            views[cid] = _reduce_for_capability(
                events, cid, status, reason,
                current_snapshot_sha256=digest, current_retrial_event=event)
        return ProjectDecisionsView(
            views=views, source=SOURCE_LOG, read_error=False, normal_status_allowed=True)

    # --- the log is ABSENT: project the two legacy stores, read-only -----------------------
    from external_write import capability_keep_disabled as _kd
    from external_write import capability_reapproval as _ra
    try:
        settled = _kd.settled_capability_decisions(project_root)
        requests = _ra.reapproval_requests(project_root)
    except (_kd.CapabilityKeepDisabledError, _ra.CapabilityReapprovalError) as exc:
        # SCOPED, not project-wide. The consuming surface's own correction records that a
        # one-file value OR'd into every record turned an unrelated healthy capability red.
        return ProjectDecisionsView(
            views={}, source=SOURCE_LEGACY, read_error=True,
            normal_status_allowed=True,
            reason=f"a decision store exists and cannot be read: {exc}")

    candidates = sorted(set(settled) | set(requests))
    views = {cid: _legacy_projection(project_root, cid) for cid in candidates}
    broken = [v.reason for v in views.values() if v.source_unreadable]
    return ProjectDecisionsView(
        views=views, source=SOURCE_LEGACY, read_error=bool(broken), normal_status_allowed=True,
        reason=broken[0] if broken else "")


def _validated_transition(t: Any) -> Dict[str, Any]:
    """Shape-check ONE requested transition. Raises before any lock is taken.

    VALIDATE, NEVER COERCE. A caller passing the wrong type is refused rather than silently
    reinterpreted: this package has already shipped a ``list(... or [])`` that exploded a string
    into its characters and shrank a refusal set while every shape check still passed.
    """
    if not isinstance(t, dict):
        raise OperatorDecisionLogError(
            "an operator decision transition must be an object; nothing was written")
    kind = t.get("kind")
    if kind not in _ALL_KINDS:
        raise OperatorDecisionLogError(
            f"unknown operator-decision event kind {kind!r}; nothing was written")
    cap = t.get("capability_id")
    if not (isinstance(cap, str) and cap.strip()):
        raise OperatorDecisionLogError(
            "an operator decision needs a non-blank capability id; nothing was written")

    if kind in _DIRECTIONS:
        cycle = t.get("retrial_cycle_id")
        if not (isinstance(cycle, str) and cycle.strip()):
            raise OperatorDecisionLogError(
                "a live operator decision needs the writer-minted re-trial cycle id it belongs "
                "to; a decision that cannot be tied to a cycle cannot be compared with the one "
                "before it. Nothing was written.")
        confirmation = t.get("operator_confirmation")
        if not (isinstance(confirmation, str) and confirmation.strip()):
            raise OperatorDecisionLogError(
                "an operator decision needs the operator's own words; nothing was written")

    if kind == EVENT_KEEP_DISABLED:
        # THE ASYMMETRY IS LOAD-BEARING. This act binds to the re-trial EVENT; its sibling binds to
        # the whole authorization snapshot. Dropping either binding would record the decision and
        # lose the thing that makes it stop binding when the world moves.
        #
        # ★ AND THE EVENT IS A MAPPING, NOT A STRING. This check demanded a string in the first
        # version of this module, and every fixture supplied one -- so the pair was consistent and
        # wrong together, with a green suite. The module that OWNS re-trial entries derives the
        # event as ``{mechanism_id, kind, requested_at}``, its record stores that mapping under
        # this exact key, and its own reader type-checks it with ``isinstance(..., dict)``. A
        # string would have refused every real caller. The shape is taken from the governing
        # surface rather than from what was convenient to write a test with.
        event = t.get("retrial_event")
        if not (isinstance(event, dict) and event):
            raise OperatorDecisionLogError(
                "a keep-disabled decision must name the re-trial event it settles, as the "
                "non-empty mapping the re-trial entry derives; nothing was written")
    elif kind == EVENT_BEGIN_REAPPROVAL:
        digest = t.get("authorization_snapshot_sha256")
        if not (isinstance(digest, str) and digest.strip()):
            raise OperatorDecisionLogError(
                "a re-approval request must carry the digest of the authorization snapshot it was "
                "made against; nothing was written")
    elif kind == EVENT_CONFLICT_RESOLVED:
        if t.get("chosen_kind") not in _DIRECTIONS:
            raise OperatorDecisionLogError(
                "resolving a conflict must choose one of the two recorded directions; nothing "
                "was written")
        for key in ("keep_disabled_sha256", "reapproval_sha256"):
            if not (isinstance(t.get(key), str) and t[key].strip()):
                raise OperatorDecisionLogError(
                    f"resolving a conflict must carry {key} so the operator cannot resolve a "
                    "different conflict from the one they were shown; nothing was written")
    return t


def _same_transition(durable: Any, requested: Dict[str, Any]) -> bool:
    """Do a durable event and a requested transition describe the SAME thing?

    Compared on the LOGICAL fields only. ``at`` is excluded because it is minted at commit time and
    a retry legitimately arrives later; ``prev_event_id`` is excluded because it is checked
    separately and directly against the caller's expected head.
    """
    if not isinstance(durable, dict):
        return False
    for key in ("kind", "capability_id", "retrial_cycle_id", "retrial_event",
                "authorization_snapshot_sha256", "chosen_kind", "imported_kind",
                "keep_disabled_sha256", "reapproval_sha256"):
        if durable.get(key) != requested.get(key):
            return False
    return True


def _build_event(t: Dict[str, Any], prev_log_event_id: Optional[str]) -> Dict[str, Any]:
    """Materialise one durable event.

    ``prev_event_id`` is the INTEGRITY CHAIN and is filled here, under the lock, from the log's own
    tail -- never from a caller. A caller-supplied chain field would be a second authority over the
    log's order.
    """
    event: Dict[str, Any] = {
        "kind": t["kind"],
        "event_id": t.get("event_id") or f"odl-{_now_iso_z()}-{os.urandom(6).hex()}",
        "prev_event_id": prev_log_event_id,
        "capability_id": t["capability_id"],
        "retrial_cycle_id": t.get("retrial_cycle_id"),
        "at": _now_iso_z(),
    }
    for key in ("retrial_event", "authorization_snapshot_sha256", "operator_confirmation",
                "chosen_kind", "imported_kind", "keep_disabled_sha256", "reapproval_sha256",
                "keep_disabled_record", "reapproval_record", "source_record", "source_sha256"):
        if key in t:
            event[key] = t[key]
    return event


def _now_iso_z() -> str:
    """The same timestamp idiom as the sibling logs, spelled the same way on purpose."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _refuse_opposed_same_cycle(view: OperatorDecisionView, requested: Dict[str, Any]) -> None:
    """Array order establishes EVENT order, never CYCLE identity.

    A later log position is not "the operator changed their mind". Within ONE re-trial cycle the
    first direction stands and the opposite one refuses; a genuinely NEW cycle is the reset
    boundary. A cycle that cannot be compared -- a legacy-imported event carries none -- refuses
    too, because an incomparable cycle is silence and silence must not permit.
    """
    requested_kind = requested.get("kind")
    if requested_kind not in _DIRECTIONS:
        return
    if view.status not in (DECISION_KEEP_DISABLED, DECISION_REAPPROVAL_REQUESTED):
        return
    current = (EVENT_KEEP_DISABLED if view.status == DECISION_KEEP_DISABLED
               else EVENT_BEGIN_REAPPROVAL)
    if requested_kind == current:
        return
    if view.retrial_cycle_id is None:
        raise OperatorDecisionLogError(
            "this capability's standing decision was imported without a re-trial cycle id, so "
            "this opposite decision cannot be established as belonging to a new cycle rather "
            "than reversing the standing one. Nothing was written; resolve the imported decision "
            "explicitly first.")
    if requested.get("retrial_cycle_id") == view.retrial_cycle_id:
        raise OperatorDecisionLogError(
            "the opposite decision cannot be recorded against the same re-trial cycle "
            f"({view.retrial_cycle_id!r}): a later log position is not a change of mind, and a "
            "new cycle is the only reset boundary. Nothing was written.")


def _refuse_bypassing_a_conflict(view: OperatorDecisionView,
                                 requested: Dict[str, Any]) -> None:
    """While a conflict stands, ONLY its resolution may be appended.

    Otherwise an ordinary append would sidestep the unresolved conflict entirely and the state the
    operator was asked to settle would vanish without them settling it.
    """
    if view.status != DECISION_CONFLICT:
        return
    if requested.get("kind") != EVENT_CONFLICT_RESOLVED:
        raise OperatorDecisionLogError(
            "this capability has an unresolved imported decision conflict, so only its explicit "
            "resolution may be recorded. Nothing was written.")
    for key in ("keep_disabled_sha256", "reapproval_sha256"):
        if requested.get(key) != view.evidence.get(key):
            raise OperatorDecisionLogError(
                f"this resolution's {key} does not match the conflict recorded for this "
                "capability, so it would resolve a different conflict from the one that stands. "
                "Nothing was written.")


def establish_log(project_root: str, *, initial_events: List[Any]) -> List[str]:
    """CREATE the log. The ONLY operation permitted against an ABSENT one, and it never merges.

    Separated from :func:`append_events` because conflating the two is how a log gets created as a
    side effect of recording one decision -- a defect this package shipped once in its sibling hold
    log, where a bootstrap that ABORTED to avoid understating was followed one statement later by a
    recorder that created an understating log anyway.

    ``initial_events`` MAY BE EMPTY, deliberately. "This authority is established and nothing is
    decided" is a different fact from "this authority does not exist yet", and only the first can
    be stated by a project whose legacy stores are empty.

    REFUSES once a log exists in ANY state, including one that cannot be read: creating over an
    unreadable log would destroy decisions nobody could enumerate.
    """
    if not isinstance(initial_events, list):
        raise OperatorDecisionLogError(
            "establishing an operator decision log needs a list of initial events (possibly "
            "empty); nothing was written")
    checked = [_validated_transition(t) for t in initial_events]

    with _exclusive(project_root):
        status, _events, _reason = _read_envelope(project_root)
        if status != STATUS_ABSENT:
            raise OperatorDecisionLogError(
                f"an operator decision log already exists here (status {status!r}); this creates "
                "one and never merges into one. Nothing was written.")
        candidate: List[Dict[str, Any]] = []
        prev: Optional[str] = None
        new_ids: List[str] = []
        for t in checked:
            event = _build_event(t, prev)
            candidate.append(event)
            new_ids.append(event["event_id"])
            prev = event["event_id"]
        _assert_readable_end_state(candidate)
        _atomic_write(_log_path(project_root),
                      json.dumps({"schema": SCHEMA, "events": candidate},
                                 indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        return new_ids


def _assert_readable_end_state(candidate: List[Dict[str, Any]]) -> None:
    """The whole batch is validated against the END STATE before anything lands.

    A commit must never produce a log this module would then refuse to read, because this module
    never merges into a log whose head it did not read -- so an unreadable end state would be
    permanent.
    """
    for event in candidate:
        cap = event.get("capability_id")
        if not (isinstance(cap, str) and cap.strip()):
            raise OperatorDecisionLogError(
                "that would write an event with no capability id, which this module could not "
                "reduce. Nothing was written.")
        if event.get("kind") not in _ALL_KINDS:
            raise OperatorDecisionLogError(
                "that would write an event kind this module could not interpret. Nothing was "
                "written.")
    for cap in {e["capability_id"] for e in candidate}:
        probe = _reduce_for_capability(
            list(candidate), cap, STATUS_OK, "",
            current_snapshot_sha256=None, current_retrial_event=None)
        if probe.status == DECISION_UNREADABLE:
            raise OperatorDecisionLogError(
                f"that would make this capability's decision unreadable: {probe.reason}. "
                "Nothing was written.")
        if probe.status == DECISION_CONFLICT and not probe.resolution_command:
            raise OperatorDecisionLogError(
                "that would record a decision conflict with no renderable resolution command, "
                "which is a state the operator could not leave. Nothing was written.")


def append_events(project_root: str, *, transitions: List[Any],
                  expected_capability_head_event_id: Optional[str],
                  current_snapshot_sha256: Optional[str] = None,
                  current_retrial_event: Optional[Dict[str, Any]] = None) -> List[str]:
    """THE commit. One lock, one compare-and-swap, one durable write.

    THE COMPARE-AND-SWAP IS PER CAPABILITY, and that is the whole point of it. A global log head
    would mean an unrelated decision for another capability invalidated a command already displayed
    for this one -- the operator would be told to re-read and decide again because somebody else
    decided something unrelated. The log's own ``prev_event_id`` chain is maintained here, under
    the lock, from the log's tail; it is an integrity chain and never a caller's input.

    ``expected_capability_head_event_id`` is the caller's view of THIS capability's latest event
    when it decided, and ``None`` means "this capability had no decision". Both are unambiguous,
    which is why the log head is not also a parameter.

    IDEMPOTENT ON RETRY: when every transition supplies an ``event_id`` and the log already ends
    with exactly those ids in order, describing the same transitions, in the place this caller
    expected to append them, this returns them without appending duplicates. A lost success
    message must not become a second decision, and must not be reported as "nothing recorded".

    AN EMPTY BATCH IS REFUSED rather than quietly succeeding: "commit nothing" is
    indistinguishable from a caller that computed its transitions wrongly.
    """
    if not isinstance(transitions, list) or not transitions:
        raise OperatorDecisionLogError(
            "an operator-decision commit needs at least one transition; nothing was written")
    checked = [_validated_transition(t) for t in transitions]
    caps = {t["capability_id"] for t in checked}
    if len(caps) != 1:
        raise OperatorDecisionLogError(
            "one commit records decisions for exactly one capability: the compare-and-swap is per "
            "capability, so a mixed batch could not be checked against a single head. Nothing "
            "was written.")
    capability_id = next(iter(caps))

    with _exclusive(project_root):
        status, events, reason = _read_envelope(project_root)
        if status in (STATUS_UNREADABLE, STATUS_MALFORMED):
            raise OperatorDecisionLogError(
                f"the operator decision log cannot be appended to because it cannot be trusted: "
                f"{reason}. Nothing was written.")
        if status == STATUS_ABSENT:
            # APPENDING IS NOT CREATING. An absent log reduces to no events, which would accept
            # the ``None`` head a first-time caller supplies -- so the append would CREATE the log
            # and a partial creation would be permanent. Establish it deliberately instead.
            raise OperatorDecisionLogError(
                "there is no operator decision log to append to; one must be established first. "
                "Nothing was written. Creating a log as a side effect of recording a single "
                "decision is how a log comes to understate what was decided, so this refuses "
                "rather than creates -- see establish_log.")

        view = _reduce_for_capability(
            events, capability_id, status, reason,
            current_snapshot_sha256=current_snapshot_sha256,
            current_retrial_event=current_retrial_event)
        if view.status == DECISION_UNREADABLE:
            raise OperatorDecisionLogError(
                f"this capability's decision cannot be appended to: {view.reason}. Nothing was "
                "written.")

        mine = _events_for(events, capability_id)
        supplied = [t.get("event_id") for t in checked]
        if all(isinstance(s, str) and s.strip() for s in supplied) and len(mine) >= len(supplied):
            tail = mine[-len(supplied):]
            if [e.get("event_id") for e in tail] == supplied:
                # AN ID MATCH IS NOT A RETRY. It must also sit where this caller expected to
                # append, and describe the same transitions. Without both, a caller could reuse an
                # id for an entirely different decision, pass a stale head, and be told it
                # succeeded while nothing was written and the durable event meant something else.
                before = mine[-len(supplied) - 1] if len(mine) > len(supplied) else None
                before_id = before.get("event_id") if isinstance(before, dict) else None
                if before_id != expected_capability_head_event_id:
                    raise OperatorDecisionLogError(
                        "these event ids are already recorded but not where this decision "
                        f"expected to append them: they follow {before_id!r} and this caller "
                        f"expected to follow {expected_capability_head_event_id!r}. Nothing was "
                        "written; re-read the current state and decide again.")
                for durable, requested in zip(tail, checked):
                    if not _same_transition(durable, requested):
                        raise OperatorDecisionLogError(
                            "an event id in this batch is already recorded describing a DIFFERENT "
                            "decision, so this cannot be a retry of it. Nothing was written.")
                return list(supplied)

        if view.capability_head_event_id != expected_capability_head_event_id:
            raise OperatorDecisionLogError(
                "this capability's decision moved since this one was made: expected its latest "
                f"event to be {expected_capability_head_event_id!r} and it is "
                f"{view.capability_head_event_id!r}. Nothing was written; re-read the current "
                "state and decide again.")

        for requested in checked:
            _refuse_bypassing_a_conflict(view, requested)
            _refuse_opposed_same_cycle(view, requested)

        candidate = list(events)
        prev = view.log_head_event_id
        new_ids: List[str] = []
        for t in checked:
            event = _build_event(t, prev)
            candidate.append(event)
            new_ids.append(event["event_id"])
            prev = event["event_id"]
        _assert_readable_end_state(candidate)
        _atomic_write(_log_path(project_root),
                      json.dumps({"schema": SCHEMA, "events": candidate},
                                 indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        return new_ids


# ---------------------------------------------------------------------------------------------
# LEGACY IMPORT BUILDERS -- a fact about the evidence, never a decision nobody made
# ---------------------------------------------------------------------------------------------

def legacy_conflict_event(*, capability_id: str,
                          keep_disabled_record: Dict[str, Any], keep_disabled_sha256: str,
                          reapproval_record: Dict[str, Any], reapproval_sha256: str
                          ) -> Dict[str, Any]:
    """ONE unordered fact for an opposed legacy pair. Never two ordered events.

    Importing the pair as two directional events would fabricate precedence by array position --
    the same thing comparing their timestamps would do, by a different route. The legacy stores
    carry no reliable total order, and one of them REPLACES its per-capability record on every
    write, so no history exists to recover an order from.

    This event carries BOTH source records and BOTH digests and NO direction field at all, so
    there is nothing on it a consumer could mistake for a decision.
    """
    for name, value in (("keep_disabled_sha256", keep_disabled_sha256),
                        ("reapproval_sha256", reapproval_sha256)):
        if not (isinstance(value, str) and value.strip()):
            raise OperatorDecisionLogError(
                f"an imported decision conflict must carry {name}; nothing was built")
    for name, value in (("keep_disabled_record", keep_disabled_record),
                        ("reapproval_record", reapproval_record)):
        if not isinstance(value, dict):
            raise OperatorDecisionLogError(
                f"an imported decision conflict must carry {name} as the source object it was "
                "read from; nothing was built")
    return {
        "kind": EVENT_LEGACY_CONFLICT_DETECTED,
        "capability_id": capability_id,
        "retrial_cycle_id": None,
        "keep_disabled_record": dict(keep_disabled_record),
        "keep_disabled_sha256": keep_disabled_sha256,
        "reapproval_record": dict(reapproval_record),
        "reapproval_sha256": reapproval_sha256,
    }


def legacy_decision_event(*, capability_id: str, kind: str,
                          source_record: Dict[str, Any], source_sha256: str) -> Dict[str, Any]:
    """Import ONE unopposed legacy decision, preserving its source record and digest.

    ``retrial_cycle_id`` is ``None`` and that is the honest value: the legacy stores predate cycle
    minting, so no cycle can be recovered without inventing one. A ``None`` cycle makes the
    opposite decision REFUSE rather than permit, which is why recording the absence beats guessing.

    The digest is retained so a later mutation of the legacy file is a split-brain REFUSAL rather
    than a silent no-op.
    """
    if kind not in _DIRECTIONS:
        raise OperatorDecisionLogError(
            f"an imported legacy decision must be one of the two directions, not {kind!r}; "
            "nothing was built")
    if not (isinstance(source_sha256, str) and source_sha256.strip()):
        raise OperatorDecisionLogError(
            "an imported legacy decision must carry its source digest; nothing was built")
    if not isinstance(source_record, dict):
        raise OperatorDecisionLogError(
            "an imported legacy decision must carry the source object it was read from; nothing "
            "was built")
    return {
        "kind": EVENT_LEGACY_DECISION_IMPORTED,
        "capability_id": capability_id,
        "imported_kind": kind,
        "retrial_cycle_id": None,
        "source_record": dict(source_record),
        "source_sha256": source_sha256,
    }


def _validate_confirmation(operator_confirmation: Optional[str]) -> None:
    """Refuse anything that is not a usable single-line statement in the operator's own words.

    Checked BEFORE anything is read about the capability, so what the operator sees on a bad
    confirmation does not depend on the state of their project. Nothing in this package
    synthesizes this value, and a value a machine invented would record a decision nobody made.
    """
    if not (isinstance(operator_confirmation, str) and operator_confirmation.strip()):
        raise OperatorDecisionLogError(
            "nothing was recorded -- settling a decision conflict needs your own words, and "
            "none were given. Nothing was changed.")
    if "\n" in operator_confirmation or "\r" in operator_confirmation:
        raise OperatorDecisionLogError(
            "nothing was recorded -- what you said arrived split across lines, so it may be "
            "incomplete. Nothing was changed; please send it as a single line.")
    if operator_confirmation.strip() == CONFIRMATION_PLACEHOLDER:
        raise OperatorDecisionLogError(
            f"nothing was recorded -- the {FLAG_CONFIRMATION} is still the blank the command "
            f"was printed with ({CONFIRMATION_PLACEHOLDER}). Replace it with your own words "
            "-- what goes on record has to be what you said, not what was printed for you to "
            "fill in -- then run it again. Nothing was changed.")


def parse_conflict_resolution_args(argv: Any):
    """Strict, fail-closed parse of this command's argv.

    Returns ``(options, None)`` for a recognized shape, or ``(None, message)`` for ANY other
    input. DENY BY DEFAULT: there is no branch that ignores an argument it does not recognize and
    proceeds anyway.

    SHAPE ONLY, DELIBERATELY. Whether the chosen direction is one of the two real ones is decided
    by the transition validator, not here -- one implementation of that decision, in the place
    that also guards every non-CLI caller. A parser that re-derived it would be a second copy.
    """
    args = list(argv or ())
    options: Dict[str, Optional[str]] = {
        FLAG_CAPABILITY: None, FLAG_CHOOSE: None, FLAG_KEEP_DISABLED_DIGEST: None,
        FLAG_REAPPROVAL_DIGEST: None, FLAG_CONFIRMATION: None}
    index = 0
    while index < len(args):
        flag = args[index]
        if flag not in options:
            return None, f"unrecognized argument {flag!r}.\n\n{USAGE}"
        if index + 1 >= len(args):
            return None, f"{flag} needs a value.\n\n{USAGE}"
        options[flag] = args[index + 1]
        index += 2
    for required in (FLAG_CAPABILITY, FLAG_CHOOSE, FLAG_KEEP_DISABLED_DIGEST,
                     FLAG_REAPPROVAL_DIGEST, FLAG_CONFIRMATION):
        if not (options[required] or "").strip():
            return None, f"missing required {required}.\n\n{USAGE}"
    if (options[FLAG_CHOOSE] or "").strip() == CHOICE_PLACEHOLDER:
        return None, (
            f"the {FLAG_CHOOSE} is still the blank the command was printed with. Put "
            f"{EVENT_KEEP_DISABLED} there to leave the capability switched off, or "
            f"{EVENT_BEGIN_REAPPROVAL} to start earning its approval back.\n\n{USAGE}")
    if (options[FLAG_CONFIRMATION] or "").strip() == CONFIRMATION_PLACEHOLDER:
        return None, (
            f"the {FLAG_CONFIRMATION} is still the blank the command was printed with "
            f"({CONFIRMATION_PLACEHOLDER}). Replace it with your own words -- what goes on "
            "record has to be what you said, not what was printed for you to fill in -- then "
            "run it again. If you are not sure what to put there, ask your assistant to show "
            f"you the command with your own wording already in it.\n\n{USAGE}")
    return options, None


def resolve_conflict(project_root: str, capability_id: str, *, chosen_kind: str,
                     keep_disabled_sha256: str, reapproval_sha256: str,
                     operator_confirmation: str) -> List[str]:
    """Record the operator's settlement of an imported conflict, under the log's own lock.

    The head this commits against is read HERE rather than taken from the caller, because the
    operator's input is a pasted command line and a head is not something a person can hold.
    The two digests are what bind this to the conflict they were shown -- the append re-checks
    them against the conflict on disk and refuses a mismatch.
    """
    _validate_confirmation(operator_confirmation)
    # THE SAME READER THAT REPORTED THE CONFLICT. This read the log alone, so with no log on disk
    # -- every installed project -- it could not see the conflict it was being asked to settle.
    view = decision_for(project_root, capability_id)
    if view.status == DECISION_UNREADABLE:
        raise OperatorDecisionLogError(
            f"nothing was recorded -- {view.reason}. Nothing was changed.")
    if view.status != DECISION_CONFLICT:
        raise OperatorDecisionLogError(
            "nothing was recorded -- this capability has no unresolved imported decision "
            f"conflict to settle (its decision reads {view.status!r}). Nothing was changed.")
    transition = conflict_resolution_event(
        capability_id=capability_id, chosen_kind=chosen_kind,
        retrial_cycle_id=view.retrial_cycle_id or f"cyc-{_now_iso_z()}-{os.urandom(6).hex()}",
        keep_disabled_sha256=keep_disabled_sha256,
        reapproval_sha256=reapproval_sha256,
        operator_confirmation=operator_confirmation)
    if view.source == SOURCE_LEGACY:
        return [_settle_projected_conflict(project_root, transition)]
    return append_events(
        project_root, transitions=[transition],
        expected_capability_head_event_id=view.capability_head_event_id)


def _settle_projected_conflict(project_root: str, transition: Dict[str, Any]) -> str:
    """Settle a conflict between the two older stores, where no log exists.

    The same two checks the log's own append makes -- the shape, and that both digests name the
    conflict that stands NOW -- by calling the same two functions. Re-read under the lock, so a
    settlement cannot land against a picture that moved after it was printed. APPENDED, never
    replaced: each record is something the operator said.
    """
    checked = _validated_transition(transition)
    capability_id = checked["capability_id"]
    with _exclusive(project_root):
        view = decision_for(project_root, capability_id)
        if view.status != DECISION_CONFLICT or view.source != SOURCE_LEGACY:
            raise OperatorDecisionLogError(
                "nothing was recorded -- this capability's decision changed while this was being "
                f"settled (it now reads {view.status!r}). Nothing was changed.")
        _refuse_bypassing_a_conflict(view, checked)
        record = {
            "schema": RESOLUTION_SCHEMA,
            "resolution_id": f"odr-{_now_iso_z()}-{os.urandom(6).hex()}",
            "capability_id": capability_id,
            "chosen_kind": checked["chosen_kind"],
            "keep_disabled_sha256": checked["keep_disabled_sha256"],
            "reapproval_sha256": checked["reapproval_sha256"],
            "keep_disabled_record": view.evidence["keep_disabled_record"],
            "reapproval_record": view.evidence["reapproval_record"],
            "operator_confirmation": checked["operator_confirmation"],
            "resolved_at": _now_iso_z(),
        }
        _atomic_write(Path(project_root) / RESOLUTIONS_REL,
                      json.dumps(_read_settlements(project_root) + [record],
                                 indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        return record["resolution_id"]


def main(argv: Optional[List[str]] = None, project_root: Optional[str] = None) -> int:
    """The operator's entrypoint. The rendered resolution command runs THIS.

    A rendered command naming a module with no entrypoint would be a refusal naming an action the
    system cannot perform, which is the dead-end shape this whole family exists to remove.
    """
    options, error = parse_conflict_resolution_args(
        list(argv) if argv is not None else sys.argv[1:])
    if error:
        print(error)
        return EXIT_BAD_ARGS
    root = project_root or os.getcwd()
    try:
        resolve_conflict(
            root, options[FLAG_CAPABILITY],
            chosen_kind=options[FLAG_CHOOSE],
            keep_disabled_sha256=options[FLAG_KEEP_DISABLED_DIGEST],
            reapproval_sha256=options[FLAG_REAPPROVAL_DIGEST],
            operator_confirmation=options[FLAG_CONFIRMATION])
    except OperatorDecisionLogError as exc:
        print(f"REFUSED: {exc}")
        return EXIT_REFUSED
    print(f"Recorded. {options[FLAG_CAPABILITY]}'s decision is now "
          f"{options[FLAG_CHOOSE]}, in your own words, and the conflict is settled.")
    return EXIT_RECORDED


def conflict_resolution_event(*, capability_id: str, chosen_kind: str,
                              retrial_cycle_id: str,
                              keep_disabled_sha256: str, reapproval_sha256: str,
                              operator_confirmation: str) -> Dict[str, Any]:
    """The operator's explicit settlement of an imported conflict.

    It carries BOTH source digests so the append can verify this resolves the conflict that
    actually stands rather than a different one the operator was never shown.
    """
    return {
        "kind": EVENT_CONFLICT_RESOLVED,
        "capability_id": capability_id,
        "chosen_kind": chosen_kind,
        "retrial_cycle_id": retrial_cycle_id,
        "keep_disabled_sha256": keep_disabled_sha256,
        "reapproval_sha256": reapproval_sha256,
        "operator_confirmation": operator_confirmation,
    }


if __name__ == "__main__":  # pragma: no cover - operator entrypoint
    raise SystemExit(main())
