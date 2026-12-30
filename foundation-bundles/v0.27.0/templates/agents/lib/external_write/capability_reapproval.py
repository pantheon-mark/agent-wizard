"""The operator's explicit request to BEGIN EARNING a capability's approval back.

What this is
------------
A capability whose approval was withdrawn or went stale sits behind a CONSENT-class hold: a
re-trial entry on the pending-migration queue, a pause marker denying every write path for its
operation kinds, and ``accepted: false`` on its descriptor. There were two ways out of that
state and only one of them existed. The operator could decide it stays off forever
(``capability_keep_disabled``), or the operator could decide to earn it back -- and nothing
recorded the second decision, so the marker stood and the supervised trial that re-approval
requires was itself refused by that marker.

This module records the second decision. It is the REQUEST half of a split that two
independent reviewers arrived at separately: the hold classifier establishes only that an
operator is ENTITLED to ask, never that they HAVE asked. Reading entitlement as a request
would let a machine remove a deny control on its own inference, which is the forged-consent
class this package has a hard invariant against.

What it does NOT do, and none of this is a limitation to be lifted by adding a flag
-------------------------------------------------------------------------------------
* **It does not switch anything on.** ``accepted`` is never read, written, or reasoned about
  here. Ordinary live writes stay refused exactly as before.
* **It does not clear a pause marker.** It writes ONE record and returns. A marker is cleared
  later and elsewhere, by reconciliation, as a PROJECTION of this record plus the enforced
  policy posture. That ordering is deliberate and it is the crash-safety argument: a failure
  at any point leaves either no record (marker retained) or a record with the marker not yet
  cleared (marker retained). **Every interleaving is over-blocked. None under-blocks.**
* **It does not settle the queue entry.** The entry stays open until acceptance, which is what
  keeps every other health signal honest about there being work outstanding.
* **It grants no authority by itself.** What a recorded request permits is that reconciliation
  may stop re-asserting the pause -- and only where the enforced policy positively proves that
  ordinary live execution still requires an accepted descriptor for every operation kind the
  pause covers. Where that proof does not hold, the marker stays regardless of this record.

What binds the request, and why it is STRICTER than the keep-disabled sibling
------------------------------------------------------------------------------
``capability_keep_disabled`` binds its decision to the re-trial EVENT alone and says why in
its own docstring: the capability stays disabled whatever the code does, so no code change can
make that decision unsafe.

**That reasoning inverts here and the asymmetry is the point.** A request to begin re-approval
moves a capability TOWARD being on, so a change to the code, the descriptor, or the acceptance
record after the operator decided is exactly what could make it unsafe. So a request binds to
the FULL authorization snapshot digest -- which pins the security-relevant descriptor fields,
the capability module's bytes, the acceptance-log reduction AND the re-trial event. If any of
them moves, the record stops binding and reconciliation re-asserts the pause on its next pass.

Keep-disabled may ignore the code because it is a decision to stay OFF. This may not, because
it is a decision to move toward on.

Ceiling (disclosed)
-------------------
Build-time + operator-as-approver. NEVER a runtime sandbox and never OS-level. This records a
decision and withholds nothing at runtime.
"""

from pathlib import Path
from typing import Any, Dict, Optional
import json
import shlex

# sys.path bootstrap (mirrors ``capability_keep_disabled.py`` / ``writer_acknowledgement.py``):
# make the package parent importable when this file is run as a direct script from the project
# root, which is exactly how the operator invokes it. Without this the entrypoint imports
# cleanly under the test suite and fails for the operator, because running the file directly
# puts THIS directory on ``sys.path`` rather than its parent.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write import capability_keep_disabled as _keep_disabled  # noqa: E402

__all__ = [
    "CapabilityReapprovalError",
    "FLAG_CAPABILITY",
    "FLAG_CONFIRMATION",
    "FLAG_DECISION_REF",
    "REAPPROVAL_COMMAND_NAME",
    "REAPPROVAL_ENTRYPOINT_REL",
    "REQUESTS_REL",
    "REQUEST_SCHEMA",
    "USAGE",
    "begin_reapproval",
    "parse_reapproval_args",
    "reapproval_command",
    "reapproval_requests",
]

