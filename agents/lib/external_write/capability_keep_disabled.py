"""The operator's terminal decision to leave a capability SWITCHED OFF -- and the ONE
sanctioned exit from a consent-class re-trial entry.

The state this exists for
--------------------------
A capability's live-write approval is revoked for one of two CONSENT reasons: the operator
took the approval back (``acceptance_repudiated``), or their approved code moved underneath
them (``acceptance_stale``). Either way a re-trial entry lands on the pending-migration queue,
the capability is paused, and the project is held non-green until somebody acts.

Nothing in this package could settle that entry. A machine may close a BUILD-TIME REPAIR
ticket -- whether a flagged file was repaired is a fact this side can verify -- but whether an
operator still consents to a capability writing to their real records is not, and a machine
settling it would be forging consent. So the entry stayed open forever, and the withdrawal
entry's own next-step text ended "If you do not want it back, leave it as it is -- it stays
off": an outcome the mechanism did not have. Leaving it as it is kept the entry open, the
project non-green, and the decision pending indefinitely.

What this module is, and what it is emphatically NOT
-----------------------------------------------------
It records the operator's decision that the capability STAYS OFF, and settles the entry on the
strength of that decision. **It does not switch anything on, and there is no path through it
by which a capability becomes runnable again.** That is not a limitation to be lifted later by
adding a flag; it is the design. The blocking condition is the OPEN ENTRY -- which holds the
project non-green and the operator's decision pending -- not the capability being off. The
capability being off is the safe state.

Two independent things make "nothing here unpauses anything" structural rather than promised:

1. **The queue entry is never removed.** It is settled by a record kept elsewhere and joined
   to the entry on read. This is not a storage preference. With nothing queued,
   ``lifecycle_state.reconcile_state`` takes its third branch and runs
   ``_pause_release_is_proven``, which RELEASES a pause marker whose recorded build-time
   causes have all been repaired -- and a marker that recorded gate-violation causes and was
   LATER held open by a withdrawn approval is kept shut by the open-entry branch condition
   ALONE, as that function's own docstring states. Removing the entry would therefore have
   been an unpause path, reachable on exactly the estate shape this exists for. The
   entry-survives property is asserted by test, including that hazard case.
2. **This module never writes ``accepted``, never touches a pause marker, and never deletes a
   file.** Asserted over this module's own source, not just its behaviour.

What binds the decision, and what deliberately does not
--------------------------------------------------------
The decision binds to the **re-trial EVENT** -- the capability, the declared cause, and when
that cause was recorded -- and to nothing else. It does NOT stay bound to the capability's
code, and that is the whole reason this design is cheap: the capability stays disabled
regardless of what the code does next, so there is nothing for a code change to invalidate.
No ongoing hash invalidation exists here and none is needed. A record whose event is no longer
on the queue simply does not bind, so a FRESH revocation -- which replaces the entry and
stamps a new time -- puts the decision back in front of the operator automatically.

The **authorization snapshot** is a different thing with a different job: it is what the
operator was shown, recorded verbatim in the decision, and its digest is the compare-and-swap
token. If anything security-relevant moved between the operator reading the offer and running
the command, the command REFUSES and prints a fresh one. Hash-binding to a FILE -- the
``needs_person`` acknowledgement's rule -- is the wrong analogy here: a re-trial entry is not
about a file. This reuses that ceremony's SHAPE (explicit, recorded verbatim, visible,
audited, never automatic) and not its key.

The four properties that keep this from being a hole
-----------------------------------------------------
1. **Explicit.** Never automatic. The operator confirms in their own words and that text is
   stored verbatim. A blank, whitespace-only, absent or still-placeholder confirmation
   refuses, and a refusal writes nothing at all.
2. **Compare-and-swap.** The decision is refused unless the authorization picture is still the
   one the operator was shown.
3. **Visible.** The capability stays paused, stays listed in ``paused_capabilities``, and is
   named with the operator's own words in the health surface's decided-off list. Settled never
   means invisible, and it never means healthy.
4. **Audited.** A committable JSON artifact under ``security/``, carrying who decided what,
   when, and against exactly which picture.

Enforcement ceiling (disclosure): build-time + operator-as-approver, NOT a runtime or OS
sandbox -- the same ceiling every module in this package discloses. This records a decision; it
does not make anything safe, and it is not a claim that nothing can edit a trust file by hand.

Stdlib only -- no third-party dependencies. The only non-stdlib imports are sibling modules of
this same trusted package.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# sys.path bootstrap (mirrors ``writer_acknowledgement.py`` / ``trial_journal.py``): make the
# package parent importable when this file is run as a direct script from the project root,
# which is exactly how the operator invokes it.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write.acceptance_ceremony import reduce_acceptance_log  # noqa: E402
from external_write.capability_identity import (  # noqa: E402
    build_capability_index,
    CAPABILITIES_DIR_REL,
    CAPABILITY_FILE_SUFFIX,
    IdentityResolutionError,
)
# THE one classification of "is this a re-trial entry of the queue writer's own family for
# this capability", imported rather than re-derived. The writer's replace clause and this
# exit's selection are the same question, and a second implementation of it would be the
# defect: this exit must settle exactly the entries that writer owns, and no others.
from external_write.lifecycle_state import (  # noqa: E402
    ACCEPTANCE_LOG_REL,
    DESCRIPTOR_SET_REL,
    is_retrial_family_entry,
    MIGRATION_QUEUE_REL,
    PHASE_ID_KEY,
)

__all__ = [
    "CONFIRMATION_PLACEHOLDER",
    "CapabilityKeepDisabledError",
    "DECISIONS_REL",
    "DECISION_SCHEMA",
    "EXIT_BAD_ARGS",
    "EXIT_RECORDED",
    "EXIT_REFUSED",
    "FLAG_CAPABILITY",
    "FLAG_CONFIRMATION",
    "FLAG_DECISION_REF",
    "KEEP_DISABLED_COMMAND_NAME",
    "KEEP_DISABLED_ENTRYPOINT_REL",
    "SNAPSHOT_SCHEMA",
    "USAGE",
    "authorization_snapshot",
    "effect_of_recording",
    "new_decision_id",
    "keep_capability_disabled",
    "keep_disabled_command",
    "parse_keep_disabled_args",
    "pending_capability_decisions",
    "settled_capability_decisions",
    "snapshot_digest",
]


#: The project-relative path of THIS file in an emitted operator project. Spelled once,
#: here, because several surfaces render a command that points at it.
KEEP_DISABLED_ENTRYPOINT_REL = "agents/lib/external_write/capability_keep_disabled.py"
#: The name this command is enrolled under in ``command_manifest``. Imported by the test that
#: pins the enrolled prefix against the entrypoint that makes it real.
KEEP_DISABLED_COMMAND_NAME = "keep-capability-disabled"

#: The audited store of terminal keep-disabled decisions. Under ``security/``, committable,
#: and the same shape convention as the writer-acknowledgement store beside it.
DECISIONS_REL = "security/capability_keep_disabled_decisions.json"
DECISION_SCHEMA = "capability-keep-disabled-decision-v1"
SNAPSHOT_SCHEMA = "capability-authorization-snapshot-v1"

FLAG_CAPABILITY = "--capability"
FLAG_DECISION_REF = "--decision-ref"
FLAG_CONFIRMATION = "--operator-confirmation"

#: What goes where the operator's own words go, in a command rendered BEFORE they have said
#: them. Deliberately carries no apostrophe: the rendered command quotes every interpolated
#: value, and an apostrophe inside a single-quoted shell argument turns a paste-ready line
#: into a puzzle. Same constant and same reasoning as the acknowledgement command's.
CONFIRMATION_PLACEHOLDER = "<what you said, word for word>"

# Process exit codes, following this package's existing CLI convention.
EXIT_RECORDED = 0
EXIT_REFUSED = 1
EXIT_BAD_ARGS = 2

#: The security-relevant descriptor fields the snapshot pins. Each one changes what a live
#: write would be ALLOWED TO DO, so a decision taken against one picture must not silently
#: carry over to another. Declared as a tuple so the set is one list, read in one place.
SNAPSHOT_DESCRIPTOR_FIELDS = (
    "surface",
    "risk_class",
    "declared_test_target",
    "blast_radius_cap",
    "accepted",
)

USAGE = (
    f"Usage: python3 {KEEP_DISABLED_ENTRYPOINT_REL} "
    f"{FLAG_CAPABILITY} <the capability's name> "
    f"{FLAG_DECISION_REF} <the reference printed with this command> "
    f"{FLAG_CONFIRMATION} <your own words, on one line>\n"
    "Records that you have decided to leave ONE switched-off capability switched off.\n"
    "It settles the decision you were being asked for. It does NOT switch anything on, and "
    "it does not make anything safe.\n"
    "The capability stays off and stays listed as off.\n"
    "Run it from your project's top folder, and use the command exactly as it was printed "
    "for you -- if the situation has changed since then it will say so and print a new one.\n"
    f"Exit codes: {EXIT_RECORDED} = recorded; "
    f"{EXIT_REFUSED} = not recorded (it says why); "
    f"{EXIT_BAD_ARGS} = the command was not understood."
)


class CapabilityKeepDisabledError(Exception):
    """A refusal to record a keep-disabled decision. Always carries a plain-language,
    operator-facing reason -- never a raw traceback (this package's "no raw errors to the
    operator" convention)."""


# ---------------------------------------------------------------------------
# Reading what is on disk. Every reader here is fail-CLOSED in the direction that
# matters: an existing-but-unreadable file must never present as "nothing pending"
# (which would hide a decision the operator owes) nor as "already decided" (which
# would present a consent record that is not there).
# ---------------------------------------------------------------------------

def _now_iso_z() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json_list(path: Path, what: str) -> List[Any]:
    """A JSON array off disk. An ABSENT file is a NORMAL input and reads as ``[]``. An
    existing file that cannot be read, does not parse, or is not an array RAISES -- never a
    silent empty list, because every caller here treats empty as "nothing to act on"."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- {what} could not be read, so it is not possible to "
            "tell where this capability stands. Nothing was changed.") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- {what} is there but is not valid JSON, so it is not "
            "possible to tell where this capability stands. Nothing was changed. Ask your "
            "assistant to look at that file with you.") from exc
    if not isinstance(data, list):
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- {what} is there but is not the list it should be. "
            "Nothing was changed. Ask your assistant to look at that file with you.")
    return data


def _atomic_write(path: Path, text: str) -> None:
    """Temp file + fsync + os.replace -- mirrors the acknowledgement store's own atomic write
    so a crash mid-write never leaves a truncated record store."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".keep_disabled.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(path))
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise


def _resolve_canonical_id(project_root: str, capability_id: str) -> str:
    """The canonical id for what the operator typed, or a plain-language refusal. Resolved
    through the package's own identity index rather than matched by filename -- identity is
    joined on declared values here as everywhere else."""
    try:
        index = build_capability_index(project_root)
        return index.resolve(capability_id, "module_stem").canonical_id
    except IdentityResolutionError as exc:
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- {capability_id!r} does not name a capability in this "
            "project, so there is nothing to record a decision about. Nothing was changed. "
            f"Use the name exactly as it was printed for you.\n\n{exc}") from exc


def retrial_entry_for(project_root: str, canonical_id: str) -> Optional[Dict[str, Any]]:
    """The ONE open re-trial-class entry for this capability, or ``None``.

    Selection is ``lifecycle_state.is_retrial_family_entry`` -- the same predicate the queue
    writer's own replace clause uses, imported rather than re-derived -- so this settles
    exactly the entries that writer owns. A contract-class (gate-violation) entry, an entry
    for another capability, and any entry carrying a ``writer_relpath`` are all invisible
    here, whatever their ``reason`` text says.

    More than one is not expected (that writer replaces its own family rather than appending),
    and if it ever happened the FIRST is returned: a decision settles one event, and settling
    two events on one confirmation would be recording consent the operator did not give twice.
    """
    for entry in _read_json_list(Path(project_root) / MIGRATION_QUEUE_REL,
                                 "the list of things queued for repair "
                                 f"({MIGRATION_QUEUE_REL})"):
        if is_retrial_family_entry(entry, canonical_id):
            return entry
    return None


