"""THE ONE AUTHORITY for what is currently holding a capability back.

Why this module exists, in one paragraph
-----------------------------------------
A pause used to be recorded in two independent places: a marker file under the paused-mechanisms
directory, and an entry in the pending-migration queue. Nothing joined them. The gate refused from
the markers; the classifier decided consent-versus-integrity from the queue. So a marker could
carry an unresolved integrity cause while the queue had already reduced to consent-only, and no
reader could tell -- a marker's ``canonical_id`` says WHOSE file it is, never WHICH cause it
represents. Owner is not cause. Two designs died on that seam, one by trying to cache the class
onto the marker and one by trying to bind a digest across it.

The line this module holds
---------------------------
**One append-only log of hold transitions, one reducer, and a typed result.** A hold is OPENED with
its own immutable identity, its class, its operation kinds and the evidence that caused it; it is
RESOLVED by an event naming that identity. Nothing infers a hold from a filename, a directory
listing, or the absence of a record.

What it deliberately does NOT do
---------------------------------
It does not decide anything. It reports what is active. The gate unions the operation kinds across
every active hold and **ignores attribution and class entirely** -- coarse, presence-based, exactly
as the standing safety rule requires. Only a separately-authorised, narrowly-scoped exception may
consult a hold's identity or class, and it does so through :func:`contributing_holds`, which is
deliberately a different call from :func:`union_op_kinds` so the two questions cannot be confused.

Fail-closed, and the states are distinct on purpose
----------------------------------------------------
``UNREADABLE`` (cannot be read or parsed) and ``MALFORMED`` (readable, structurally wrong) are both
refusals, and neither is ``OK`` with no holds. An absent log is ``ABSENT``, which is NOT "nothing is
holding anything" -- it means this authority has not been established yet, and a caller must fall
back to the legacy projection deliberately rather than by accident.
"""

import json
import os

from external_write import durable_write
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Tuple

try:  # pragma: no cover - platform probe, exercised by the fail-closed test
    import fcntl as _fcntl
except ImportError:  # pragma: no cover
    _fcntl = None

#: The log, under ``security/`` so it is committable and auditable alongside the other
#: operator-decision records.
LEDGER_REL = "security/capability_hold_ledger.json"
_LOCK_REL = "security/.capability_hold_ledger.lock"

SCHEMA = "capability-hold-ledger/v1"

EVENT_HOLD_OPENED = "hold_opened"
EVENT_HOLD_RESOLVED = "hold_resolved"

#: A hold's class. THIS MODULE OWNS THE VOCABULARY; every other reader imports it from here.
#:
#: ★ THE COMMENT THAT STOOD HERE ASSERTED THE OPPOSITE AND WAS FALSE IN BOTH HALVES. It read:
#: "Imported by name from the classifier rather than re-spelled: a second vocabulary for one
#: concept is how two readers come to disagree." No such import existed -- this module's
#: module-scope import closure is ITSELF, it imports nothing from the package -- and the three
#: names below were re-spelled, so the sentence describing the discipline sat directly on top of
#: the code violating it. The rule it stated was right; the claim about the code was not.
#:
#: AND THE DIRECTION IT NAMED WAS THE WRONG ONE. This module is the leaf, and it is where
#: ``_HOLD_CLASSES`` validates every event's class, so making it the source is cycle-free by
#: construction and keeps the definition next to its enforcement. Importing FROM the classifier
#: would make the module that owns the journal depend on the module that classifies queue
#: entries -- the dependency pointing away from the authority.
#:
#: The two spellings AGREED, which is exactly why this survived: a duplicate that agrees is
#: invisible until someone renames one half, and then two readers disagree about what a hold IS
#: with every test still green. Pinned now by a test rather than by this comment, because a
#: comment is what failed here.
HOLD_CONSENT = "consent"
HOLD_INTEGRITY = "integrity"
HOLD_UNKNOWN = "unknown"
_HOLD_CLASSES = frozenset({HOLD_CONSENT, HOLD_INTEGRITY, HOLD_UNKNOWN})

STATUS_OK = "ok"
STATUS_ABSENT = "absent"
STATUS_UNREADABLE = "unreadable"
STATUS_MALFORMED = "malformed"


class HoldLedgerError(Exception):
    """An append was refused. Nothing was written."""