#: The project-relative path of THIS file in an emitted operator project. Spelled once,
#: here, because several surfaces render a command that points at it.
REAPPROVAL_ENTRYPOINT_REL = "agents/lib/external_write/capability_reapproval.py"
#: The name this command is enrolled under in ``command_manifest``.
REAPPROVAL_COMMAND_NAME = "begin-capability-reapproval"

#: The audited store of re-approval requests. A SEPARATE file from the keep-disabled store,
#: deliberately: folding both decision kinds into one file would force
#: ``settled_capability_decisions`` -- which has seven cited consumers -- to learn a second
#: record type. Adding a file nothing else reads is the narrower blast radius.
REQUESTS_REL = "security/capability_reapproval_requests.json"
REQUEST_SCHEMA = "capability-reapproval-request-v1"

FLAG_CAPABILITY = _keep_disabled.FLAG_CAPABILITY
FLAG_DECISION_REF = _keep_disabled.FLAG_DECISION_REF
FLAG_CONFIRMATION = _keep_disabled.FLAG_CONFIRMATION

#: Imported, never re-spelled: the rendered command quotes every interpolated value, and the
#: blank an operator must replace has to be the SAME blank on both commands or one of them
#: teaches a habit the other refuses.
CONFIRMATION_PLACEHOLDER = _keep_disabled.CONFIRMATION_PLACEHOLDER

EXIT_RECORDED = 0
EXIT_REFUSED = 1
EXIT_BAD_ARGS = 2

USAGE = (
    f"Usage: python3 {REAPPROVAL_ENTRYPOINT_REL} "
    f"{FLAG_CAPABILITY} <the capability's name> "
    f"{FLAG_DECISION_REF} <the reference printed with this command> "
    f"{FLAG_CONFIRMATION} <your own words, on one line>\n"
    "Records that you want to START EARNING BACK approval for ONE switched-off capability.\n"
    "It does NOT switch it on and it does not make anything safe, and on its own it does "
    "NOT start anything: it records your answer so it is on file.\n"
    "The capability stays switched off and paused, and ordinary live changes stay refused. "
    "The supervised test run that earning approval back needs is NOT available yet -- when "
    "it is, your recorded answer is what it reads.\n"
    "Run it from your project's top folder, and use the command exactly as it was printed "
    "for you -- if the situation has changed since then it will say so and print a new one.\n"
    f"Exit codes: {EXIT_RECORDED} = recorded; "
    f"{EXIT_REFUSED} = not recorded (it says why); "
    f"{EXIT_BAD_ARGS} = the command was not understood."
)


class CapabilityReapprovalError(Exception):
    """A refusal to record a re-approval request. Always carries a plain-language,
    operator-facing reason -- never a raw traceback."""


def _validate_confirmation(operator_confirmation: Optional[str]) -> None:
    """Refuse anything that is not a usable single-line statement in the operator's own words.

    THE RULE IS THE SIBLING'S AND THE WORDS ARE NOT, and that split is deliberate. The three
    conditions are identical to ``capability_keep_disabled._validate_confirmation`` and a test
    pins that the two agree on every input; the operator-facing sentences differ because that
    module's say the operator is deciding to leave a capability switched off, which is the
    OPPOSITE of what is being decided here. Telling an operator they are switching something
    off while they ask to switch it back on is exactly the class of operator-facing falsity
    this cut exists to remove, so the message is not shared even though the predicate is.
    """
    if not (isinstance(operator_confirmation, str) and operator_confirmation.strip()):
        raise CapabilityReapprovalError(
            "nothing was recorded -- asking to start earning this capability's approval back "
            "needs your own words, and none were given. Nothing was changed.")
    if "\n" in operator_confirmation or "\r" in operator_confirmation:
        raise CapabilityReapprovalError(
            "nothing was recorded -- what you said arrived split across lines, so it may be "
            "incomplete. Nothing was changed; please send it as a single line.")
    if operator_confirmation.strip() == CONFIRMATION_PLACEHOLDER:
        raise CapabilityReapprovalError(
            f"nothing was recorded -- the {FLAG_CONFIRMATION} is still the blank the command "
            f"was printed with ({CONFIRMATION_PLACEHOLDER}). Replace it with your own words "
            "-- what goes on record has to be what you said, not what was printed for you to "
            "fill in -- then run it again. Nothing was changed.")