def retrial_event_of(entry: Any) -> Optional[Dict[str, Any]]:
    """This entry's identity AS AN EVENT: the capability, the declared cause, and when the
    cause was recorded. ``None`` for an entry that cannot supply one.

    THIS, and nothing else, is what a decision binds to. Not the entry's ``reason`` (which has
    already drifted once on a real operator estate), not its ``suggested_next_step`` (rewritten
    by upgrades), and not the capability's code (which the decision deliberately does not track
    -- the capability stays off regardless of what the code does next).

    A fresh revocation stamps a new ``requested_at``, so it produces a new event and a prior
    decision stops binding -- which is exactly the invalidation this needs, obtained
    structurally rather than by polling anything.

    ONE BOUND, STATED: ``requested_at`` is second-resolution, so two revocations of the same
    capability with the same cause inside the same second would share an event identity and a
    decision taken on the first would carry to the second. Reaching that requires a revoke,
    a re-acceptance and a second revoke within one second; it is disclosed rather than
    defended against, because the defence (hashing the whole entry) would void a decision
    every time an upgrade rewrote the entry's wording, which is the failure that actually
    happens.
    """
    if not isinstance(entry, dict):
        return None
    mechanism_id = entry.get("mechanism_id")
    requested_at = entry.get("requested_at")
    if not (isinstance(mechanism_id, str) and mechanism_id):
        return None
    if not (isinstance(requested_at, str) and requested_at):
        return None
    kind = entry.get("kind")
    if kind is not None and not isinstance(kind, str):
        return None
    return {"mechanism_id": mechanism_id, "kind": kind, "requested_at": requested_at}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _field_snapshot(entry: Optional[Dict[str, Any]], key: str) -> Dict[str, Any]:
    """A descriptor field recorded so that ABSENT and ``null`` cannot collapse.

    A plain ``dict.get`` returns ``None`` for both, and on the real operator estate one
    capability carries a ``surface`` key and the other carries none at all -- so "nobody
    declared a surface" and "the surface is declared as nothing" would have hashed identically.
    Recorded as a two-field form instead, which is unambiguous in JSON and needs no sentinel
    value a descriptor could itself contain."""
    if not isinstance(entry, dict) or key not in entry:
        return {"present": False}
    return {"present": True, "value": entry[key]}