class ActiveHold(NamedTuple):
    """One hold that is currently open, with the identity the permit path binds against."""
    hold_id: str
    cycle_id: str
    capability_id: str
    hold_class: str
    op_kinds: FrozenSet[str]
    cause_evidence: Tuple[Any, ...]


class HoldLedgerView(NamedTuple):
    """The reducer's typed result. Consumers read THIS, never the raw events.

    ``status`` is the whole answer to whether the view may be trusted. A caller that branches on
    ``holds`` without first checking ``status`` will read a refusal as "nothing is holding
    anything", which is the inversion this type exists to make impossible to write by accident.
    """
    status: str
    holds: Tuple[ActiveHold, ...]
    head_event_id: Optional[str]
    reason: str

    @property
    def trustworthy(self) -> bool:
        """True only for ``OK``. ``ABSENT`` is deliberately NOT trustworthy: it means this
        authority does not exist yet, which is a different fact from "no holds"."""
        return self.status == STATUS_OK


def _now_iso_z() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ledger_path(project_root: str):
    from pathlib import Path
    return Path(project_root) / LEDGER_REL


def _atomic_write(path, text: str) -> None:
    """This log's name for the ONE durable replacement. See ``durable_write``.

    Why the append matters enough to be durable: without the parent-directory fsync the rename
    itself is not guaranteed across a crash, so a committed append can vanish while its temp
    file is already gone -- a state transition with nothing on disk recording it.

    ★ THIS DOCSTRING USED TO ASSERT A UNIVERSAL AND IT WAS NOT TRUE. It read "the
    parent-directory fsync is the part the project's other atomic writers omit". Measured over
    the tree: **21** functions publish a file with ``os.replace``/``os.rename``; **16** omit
    that fsync and **5** perform it -- so the sentence was true of most and false of four,
    including the sibling in this same package whose own docstring already recorded that it had
    been repaired and that this sentence had gone stale. Corrected rather than deleted, because
    a count stated as a universal is the shape this project keeps finding.
    """
    durable_write.durable_replace(path, text, tmp_prefix=".hold_ledger.")


@contextmanager
def _exclusive(project_root: str):
    """FAILS CLOSED when POSIX advisory locking is unavailable.

    Same posture and the same reason as the trial journal's own lock: an unlocked
    read-modify-write can lose an append, and a lost append here is a hold transition that never
    became durable.
    """
    if _fcntl is None:
        raise HoldLedgerError(
            "the hold ledger refuses to record a transition without a cross-process lock: "
            "POSIX fcntl.flock is unavailable on this platform, so an atomic update cannot be "
            "guaranteed. Nothing was written.")
    lock_path = _ledger_path(project_root).parent / os.path.basename(_LOCK_REL)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(lock_path), "w", encoding="utf-8") as handle:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
        try:
            yield
        finally:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)


def _read_envelope(project_root: str):
    """Returns ``(status, events, reason)``. Never raises for an ordinary bad file."""
    path = _ledger_path(project_root)
    if not path.exists():
        return STATUS_ABSENT, [], "no hold ledger exists in this project yet"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return STATUS_UNREADABLE, [], f"the hold ledger could not be read or parsed: {exc!r}"
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return (STATUS_MALFORMED, [],
                f"the hold ledger does not declare schema {SCHEMA!r}, so its shape cannot be "
                "established")
    events = raw.get("events")
    if not isinstance(events, list):
        return STATUS_MALFORMED, [], "the hold ledger's events are not a list"
    return STATUS_OK, events, ""