def _read_request_records(project_root: str):
    """Every record in the store, fail-CLOSED. Reuses the sibling's reader rather than
    re-spelling its semantics: an existing-but-unreadable store must RAISE, never present as
    "no request on file", which would silently re-assert a pause the operator had lifted."""
    records = _keep_disabled._read_json_list(
        Path(project_root) / REQUESTS_REL,
        f"the record of re-approval requests ({REQUESTS_REL})")
    return [r for r in records if isinstance(r, dict)]


def reapproval_requests(project_root: str) -> Dict[str, Dict[str, Any]]:
    """``capability_id -> record`` for every capability whose re-approval request STILL BINDS.

    Binding is a compare-and-swap against the authorization snapshot as it is NOW: a record
    binds only when ``authorization_snapshot_sha256`` still equals the digest of a freshly
    computed snapshot. That pins the descriptor's security-relevant fields, the capability
    module's bytes, the acceptance-log reduction and the re-trial event all at once, so any of
    them moving voids the request -- see the module docstring for why this is stricter than
    the keep-disabled sibling's event-only binding.

    A capability with no re-trial entry has nothing to re-approve, and ``authorization_snapshot``
    refuses to build a picture it cannot see; that refusal is caught here and read as "does not
    bind", which is the fail-closed direction.

    Raises ``CapabilityReapprovalError`` when the store exists and cannot be read.
    """
    root = Path(project_root).resolve()
    try:
        records = _read_request_records(str(root))
    except _keep_disabled.CapabilityKeepDisabledError as exc:
        raise CapabilityReapprovalError(str(exc)) from None

    binding: Dict[str, Dict[str, Any]] = {}
    for record in records:
        capability_id = record.get("capability_id")
        recorded_digest = record.get("authorization_snapshot_sha256")
        if not (isinstance(capability_id, str) and capability_id):
            continue
        if not (isinstance(recorded_digest, str) and recorded_digest):
            continue
        try:
            current = _keep_disabled.snapshot_digest(
                _keep_disabled.authorization_snapshot(str(root), capability_id))
        except Exception:
            # No re-trial entry, an unresolvable capability, or a picture that could not be
            # built. In every one of those the request does not bind, which retains the pause.
            continue
        if current == recorded_digest:
            binding[capability_id] = record
    return binding