def _capability_module_sha256(root: Path, canonical_id: str) -> str:
    """The capability module's bytes, or a REFUSAL. Never a null that hashes like a value.

    ★ THIS RETURNED ``None`` ON ANY ``OSError`` AND THE SNAPSHOT HASHED THAT ``None`` AS
    ORDINARY CONTENT. So an unreadable module produced a STABLE, deterministic snapshot digest,
    and a compare-and-swap against it kept matching on every later call -- the pin silently not
    happening, in the one field a decision that moves a capability TOWARD being on may not
    ignore. The sibling re-approval store's own docstring gives that field as the reason its
    binding is stricter than this module's.

    It also made ``authorization_snapshot``'s own promise false. That docstring says it raises
    "when a file that exists cannot be read -- never a snapshot of a picture it could not see",
    and it kept that promise for the descriptor set and the acceptance log and broke it here.

    WHY REFUSING IS SAFE RATHER THAN A NEW WAY TO GET STUCK, measured before it was written:
    the offers builder ALREADY wraps its call in ``except CapabilityKeepDisabledError: continue``
    with a comment describing exactly this case, so an unreadable capability simply gets no
    offer instead of one whose command could not run. The catch was written; only the raise was
    missing. The recording path propagates, which is the point -- an operator would otherwise
    have been refused by the STALE-REFERENCE branch instead, told the situation had changed
    when what actually happened is that their code could not be read.

    A DELETED module does not reach here: the identity index enumerates capability modules on
    disk, so it fails to resolve first. That is incidental coverage, not a second guarantee.
    """
    relpath = f"{CAPABILITIES_DIR_REL}/{canonical_id}{CAPABILITY_FILE_SUFFIX}"
    try:
        return hashlib.sha256((root / relpath).read_bytes()).hexdigest()
    except OSError as exc:
        raise CapabilityKeepDisabledError(
            "nothing was recorded -- this capability's own code could not be read, so the "
            "picture you would be deciding about cannot be built and recording an answer "
            "against it would put your decision on file against something nobody looked at. "
            f"Nothing was changed. The file is {relpath} -- restore it, or fix its "
            "permissions, then try again.") from exc


def authorization_snapshot(project_root: str, capability_id: str) -> Dict[str, Any]:
    """The canonical picture the operator is deciding against, and the thing whose digest is
    the compare-and-swap token.

    It carries the re-trial event and its cause; the canonical capability id; the security-
    relevant descriptor fields (each one changes what a live write would be allowed to do);
    the capability module's current bytes; and the acceptance log's own reduced answer, which
    is the causal acceptance/withdrawal record.

    Raises ``CapabilityKeepDisabledError`` when there is no re-trial entry to decide about, or
    when a file that exists cannot be read -- never a snapshot of a picture it could not see.
    """
    root = Path(project_root).resolve()
    canonical_id = _resolve_canonical_id(str(root), capability_id)
    entry = retrial_entry_for(str(root), canonical_id)
    event = retrial_event_of(entry)
    if event is None:
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- there is no decision waiting about {canonical_id!r}. "
            "Nothing was changed. This command is only for a capability that was switched "
            "off because an approval was withdrawn or went out of date, and is waiting on "
            "your answer.")

    descriptor_entries = _read_json_list(
        root / DESCRIPTOR_SET_REL,
        f"the list of capabilities ({DESCRIPTOR_SET_REL})")
    aliases = build_capability_index(str(root)).resolve(
        canonical_id, "module_stem").aliases
    descriptor_entry = next(
        (e for e in descriptor_entries
         if isinstance(e, dict) and e.get("id") in aliases), None)

    descriptor_phase = (descriptor_entry or {}).get(PHASE_ID_KEY)
    if not isinstance(descriptor_phase, str):
        descriptor_phase = None
    reduced = reduce_acceptance_log(
        str(root / ACCEPTANCE_LOG_REL), aliases, descriptor_phase)
    causal_record = reduced.record if isinstance(reduced.record, dict) else {}

    return {
        "schema": SNAPSHOT_SCHEMA,
        "capability_id": canonical_id,
        "retrial_event": event,
        "descriptor": {
            field: _field_snapshot(descriptor_entry, field)
            for field in SNAPSHOT_DESCRIPTOR_FIELDS
        },
        "capability_module_sha256": _capability_module_sha256(root, canonical_id),
        "acceptance": {
            "status": reduced.status,
            "phase_id": causal_record.get("phase_id"),
            "implementation_hash": causal_record.get("implementation_hash"),
        },
    }