def _reduce(events: List[Any]) -> HoldLedgerView:
    """Replay in order. A structurally impossible sequence is MALFORMED and refuses.

    REDUCE FIRST, THEN VALIDATE, and never fall back: a resolve naming a hold that was never
    opened is not "no hold", it is a log that cannot be trusted to say what is open.
    """
    open_holds: Dict[str, ActiveHold] = {}
    #: Every event id ever seen in this log, and every hold id ever OPENED -- both kept beyond
    #: the life of the thing they name, because both identities are immutable.
    #:
    #: EVENT IDS: without global uniqueness a log can read ``e1 -> e2 -> e1`` and the head
    #: RETURNS to an earlier value, so a writer holding a stale snapshot that ended at the first
    #: ``e1`` passes the compare-and-swap. That is an ABA failure at a write-authorizing surface.
    #:
    #: HOLD IDS: a resolved id may not be reopened. Reopening ``h1`` for a different capability
    #: and class makes every decision bound to ``h1`` ambiguous, which defeats the reason a hold
    #: has its own identity at all. Opening a DIFFERENT id after a resolve stays legal.
    seen_event_ids: set = set()
    ever_opened: set = set()
    head: Optional[str] = None
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            return HoldLedgerView(STATUS_MALFORMED, (), None,
                                  f"event {index} is not an object")
        kind = event.get("kind")
        event_id = event.get("event_id")
        hold_id = event.get("hold_id")
        if not (isinstance(event_id, str) and event_id.strip()):
            return HoldLedgerView(STATUS_MALFORMED, (), None,
                                  f"event {index} carries no usable event_id")
        if not (isinstance(hold_id, str) and hold_id.strip()):
            return HoldLedgerView(STATUS_MALFORMED, (), None,
                                  f"event {event_id!r} carries no usable hold_id")
        if event_id in seen_event_ids:
            return HoldLedgerView(
                STATUS_MALFORMED, (), None,
                f"event id {event_id!r} occurs more than once, so the log's head can return to "
                "an earlier value and a writer holding a stale view of it would be accepted")
        seen_event_ids.add(event_id)
        if event.get("prev_event_id") != head:
            return HoldLedgerView(
                STATUS_MALFORMED, (), None,
                f"event {event_id!r} does not chain to the previous event: the log's order "
                "cannot be established, so what is open cannot be established either")
        if kind == EVENT_HOLD_OPENED:
            if hold_id in open_holds:
                return HoldLedgerView(STATUS_MALFORMED, (), None,
                                      f"hold {hold_id!r} is opened twice without being resolved")
            if hold_id in ever_opened:
                return HoldLedgerView(
                    STATUS_MALFORMED, (), None,
                    f"hold {hold_id!r} was already opened and resolved earlier in this log; a "
                    "hold's identity is immutable, so reopening it would make any decision "
                    "bound to that identity ambiguous")
            ever_opened.add(hold_id)
            cid = event.get("capability_id")
            cls = event.get("hold_class")
            kinds = event.get("op_kinds")
            cyc = event.get("cycle_id")
            if not (isinstance(cid, str) and cid.strip()):
                return HoldLedgerView(STATUS_MALFORMED, (), None,
                                      f"hold {hold_id!r} names no capability")
            if cls not in _HOLD_CLASSES:
                return HoldLedgerView(
                    STATUS_MALFORMED, (), None,
                    f"hold {hold_id!r} declares class {cls!r}, which this build does not "
                    "recognise -- refusing rather than guessing what it means")
            if not (isinstance(kinds, list)
                    and kinds
                    and all(isinstance(k, str) and k.strip() for k in kinds)):
                return HoldLedgerView(STATUS_MALFORMED, (), None,
                                      f"hold {hold_id!r} declares no usable operation kinds")
            if not (isinstance(cyc, str) and cyc.strip()):
                return HoldLedgerView(STATUS_MALFORMED, (), None,
                                      f"hold {hold_id!r} names no cycle")
            causes = event.get("cause_evidence")
            open_holds[hold_id] = ActiveHold(
                hold_id=hold_id, cycle_id=cyc, capability_id=cid, hold_class=cls,
                op_kinds=frozenset(kinds),
                cause_evidence=tuple(causes) if isinstance(causes, list) else ())
        elif kind == EVENT_HOLD_RESOLVED:
            if hold_id not in open_holds:
                return HoldLedgerView(
                    STATUS_MALFORMED, (), None,
                    f"hold {hold_id!r} is resolved without being open")
            del open_holds[hold_id]
        else:
            return HoldLedgerView(
                STATUS_MALFORMED, (), None,
                f"event {event_id!r} declares kind {kind!r}, which this build does not "
                "recognise -- refusing rather than ignoring a transition it cannot read")
        head = event_id
    return HoldLedgerView(STATUS_OK, tuple(open_holds.values()), head, "")