def begin_reapproval(project_root: str, capability_id: str, *,
                     decision_ref: Optional[str],
                     operator_confirmation: Optional[str]) -> Dict[str, Any]:
    """Record the operator's explicit request to begin earning ``capability_id``'s approval back.

    WHAT IT WRITES: one record, in one file, under ``security/``. **Nothing else on disk
    moves.** The queue entry stays where it is, the pause marker stays where it is, and the
    descriptor's ``accepted`` flag is not read, written or reasoned about here.

    WHAT IT REFUSES, each because the record would otherwise not be the operator's decision
    about the thing they were shown:
      * no operator words, words spanning lines, or the printed placeholder;
      * no ``decision_ref``;
      * a ``decision_ref`` that does not match the picture as it is NOW;
      * no waiting decision for this capability;
      * a capability name that resolves to nothing on disk;
      * a queue or store that exists and cannot be read.
    A refusal writes NOTHING.

    Idempotent per capability: asking again replaces that capability's prior request rather
    than accumulating duplicates, so the store holds the request that is in force.

    CEILING (disclosed): build-time + operator-as-approver. This records a decision; it
    switches nothing on and makes nothing safe.
    """
    _validate_confirmation(operator_confirmation)
    if not (isinstance(decision_ref, str) and decision_ref.strip()):
        raise CapabilityReapprovalError(
            "nothing was recorded -- this command needs the reference that was printed with "
            "it, so that what goes on record is a decision about the situation you were "
            "shown. Nothing was changed.")

    root = Path(project_root).resolve()
    try:
        canonical_id = _keep_disabled._resolve_canonical_id(str(root), capability_id)
        snapshot = _keep_disabled.authorization_snapshot(str(root), canonical_id)
    except _keep_disabled.CapabilityKeepDisabledError as exc:
        raise CapabilityReapprovalError(str(exc)) from None
    current_ref = _keep_disabled.snapshot_digest(snapshot)
    if current_ref != decision_ref.strip():
        raise CapabilityReapprovalError(
            "nothing was recorded -- something about this capability has changed since that "
            "command was printed for you, so recording your answer now would put it on file "
            "against a different situation than the one you were shown. Nothing was changed. "
            "Ask your assistant to show you where it stands now, and use the command it "
            "prints.")

    record = {
        "schema": REQUEST_SCHEMA,
        "decision_id": _keep_disabled.new_decision_id("orq"),
        "capability_id": canonical_id,
        "retrial_event": snapshot["retrial_event"],
        "authorization_snapshot": snapshot,
        "authorization_snapshot_sha256": current_ref,
        "operator_confirmation": operator_confirmation,
        "requested_at": _keep_disabled._now_iso_z(),
    }
    kept = [r for r in _read_request_records(str(root))
            if r.get("capability_id") != canonical_id]
    kept.append(record)
    _keep_disabled._atomic_write(
        root / REQUESTS_REL,
        json.dumps(kept, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return record


def reapproval_command(capability_id: str, *, decision_ref: str,
                       operator_confirmation: Optional[str] = None) -> str:
    """The exact, paste-ready command that records this request.

    Rendered in ONE place so every surface that names it names the same one. A SINGLE PHYSICAL
    LINE, every interpolated value ``shlex.quote``'d -- a command that wraps is a paste hazard
    this package has already paid for once.

    ``operator_confirmation`` is optional on purpose: a surface rendering this as guidance does
    not yet know what the operator will say and must not invent it. Omitted, it renders as
    ``CONFIRMATION_PLACEHOLDER``, which is visibly a blank and is refused if pasted unchanged.
    """
    confirmation = (CONFIRMATION_PLACEHOLDER if operator_confirmation is None
                    else operator_confirmation)
    if "\n" in confirmation or "\r" in confirmation:
        raise CapabilityReapprovalError(
            "that wording arrived split across lines, so a single-line command cannot be "
            "rendered for it. Nothing was changed; please send it as one line.")
    return (f"python3 {REAPPROVAL_ENTRYPOINT_REL} "
            f"{FLAG_CAPABILITY} {shlex.quote(capability_id)} "
            f"{FLAG_DECISION_REF} {shlex.quote(decision_ref)} "
            f"{FLAG_CONFIRMATION} {shlex.quote(confirmation)}")


def parse_reapproval_args(argv: Any):
    """Strict, fail-closed parse of this command's argv.

    Returns ``(options, None)`` for a recognized shape, or ``(None, message)`` for ANY other
    input. DENY BY DEFAULT: there is no branch that ignores an argument it does not recognize
    and proceeds anyway."""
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
            f"run it again.\n\n{USAGE}")
    return options, None


if __name__ == "__main__":  # pragma: no cover
    import sys as _sys

    _options, _error = parse_reapproval_args(_sys.argv[1:])
    if _error is not None:
        print(_error, file=_sys.stderr)
        _sys.exit(EXIT_BAD_ARGS)

    try:
        _record = begin_reapproval(
            ".", _options[FLAG_CAPABILITY],
            decision_ref=_options[FLAG_DECISION_REF],
            operator_confirmation=_options[FLAG_CONFIRMATION])
    except CapabilityReapprovalError as _exc:
        print(str(_exc), file=_sys.stderr)
        _sys.exit(EXIT_REFUSED)

    # An earlier keep-it-off answer can still be on file, and then this request is one half of a
    # conflict rather than an answer with "nothing further for you to do about it".
    _open = _keep_disabled.effect_of_recording(
        ".", _record["capability_id"], keep_disabled=False)
    if _open:
        print(f"RECORDED, BUT NOT SETTLED YET. Nothing was switched on.\n\n{_open}")
        _sys.exit(EXIT_RECORDED)

    # ★ THIS SENTENCE WAS CORRECTED 2026-08-21 and the reason belongs with it. It used to end
    # "What this allows is a supervised test run; after that succeeds you decide whether to
    # approve it." The mechanism that would have allowed the test run -- clearing the pause
    # marker on the strength of this request -- is REFUTED and removed, so that clause promised
    # an operator an action the system will refuse. A claim made to an operator has to be true
    # when it is written, and telling someone a repair is available when it is not is the exact
    # failure this whole mechanism family exists to end.
    print(f"RECORDED: you have asked to start earning {_record['capability_id']}'s approval "
          "back, and that is on file. Nothing was switched on. It is still switched off and "
          "it still cannot make ordinary changes to your real records -- and the supervised "
          "test run it needs cannot be started yet. Your answer is recorded and is what that "
          "step will read when it exists. There is nothing further for you to do about it "
          "now.")
    _sys.exit(EXIT_RECORDED)