def snapshot_digest(snapshot: Dict[str, Any]) -> str:
    """sha256 over the snapshot's canonical JSON. Deterministic across processes: sorted keys,
    no insignificant whitespace, ``ensure_ascii=False`` so the bytes hashed are the bytes
    meant."""
    return hashlib.sha256(_canonical_json(snapshot).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# The records, and the join that decides whether one still binds
# ---------------------------------------------------------------------------

def _read_decision_records(project_root: str) -> List[Dict[str, Any]]:
    records = _read_json_list(
        Path(project_root) / DECISIONS_REL,
        f"the record of switched-off decisions ({DECISIONS_REL})")
    return [r for r in records if isinstance(r, dict)]


def settled_capability_decisions(project_root: str) -> Dict[str, Dict[str, Any]]:
    """``capability_id -> record`` for every capability whose waiting decision has been
    terminally settled AND whose record still binds.

    Binding is a join on the RE-TRIAL EVENT, in one direction only: the entry that is on the
    queue right now must be the event the record was taken against. A record for an event that
    is no longer queued does not bind, so a fresh revocation puts the decision back in front of
    the operator with nothing to expire and nothing to poll.

    Deliberately NOT re-checked against the capability's code. The capability stays disabled
    whatever the code does, so there is nothing a code change could make unsafe here; making
    the record void on a code change would only mean re-asking the operator a question whose
    answer cannot have changed.

    Raises ``CapabilityKeepDisabledError`` on an existing-but-unreadable queue or store: an
    unreadable store must never read as "decided", which would present consent that is not
    there."""
    settled: Dict[str, Dict[str, Any]] = {}
    for record in _read_decision_records(project_root):
        capability_id = record.get("capability_id")
        recorded_event = record.get("retrial_event")
        if not (isinstance(capability_id, str) and capability_id):
            continue
        if not isinstance(recorded_event, dict):
            continue
        current = retrial_event_of(retrial_entry_for(project_root, capability_id))
        if current is not None and current == recorded_event:
            settled[capability_id] = record
    return settled


#: The decision states in which offering "leave this capability switched off" is APPROPRIATE.
#:
#: POSITIVE, and the standing rule is why: a denylist of states that suppress the offer would
#: make every state invented later eligible by default, which is the fail-open direction at a
#: surface that records an operator's consent.
#:
#: What is NOT here, and why each one is excluded rather than merely absent:
#:   * an unresolved conflict -- the offer would settle one direction without resolving the
#:     conflict the operator was actually asked to settle, and the conflict would vanish
#:     without them settling it.
#:   * a state that cannot be established -- recording a decision against a state nobody can
#:     read is how a second binding record gets created. Fail-closed.
#:
#: What IS here and might look surprising: a decision that STOPPED BINDING -- the operator
#: genuinely owes a decision again there, so hiding the offer would hide work rather than prevent
#: a conflict. Verified reachable through the reader on a real path, not assumed.
#:
#: AND A STANDING RE-APPROVAL REQUEST, added 2026-12-30 by the maintainer's decision. It was
#: excluded because taking the offer leaves two opposed records binding at once, which had no way
#: out. It has one now, so excluding it only meant that asking for a capability back removed the
#: operator's ability to change their mind. Taking the offer still produces a CONFLICT the operator
#: confirms; it is never ordered for them.
#:
#: ★ AND ONE MEMBER IS STRUCTURALLY UNREACHABLE THROUGH THE READER THIS FILTER CALLS, WHICH IS
#: RECORDED RATHER THAN LEFT TO LOOK LIKE COVERAGE. ``not_established`` cannot be returned by
#: ``decision_for``: when the log is absent that reader falls through to the read-only legacy
#: projection, and the projection always answers with a real decision state, so the log-absent
#: case is always overridden. Measured by enumerating what the reader actually returns on the
#: real paths -- ``none`` and ``unreadable`` -- not by reading the branch.
#:
#: It is KEPT anyway, deliberately, and the reason is not symmetry. This set is also correct for
#: a caller holding a view from the log reducer alone, where that state IS produced; and if the
#: reader ever stops projecting, omitting it here would suppress the offer on EVERY project that
#: has no log -- which is every installed one -- i.e. the check-that-bricks-everything shape,
#: arriving silently. A test pins the unreachability so that a change to the reader surfaces as
#: a failure rather than as a quietly re-activated branch.
OFFER_ELIGIBLE_DECISION_STATES = frozenset()  # populated below, after the reader's names exist


def filter_offers_against_standing_decisions(project_root: str,
                                             offers: Dict[str, Dict[str, Any]]
                                             ) -> Dict[str, Dict[str, Any]]:
    """Drop the offers that a standing opposite decision makes inappropriate.

    APPLIED AT THE PRODUCER, NOT AT A CALL SITE, and that is the load-bearing choice. The offer
    carries the paste-ready command, so every consumer of it must receive the same filtered set;
    filtering at one consumer leaves the next one free to re-open the gap, which is exactly the
    shape that let two surfaces disagree in the first place.

    It reads the ONE decision reader. It does not re-derive a direction, because two
    implementations of one authorization decision is the shape this package keeps finding at the
    bottom of its defects.
    """
    from external_write import operator_decision_log as _odl

    kept: Dict[str, Dict[str, Any]] = {}
    for capability_id, offer in offers.items():
        view = _odl.decision_for(project_root, capability_id)
        if view.status in OFFER_ELIGIBLE_DECISION_STATES:
            kept[capability_id] = offer
    return kept


def pending_capability_decisions(project_root: str) -> Dict[str, Dict[str, Any]]:
    """``capability_id -> offer`` for every capability with an OPEN, UNSETTLED re-trial entry
    -- the decisions the operator still owes.

    Each offer carries the entry, the authorization snapshot, the ``decision_ref`` (the
    snapshot's digest -- the compare-and-swap token the command must be given) and the exact,
    paste-ready command that records the decision. One render, so no surface has to compose an
    instruction of its own.

    Enumerated from the QUEUE, never from the capability list: an entry is what is actually
    holding a decision open."""
    root = Path(project_root).resolve()
    # Read for its REFUSAL: an unreadable store must raise here rather than let the filter below
    # quietly drop the offer. Which settled decisions suppress an offer is the filter's question.
    settled_capability_decisions(str(root))
    offers: Dict[str, Dict[str, Any]] = {}
    for entry in _read_json_list(root / MIGRATION_QUEUE_REL,
                                 "the list of things queued for repair "
                                 f"({MIGRATION_QUEUE_REL})"):
        if not isinstance(entry, dict):
            continue
        mechanism_id = entry.get("mechanism_id")
        if not (isinstance(mechanism_id, str) and mechanism_id):
            continue
        if not is_retrial_family_entry(entry, mechanism_id):
            continue
        if mechanism_id in offers:
            continue
        try:
            snapshot = authorization_snapshot(str(root), mechanism_id)
        except CapabilityKeepDisabledError:
            # A queued capability this project can no longer resolve to a module on disk.
            # It is reported by every other health signal already; inventing an offer whose
            # command could not run would be naming a repair that cannot be performed.
            continue
        decision_ref = snapshot_digest(snapshot)
        offers[mechanism_id] = {
            "capability_id": mechanism_id,
            "entry": entry,
            "authorization_snapshot": snapshot,
            "decision_ref": decision_ref,
            "command": keep_disabled_command(mechanism_id, decision_ref=decision_ref),
        }
    return filter_offers_against_standing_decisions(str(root), offers)


# ---------------------------------------------------------------------------
# The one renderer of the invocation
# ---------------------------------------------------------------------------

def keep_disabled_command(capability_id: str, *, decision_ref: str,
                          operator_confirmation: Optional[str] = None) -> str:
    """The exact, paste-ready command that records this decision.

    Rendered in ONE place so every surface that has to name it names the same one. A SINGLE
    PHYSICAL LINE, every interpolated value ``shlex.quote``'d -- a command that wraps is a
    paste hazard this package has already paid for once.

    ``operator_confirmation`` is optional on purpose. A surface rendering this as guidance does
    not yet know what the operator will say and must not invent it: a machine that filled in an
    operator's consent would be forging it. Omitted, it renders as
    ``CONFIRMATION_PLACEHOLDER``, which is visibly a blank to fill in and is refused by the
    command itself if pasted unchanged.

    Fail-closed on a confirmation that spans lines: ``shlex.quote`` escapes shell
    metacharacters but does NOT strip an embedded newline, so interpolating one would emit a
    "single line" command that is not one."""
    confirmation = (CONFIRMATION_PLACEHOLDER if operator_confirmation is None
                    else operator_confirmation)
    if "\n" in confirmation or "\r" in confirmation:
        raise ValueError(
            "refusing to build a keep-disabled command: the confirmation text contains a line "
            "break, and quoting does not strip one -- the rendered command would not be a "
            "single physical line. Use a single-line confirmation.")
    parts = ["python3", KEEP_DISABLED_ENTRYPOINT_REL,
             FLAG_CAPABILITY, capability_id,
             FLAG_DECISION_REF, decision_ref,
             FLAG_CONFIRMATION, confirmation]
    return " ".join(shlex.quote(part) for part in parts)


# ---------------------------------------------------------------------------
# The decision itself
# ---------------------------------------------------------------------------

def _validate_confirmation(operator_confirmation: Optional[str]) -> None:
    """Refuse anything that is not a usable single-line statement in the operator's own words.

    Checked BEFORE anything is read about the capability, so what the operator sees on a bad
    confirmation does not depend on the state of their project. Nothing in this package
    synthesizes this value, and a value a machine invented would record a decision nobody
    made -- the same class as a machine-written acceptance."""
    if not (isinstance(operator_confirmation, str) and operator_confirmation.strip()):
        raise CapabilityKeepDisabledError(
            "nothing was recorded -- deciding to leave a capability switched off needs your "
            "own words, and none were given. Nothing was changed.")
    if "\n" in operator_confirmation or "\r" in operator_confirmation:
        raise CapabilityKeepDisabledError(
            "nothing was recorded -- what you said arrived split across lines, so it may be "
            "incomplete. Nothing was changed; please send it as a single line.")
    if operator_confirmation.strip() == CONFIRMATION_PLACEHOLDER:
        raise CapabilityKeepDisabledError(
            f"nothing was recorded -- the {FLAG_CONFIRMATION} is still the blank the command "
            f"was printed with ({CONFIRMATION_PLACEHOLDER}). Replace it with your own words "
            "-- what goes on record has to be what you said, not what was printed for you to "
            "fill in -- then run it again. Nothing was changed.")


def keep_capability_disabled(project_root: str, capability_id: str, *,
                             decision_ref: Optional[str],
                             operator_confirmation: Optional[str]) -> Dict[str, Any]:
    """Record the operator's terminal decision that ``capability_id`` STAYS SWITCHED OFF, and
    settle the re-trial entry that was waiting on it.

    WHAT IT WRITES: one record, in one file, under ``security/``. Nothing else on disk moves.
    The queue entry stays exactly where it is (see this module's docstring for why removing it
    would be an unpause path), the pause marker stays exactly where it is, and the descriptor's
    ``accepted`` flag is not read, written or reasoned about here.

    WHAT IT REFUSES, and each is a refusal rather than a no-op because each one means the
    record would not be the operator's decision about the thing they were shown:
      * no operator words, words spanning lines, or the printed placeholder;
      * no ``decision_ref``;
      * a ``decision_ref`` that does not match the picture as it is NOW -- something moved
        between the operator reading the offer and running the command;
      * no waiting decision for this capability, including a contract-class repair entry,
        which is a build-time fact and not the operator's to settle here;
      * a capability name that resolves to nothing on disk;
      * a queue or store that exists and cannot be read.
    A refusal writes NOTHING.

    Idempotent per capability: deciding again replaces that capability's prior record rather
    than accumulating duplicates, so the store holds the decision that is in force.

    CEILING (disclosed): build-time + operator-as-approver. This records a decision; it makes
    nothing safe and switches nothing on.
    """
    _validate_confirmation(operator_confirmation)
    if not (isinstance(decision_ref, str) and decision_ref.strip()):
        raise CapabilityKeepDisabledError(
            "nothing was recorded -- this command needs the reference that was printed with "
            "it, so that what goes on record is a decision about the situation you were "
            "shown. Nothing was changed. Run "
            f"{_health_command()} and use the command exactly as it prints it.")

    root = Path(project_root).resolve()
    canonical_id = _resolve_canonical_id(str(root), capability_id)
    snapshot = authorization_snapshot(str(root), canonical_id)
    current_ref = snapshot_digest(snapshot)
    if current_ref != decision_ref.strip():
        raise CapabilityKeepDisabledError(
            "nothing was recorded -- something about this capability has changed since that "
            "command was printed for you, so recording your answer now would put it on file "
            "against a different situation than the one you were shown. Nothing was changed. "
            f"Run {_health_command()} to see where it stands now, and use the command it "
            "prints.")

    record = {
        "schema": DECISION_SCHEMA,
        "decision_id": new_decision_id("okd"),
        "capability_id": canonical_id,
        "retrial_event": snapshot["retrial_event"],
        "authorization_snapshot": snapshot,
        "authorization_snapshot_sha256": current_ref,
        "operator_confirmation": operator_confirmation,
        "decided_at": _now_iso_z(),
    }
    kept = [r for r in _read_decision_records(str(root))
            if r.get("capability_id") != canonical_id]
    kept.append(record)
    _atomic_write(root / DECISIONS_REL,
                  json.dumps(kept, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return record


def _health_command() -> str:
    """The session-start health invocation, imported from the manifest rather than typed --
    function-scope so this module's import graph stays free of a second package import at
    module scope for one string."""
    from external_write.command_manifest import HEALTH_OVERALL_COMMAND
    return HEALTH_OVERALL_COMMAND


# ---------------------------------------------------------------------------
# CLI -- the operator-invocable terminal decision.
#
# Never prints a traceback (a non-technical operator reads this output) and never
# claims the capability is now safe or now on: what it records is a decision to
# leave it off.
#
# Run from the project root, like every other operator-facing command this package
# ships. There is deliberately no --project-root flag: a path flag is one more thing
# a non-technical operator could get wrong on the one command whose whole purpose is
# recording what they decided.
# ---------------------------------------------------------------------------

def effect_of_recording(project_root: str, capability_id: str, *,
                        keep_disabled: bool) -> Optional[str]:
    """What to print when the answer just recorded is not confirmed to be the one that stands.

    An earlier OPPOSITE answer may still be on file, and then this one settled NOTHING; saying
    "This is settled" there is how a real operator came to believe a retirement had taken. Shared
    by both recording commands, so the two cannot disagree about when to say so.
    """
    from external_write import operator_decision_log as _odl
    return _odl.effect_of_recording_text(
        project_root, capability_id,
        _odl.DECISION_KEEP_DISABLED if keep_disabled else _odl.DECISION_REAPPROVAL_REQUESTED)


def new_decision_id(prefix: str) -> str:
    """One per answer given. The time is second-resolution and the words can repeat, so without
    this a second identical answer had the first one's digest -- and a settlement of the first
    went on covering it."""
    return f"{prefix}-{_now_iso_z()}-{os.urandom(6).hex()}"


def parse_keep_disabled_args(argv: Any):
    """Strict, fail-closed parse of this command's argv.

    Returns ``(options, None)`` for a recognized shape, or ``(None, message)`` for ANY other
    input. DENY BY DEFAULT: there is no branch that ignores an argument it does not recognize
    and proceeds anyway. This package has already shipped that defect once -- an unrecognized
    probe flag was silently dropped and the wrapper ran the live job regardless -- and what
    this command writes is a record of an operator's consent."""
    args = list(argv or ())
    options: Dict[str, Optional[str]] = {
        FLAG_CAPABILITY: None, FLAG_DECISION_REF: None, FLAG_CONFIRMATION: None}
    index = 0
    while index < len(args):
        flag = args[index]
        if flag not in options:
            return None, f"unrecognized argument {flag!r}.\n\n{USAGE}"
        if index + 1 >= len(args):
            return None, f"{flag} needs a value.\n\n{USAGE}"
        options[flag] = args[index + 1]
        index += 2
    for required in (FLAG_CAPABILITY, FLAG_DECISION_REF, FLAG_CONFIRMATION):
        if not (options[required] or "").strip():
            return None, f"missing required {required}.\n\n{USAGE}"
    if (options[FLAG_CONFIRMATION] or "").strip() == CONFIRMATION_PLACEHOLDER:
        return None, (
            f"the {FLAG_CONFIRMATION} is still the blank the command was printed with "
            f"({CONFIRMATION_PLACEHOLDER}). Replace it with your own words -- what goes on "
            "record has to be what you said, not what was printed for you to fill in -- then "
            "run it again. If you are not sure what to put there, ask your assistant to show "
            f"you the command with your own wording already in it.\n\n{USAGE}")
    return options, None


if __name__ == "__main__":  # pragma: no cover
    import sys as _sys

    _options, _error = parse_keep_disabled_args(_sys.argv[1:])
    if _error is not None:
        print(_error, file=_sys.stderr)
        _sys.exit(EXIT_BAD_ARGS)

    try:
        _record = keep_capability_disabled(
            ".", _options[FLAG_CAPABILITY],
            decision_ref=_options[FLAG_DECISION_REF],
            operator_confirmation=_options[FLAG_CONFIRMATION])
    except CapabilityKeepDisabledError as _exc:
        print(str(_exc), file=_sys.stderr)
        _sys.exit(EXIT_REFUSED)

    _open = effect_of_recording(".", _record["capability_id"], keep_disabled=True)
    if _open:
        print(f"RECORDED, BUT NOT SETTLED YET. Nothing was switched on.\n\n{_open}")
        _sys.exit(EXIT_RECORDED)

    print(f"RECORDED: {_record['capability_id']} stays switched off, because you said so. "
          "This is settled -- nothing is waiting on you for it any more. It is still listed "
          "as switched off, and it does not run. Nothing was switched on.")
    _sys.exit(EXIT_RECORDED)


def _populate_offer_eligible_states() -> None:
    """Bind the eligible set to the reader's OWN state names rather than to string literals.

    A re-spelled state name is a second copy of a classification decision, and it fails silently
    -- a typo simply never matches, so the offer is suppressed everywhere or nowhere with nothing
    to show why. Deferred to a call rather than done at module scope because the reader imports
    this module, so a module-scope import here would be a cycle.
    """
    global OFFER_ELIGIBLE_DECISION_STATES
    from external_write import operator_decision_log as _odl
    OFFER_ELIGIBLE_DECISION_STATES = frozenset({
        _odl.DECISION_NONE,
        _odl.DECISION_NOT_ESTABLISHED,
        _odl.DECISION_REDECISION_REQUIRED,
        _odl.DECISION_REAPPROVAL_REQUESTED,
    })


_populate_offer_eligible_states()