def active_holds(project_root: str) -> HoldLedgerView:
    """THE reducer. Every consumer reads this; nobody reads the events."""
    status, events, reason = _read_envelope(project_root)
    if status != STATUS_OK:
        return HoldLedgerView(status, (), None, reason)
    return _reduce(events)


def _require_trustworthy(view: HoldLedgerView, question: str) -> None:
    """REFUSE to answer a question about holds from a view that cannot be trusted.

    ★ A SHAPE FIX, NOT A BUG FIX, and the difference is stated so nobody reads this as a
    discovered fail-open. An untrustworthy view carries ``holds=()``, so a reader that walked it
    got an EMPTY answer from an UNREADABLE or MALFORMED ledger and could read that as "nothing is
    holding anything" -- the exact inversion this module's own docstring says
    :class:`HoldLedgerView` exists to make impossible to write by accident. It said so while
    leaving the two functions that DO the walking trusting the caller to have checked.

    EVERY live caller was measured guarded before this was added, so nothing was fail-open in
    practice. What was wrong was the shape: the guarantee depended on each reader remembering,
    and a shape with no failure mode beats a guard on a shape that has one.

    ``ABSENT`` refuses too, deliberately. It does not mean "no holds"; it means this authority
    has not been established yet, which is why :attr:`HoldLedgerView.trustworthy` is False for
    it. A caller that wants the legacy projection in that case must CHOOSE it -- the gate does
    exactly that, checking the view itself and returning an empty set of its own -- rather than
    receive it by accident from a helper that answered anyway. That route is a project which
    predates this module, and turning it into a refusal would brick every one of them.
    """
    if not view.trustworthy:
        raise HoldLedgerError(
            f"refusing to answer {question} from a hold ledger that cannot be trusted "
            f"(status {view.status!r}): {view.reason}. An empty answer here would read as "
            "'nothing is holding anything', which is the opposite of what an unreadable "
            "ledger means.")


def union_op_kinds(view: HoldLedgerView) -> FrozenSet[str]:
    """The COARSE, ATTRIBUTION-FREE union -- what an ordinary write is refused against.

    Deliberately takes no capability and returns no attribution. A caller cannot accidentally
    narrow a hold through this function because there is nothing here to narrow it with.

    REFUSES an untrustworthy view rather than returning an empty union -- see
    :func:`_require_trustworthy`.
    """
    _require_trustworthy(view, "which operation kinds are held")
    out: set = set()
    for hold in view.holds:
        out.update(hold.op_kinds)
    return frozenset(out)


def contributing_holds(view: HoldLedgerView, op_kind: str) -> Tuple[ActiveHold, ...]:
    """Every active hold contributing ``op_kind``.

    A SEPARATE call from :func:`union_op_kinds`, on purpose. This one exposes identity and class,
    and it exists only for the narrowly-authorised exception that may act on them. Keeping the two
    questions in two functions is what stops the ordinary path from reaching the attributed answer.

    REFUSES an untrustworthy view rather than returning an empty tuple -- see
    :func:`_require_trustworthy`.
    """
    _require_trustworthy(view, f"which holds contribute {op_kind!r}")
    return tuple(h for h in view.holds if op_kind in h.op_kinds)


def derive_cycle_id(evidence: Any) -> str:
    """The CYCLE this hold belongs to, derived from the evidence that caused it.

    Deterministic and canonical: the same cause produces the same cycle, so re-running a
    reconcile does not invent a second cycle for one fact. A FRESH cause -- a new revocation, a
    new violation -- produces a different digest and therefore a new cycle, which is the
    invalidation this needs obtained structurally rather than by polling anything.

    A new minted identifier was considered and rejected: the queue entry's own
    capability+cause+recorded-at identity is already what a decision binds to in this package, and
    a second identity for one concept is how two readers come to disagree.

    ONE BOUND, INHERITED AND STATED: the evidence carries second-resolution timestamps, so two
    causes of the same kind for one capability inside the same second share a cycle. That bound
    is the queue entry identity's own, disclosed there, and this derivation does not widen it.

    ★ A TOP-LEVEL SEQUENCE IS CANONICALISED BY SORTING ITS SERIALISED MEMBERS, and that is a
    correction rather than a refinement. ``sort_keys`` canonicalises MAPPING key order but says
    nothing about LIST order -- and the evidence arrives as a list in whatever order the migration
    queue happened to be in. Any of the writers that rewrite that queue can reorder it, so a
    purely cosmetic reordering produced a different cycle, hence a different hold identity, and
    the recorder then resolved the live hold and opened a replacement as though the cause had
    MOVED when nothing about it had changed. Sorting the members makes the cycle a property of the
    SET of evidence rather than of the order it was read in. Order within a member is untouched,
    because that order is the member's own content.
    """
    import hashlib
    if isinstance(evidence, (list, tuple)):
        members = sorted(
            json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
            for item in evidence)
        payload = json.dumps(members, ensure_ascii=False)
    else:
        payload = json.dumps(evidence, sort_keys=True, ensure_ascii=False, default=str)
    return "cyc-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def derive_hold_id(capability_id: str, cycle_id: str, hold_class: str,
                   op_kinds: List[str]) -> str:
    """A hold's identity, deterministic in its capability, its cause, AND its enforcement payload.

    Deliberately NOT random. A random id would make "open a hold for this cause" non-idempotent,
    so a reconcile that runs on every status read would append a new hold on every read -- and the
    reducer would then refuse the log as having one hold opened twice, which is a self-inflicted
    brick. Derived, the second attempt produces the same id and is recognisable as already open.

    ★ THE PAYLOAD IS PART OF THE IDENTITY, and it was not always. Keyed on capability and cycle
    alone, a hold whose CAUSE was unchanged but whose operation kinds had MOVED recomputed the
    same id, so the recorder saw it as already open and returned -- leaving the log asserting the
    stale kinds while the marker carried the new ones. Under ledger-only authority that is a
    failure to refuse the kind actually held. With the payload in the identity, a payload change
    yields a DIFFERENT id, which the recorder then handles through the path it already has for a
    moved cause: resolve the old hold and open the new one, in ONE transaction.

    Operation kinds are sorted and de-duplicated first, so the identity does not depend on the
    order a caller happened to build its list in.
    """
    import hashlib
    kinds = "\x1f".join(sorted(set(op_kinds or ())))
    return "hold-" + hashlib.sha256(
        f"{capability_id}\x00{cycle_id}\x00{hold_class}\x00{kinds}".encode("utf-8")
    ).hexdigest()[:24]


def active_holds_for(view: "HoldLedgerView", capability_id: str) -> Tuple[ActiveHold, ...]:
    """EVERY active hold this capability has. Never raises; the caller checks ``view``.

    ★ PLURAL, AND THAT REPLACES A SINGULAR ACCESSOR RATHER THAN SUPPLEMENTING IT. The reducer
    keys by hold id, so two distinct causes can hold one capability at the same time -- which is
    the whole point of a hold having its own identity instead of borrowing the marker's. The
    singular form returned the FIRST match and stopped, so a caller clearing a capability could
    resolve one hold and leave another open: the marker gone, the log still holding, and nothing
    left to explain why. Under ledger authority that is an unclearable refusal.

    The singular accessor is REMOVED rather than kept beside this one. Both of its callers are
    changed here, so nothing is left pointing at it -- and leaving a singular accessor in place
    would simply invite the same defect from the next caller. A shape with no failure mode beats
    a guard on a shape that has one.
    """
    return tuple(h for h in view.holds if h.capability_id == capability_id)


def _validated_transition(t: Any) -> Dict[str, Any]:
    """Shape-check ONE requested transition. Raises before any lock is taken.

    Validation happens outside the lock deliberately: a malformed request is the caller's bug and
    must not make other writers wait, and it must never reach the point where a partial write is
    conceivable.
    """
    if not isinstance(t, dict):
        raise HoldLedgerError("a hold transition must be an object; nothing was written")
    kind = t.get("kind")
    if kind not in (EVENT_HOLD_OPENED, EVENT_HOLD_RESOLVED):
        raise HoldLedgerError(f"unknown hold-ledger event kind {kind!r}; nothing was written")
    hold_id = t.get("hold_id")
    if not (isinstance(hold_id, str) and hold_id.strip()):
        raise HoldLedgerError("a hold transition needs a hold_id; nothing was written")
    if kind == EVENT_HOLD_OPENED:
        # ★ VALIDATE, NEVER COERCE. This block replaces a ``list(... or [])`` in the commit
        # builder, and the coercion was a FAIL-OPEN rather than a tidiness problem: ``list()``
        # accepts any iterable, so a caller passing the STRING "gmail.labels.modify" recorded
        # ['g','m','a','i','l', ...] -- a list of non-empty strings, which the reducer's own
        # shape check then accepted. The log read OK while the operation actually named was NOT
        # held, so a caller type error silently SHRANK the refusal set. Two independent reviewers
        # found this from the same line.
        kinds = t.get("op_kinds")
        if not isinstance(kinds, list) or not kinds:
            raise HoldLedgerError(
                "a hold must declare its operation kinds as a non-empty list; a string or any "
                "other iterable is refused rather than exploded into its elements. Nothing was "
                "written.")
        if not all(isinstance(k, str) and k.strip() for k in kinds):
            raise HoldLedgerError(
                "every operation kind must be a non-blank string; nothing was written")
        evidence = t.get("cause_evidence")
        if evidence is not None and not isinstance(evidence, list):
            raise HoldLedgerError(
                "a hold's cause evidence must be a list; a mapping would be reduced to its keys "
                "and a string to its characters. Nothing was written.")
    return t


def _same_transition(durable: Any, requested: Dict[str, Any]) -> bool:
    """Do a durable event and a requested transition describe the SAME thing?

    Compared on the LOGICAL fields only. ``at`` is excluded because it is minted at commit time
    and a retry legitimately arrives later; ``prev_event_id`` is excluded because it is checked
    separately and directly against the caller's expected head.
    """
    if not isinstance(durable, dict):
        return False
    if durable.get("kind") != requested.get("kind"):
        return False
    if durable.get("hold_id") != requested.get("hold_id"):
        return False
    if requested.get("kind") != EVENT_HOLD_OPENED:
        return True
    if durable.get("capability_id") != requested.get("capability_id"):
        return False
    if durable.get("hold_class") != requested.get("hold_class"):
        return False
    if durable.get("cycle_id") != requested.get("cycle_id"):
        return False
    return list(durable.get("op_kinds") or []) == list(requested.get("op_kinds") or [])


def establish_ledger(project_root: str, *, initial_holds: List[Any]) -> List[str]:
    """CREATE the ledger. The ONLY operation permitted against an ABSENT one, and it never merges.

    Separated from :func:`append_events` because conflating the two let a log be created as a
    side effect of recording one hold -- see the refusal in that function for the full path and
    why an understating ledger is fail-open once this log is the authority.

    ``initial_holds`` MAY BE EMPTY, deliberately. "This authority is established and nothing is
    held" is a different fact from "this authority does not exist yet", and only the first can be
    stated by a project whose markers hold nothing. :attr:`HoldLedgerView.trustworthy` already
    draws that line -- ABSENT is not trustworthy -- so a project with no holds needs a way to be
    OK-and-empty rather than absent.

    REFUSES once a ledger exists in ANY state, including one that cannot be read: creating over an
    unreadable log would destroy holds nobody could enumerate, and merging into a log whose head
    was never read is the lost update the exclusive lock exists to prevent.

    The whole batch is validated against the END STATE before anything lands, exactly as an append
    is, so an establishment cannot produce a log this module would then refuse to read.
    """
    if not isinstance(initial_holds, list):
        raise HoldLedgerError(
            "establishing a hold ledger needs a list of initial holds (possibly empty); "
            "nothing was written")
    checked = [_validated_transition(t) for t in initial_holds]

    with _exclusive(project_root):
        status, events, reason = _read_envelope(project_root)
        if status != STATUS_ABSENT:
            raise HoldLedgerError(
                f"a hold ledger already exists here (status {status!r}); this creates one and "
                "never merges into one. Nothing was written.")

        candidate: List[Dict[str, Any]] = []
        prev: Optional[str] = None
        new_ids: List[str] = []
        for t in checked:
            new_id = t.get("event_id") or f"hev-{_now_iso_z()}-{os.urandom(6).hex()}"
            event: Dict[str, Any] = {
                "kind": t["kind"], "event_id": new_id, "prev_event_id": prev,
                "hold_id": t["hold_id"], "at": _now_iso_z(),
            }
            if t["kind"] == EVENT_HOLD_OPENED:
                event.update({
                    "capability_id": t.get("capability_id"),
                    "hold_class": t.get("hold_class"),
                    "op_kinds": list(t["op_kinds"]),
                    "cycle_id": t.get("cycle_id"),
                    "cause_evidence": list(t.get("cause_evidence") or []),
                })
            candidate.append(event)
            new_ids.append(new_id)
            prev = new_id

        probe = _reduce(candidate)
        if probe.status != STATUS_OK:
            raise HoldLedgerError(
                f"that would establish a hold ledger this module could not read: {probe.reason}. "
                "Nothing was written.")
        _atomic_write(_ledger_path(project_root),
                      json.dumps({"schema": SCHEMA, "events": candidate},
                                 indent=2, sort_keys=True, ensure_ascii=False) + '\n')
        return new_ids


def append_events(project_root: str, *, transitions: List[Any],
                  expected_head_event_id: Optional[str]) -> List[str]:
    """THE commit. Append N transitions as ONE transaction: one lock, one compare-and-swap, one
    write, and the whole batch validated against the END STATE before anything lands.

    ★ WHY A BATCH IS THE PRIMITIVE AND A SINGLE APPEND IS THE SPECIAL CASE. Some transitions are
    only meaningful together. Resolving a hold whose cause moved and opening its replacement is
    one fact about the world; performed as two separate commits, a crash or a competing writer
    between them leaves the old hold resolved and the new one never opened -- so the log reports
    NO active hold for a capability that is genuinely held. That is fail-OPEN at a
    write-authorizing surface, and no amount of care at the call site fixes it, because the window
    is between the two commits rather than inside either.

    The same reasoning covers deriving a whole project's holds at once: a partial derivation
    UNDERSTATES what is held, and because this module never merges into a log whose head it did
    not read, an understating log can never afterwards be completed. The partial outcome would be
    permanent.

    ``expected_head_event_id`` is the caller's view of the head when it decided. A caller that did
    not see the current head does not get to append -- otherwise two writers racing produce a log
    whose order records neither decision.

    IDEMPOTENT ON RETRY: when every transition supplies an ``event_id`` and the log already ends
    with exactly those ids in order, this returns them without appending duplicates. A lost
    success message must not become a second transition, and must not be reported as "nothing
    recorded".

    AN EMPTY BATCH IS REFUSED rather than quietly succeeding: "commit nothing" is indistinguishable
    from a caller that computed its transitions wrongly, and silence must refuse.
    """
    if not isinstance(transitions, list) or not transitions:
        raise HoldLedgerError(
            "a hold-ledger commit needs at least one transition; nothing was written")
    checked = [_validated_transition(t) for t in transitions]

    with _exclusive(project_root):
        status, events, reason = _read_envelope(project_root)
        if status in (STATUS_UNREADABLE, STATUS_MALFORMED):
            raise HoldLedgerError(
                f"the hold ledger cannot be appended to because it cannot be trusted: {reason}. "
                "Nothing was written.")
        # ★ APPENDING IS NOT CREATING, and until this refusal existed it was. An ABSENT ledger
        # reduces to an EMPTY event list, which reduces to OK with a ``None`` head -- and ``None``
        # is exactly the head a first-time caller supplies. So every check below passed and the
        # append CREATED the log.
        #
        # THAT DEFEATED :func:`bootstrap_hold_ledger`'s whole safety argument. It aborts rather
        # than derive a partial ledger, on the stated ground that it "can never afterwards
        # complete a log it partly wrote" -- true of that function, and false of the system,
        # because its caller records one capability's hold on the very next statement and THAT
        # created the log. A project whose bootstrap declined to write an understating ledger
        # ended up with one anyway: present, reducing OK, reporting trustworthy, holding one
        # capability while its markers held several.
        #
        # Understating a hold set is fail-OPEN at a write-authorizing surface. It is masked while
        # the gate unions this log WITH the markers, and it stops being masked the moment this log
        # is the authority -- which is the point of establishing it properly instead.
        if status == STATUS_ABSENT:
            raise HoldLedgerError(
                "there is no hold ledger to append to; one must be established first. Nothing "
                "was written. Creating a log as a side effect of recording a single hold is how "
                "a ledger comes to understate what is held, so this refuses rather than "
                "creates -- see establish_ledger.")
        view = _reduce(events)
        if view.status != STATUS_OK:
            raise HoldLedgerError(
                f"the hold ledger cannot be appended to: {view.reason}. Nothing was written.")

        supplied = [t.get("event_id") for t in checked]
        if all(isinstance(s, str) and s.strip() for s in supplied) and len(events) >= len(supplied):
            tail_events = events[-len(supplied):]
            tail = [e.get("event_id") if isinstance(e, dict) else None for e in tail_events]
            if tail == supplied:
                # ★ AN ID MATCH IS NOT A RETRY. Two further things must hold, and both were
                # missing: the matched run must sit exactly where this caller expected to append
                # (its predecessor is the head the caller decided against), and it must DESCRIBE
                # THE SAME TRANSITIONS. Without the second, a caller could reuse an event id for
                # an entirely different hold, capability, class and operation kind, pass a stale
                # expected head, and be told it succeeded -- while nothing was written and the
                # durable event meant something else. This check ran BEFORE the head check, so it
                # bypassed that too.
                first_prev = tail_events[0].get("prev_event_id") \
                    if isinstance(tail_events[0], dict) else None
                if first_prev != expected_head_event_id:
                    raise HoldLedgerError(
                        "these event ids are already in the log but not where this decision "
                        "expected to append them: the run follows "
                        f"{first_prev!r} and this caller expected to follow "
                        f"{expected_head_event_id!r}. Nothing was written; re-read the current "
                        "state and decide again.")
                for durable, requested in zip(tail_events, checked):
                    if not _same_transition(durable, requested):
                        raise HoldLedgerError(
                            "an event id in this batch is already in the log describing a "
                            "DIFFERENT transition, so this cannot be a retry of it. Nothing was "
                            "written.")
                return list(supplied)

        if view.head_event_id != expected_head_event_id:
            raise HoldLedgerError(
                "the hold ledger moved since this decision was made: expected the log to end at "
                f"{expected_head_event_id!r} and it ends at {view.head_event_id!r}. Nothing was "
                "written; re-read the current state and decide again.")

        candidate = list(events)
        prev = view.head_event_id
        new_ids: List[str] = []
        for t in checked:
            new_id = t.get("event_id") or f"hev-{_now_iso_z()}-{os.urandom(6).hex()}"
            event: Dict[str, Any] = {
                "kind": t["kind"], "event_id": new_id, "prev_event_id": prev,
                "hold_id": t["hold_id"], "at": _now_iso_z(),
            }
            if t["kind"] == EVENT_HOLD_OPENED:
                event.update({
                    "capability_id": t.get("capability_id"),
                    "hold_class": t.get("hold_class"),
                    "op_kinds": list(t["op_kinds"]),
                    "cycle_id": t.get("cycle_id"),
                    "cause_evidence": list(t.get("cause_evidence") or []),
                })
            candidate.append(event)
            new_ids.append(new_id)
            prev = new_id

        probe = _reduce(candidate)
        if probe.status != STATUS_OK:
            raise HoldLedgerError(
                f"that transition would make the hold ledger unreadable: {probe.reason}. "
                "Nothing was written.")
        _atomic_write(_ledger_path(project_root),
                      json.dumps({"schema": SCHEMA, "events": candidate},
                                 indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        return new_ids


def append_event(project_root: str, *, kind: str, hold_id: str,
                 expected_head_event_id: Optional[str],
                 capability_id: Optional[str] = None,
                 hold_class: Optional[str] = None,
                 op_kinds: Optional[List[str]] = None,
                 cycle_id: Optional[str] = None,
                 cause_evidence: Optional[List[Any]] = None,
                 event_id: Optional[str] = None) -> str:
    """Append ONE transition. A one-element ``append_events``, and deliberately nothing more.

    There is exactly ONE commit implementation in this module. This function exists because most
    callers genuinely have one transition to record and should not have to build a list to say so
    -- not because a single append is a different operation.
    """
    ids = append_events(
        project_root,
        transitions=[{
            "kind": kind, "hold_id": hold_id, "capability_id": capability_id,
            "hold_class": hold_class, "op_kinds": op_kinds, "cycle_id": cycle_id,
            "cause_evidence": cause_evidence, "event_id": event_id,
        }],
        expected_head_event_id=expected_head_event_id)
    return ids[-1]
