"""Write down what the ONE classifier decided, bound to the exact bytes it
decided about, where the operator's own project can read it later.

WHY THE VERDICT IS WRITTEN DOWN AT ALL
--------------------------------------
The classifier runs in the wizard, on the build side. The check that has to act
on its answer -- the deterministic battery inside the operator's own project,
which runs before a capability is trialled -- runs in the operator's project,
under the operator's own interpreter, at a completely different time. Those two
never share a process. So the answer travels the only way it can: written to
disk by the side that worked it out, and read by the side that needs it.

That leaves exactly one hazard worth designing against, and it is the reason
this module exists rather than a bare `json.dumps` somewhere: an answer on disk
outlives the thing it was about. The capability gets edited -- which is the
normal case, because editing it is the whole point -- and a plain "yes" written
last week would still read as a yes.

WHAT A VERDICT IS BOUND TO, AND WHY EACH OF THE THREE
-----------------------------------------------------
Every entry carries three bindings, and the reader honours it only when all
three still hold:

  the capability's own IDENTITY      so an entry answers for the capability it
                                     names and for no other, however alike two
                                     capabilities' code happens to be;
  the DIGEST OF THAT CAPABILITY'S    so an edited capability is no longer
  SOURCE                             described by a verdict made before the
                                     edit, and the reader finds that out by
                                     comparing bytes rather than by forming a
                                     second opinion of its own;
  the DIGEST OF THE KERNEL MODULE    so a project that has moved to a different
  THAT DECLARES THE CONTRACT         version of the file that runs capabilities
                                     is not still answered by a verdict made
                                     against the old one.

The third is deliberately COARSER than "the contract changed": it is the whole
file's bytes, so an edit to that file which leaves the declaration untouched
also retires the verdicts. That is the direction that cannot be wrong -- it can
say "check again" when nothing that mattered moved, and it can never say "still
current" when the contract did. The alternative, fingerprinting the declaration
itself, needs a second reader of that declaration on the operator's side, and
the whole point of this design is that there is exactly one reader of it.

FULLY BOUND, OR NOT WRITTEN
---------------------------
No half-bound record is ever produced. If the file that declares the contract
cannot be read, nothing is written at all, because every entry would be bound to
a digest that does not exist. If one capability's source cannot be digested,
that entry is written as NOT compatible -- a yes that cannot be confirmed
current later is worse than no yes, and refusing is the direction this whole
mechanism fails in.

WHAT `structurally_compatible: true` IS, AND WHAT IT IS NOT
-----------------------------------------------------------
It is a measurement, re-derivable at any moment by anyone holding the same
bytes: this capability declares the step the project's own kernel says it calls,
and that step is not the placeholder the emitter writes. It is NOT an approval,
it authorises no write, and it says nothing about whether the step's logic is
right -- see the classifier's own field docstring for the full bound. Approving
a capability for live use stays where it was, with the operator.

THE ONE WINDOW THIS DOES NOT CLOSE, stated rather than left to be found: the
digest is taken from disk a moment after the classifier read the same file, so a
capability edited in between those two reads is recorded under the newer digest
while the verdict describes the older bytes. Closing it properly means the
classifier reporting the bytes it read, which is a change to the classifier and
not to this. The window is one build-time pass, and re-recording rebinds it.

Stdlib only -- no third-party dependencies.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from capability_code_scaffold import (
    DEFAULT_CAPABILITIES_REL, module_stem_from_canonical_id,
)
from capability_structural_compatibility import (
    CapabilityCompatibilityError, classify_declared_capabilities,
    kernel_runner_path,
)

#: Where the record lives inside the operator's project. Under `.wizard/`, with
#: this project's other machine-written state, because it is written by the
#: wizard's own pass and is not something an operator edits.
COMPATIBILITY_RECORD_REL = ".wizard/capability-compatibility.json"

#: What the file says it is. The reader refuses a record that does not say this,
#: rather than guessing at an unfamiliar shape.
RECORD_SCHEMA = "capability_structural_compatibility-v1"

SCHEMA_KEY = "schema"
VERDICTS_KEY = "verdicts"
CAPABILITY_ID_KEY = "capability_id"
CAPABILITY_SOURCE_DIGEST_KEY = "capability_source_sha256"
ABI_DIGEST_KEY = "abi_source_sha256"
COMPATIBLE_KEY = "structurally_compatible"
REASON_KEY = "reason"

#: Recorded in place of the classifier's own words when a verdict cannot be
#: bound to the code it is about. It states only what happened, and names the
#: repair for that -- it does not say anything about the step, which is the
#: classifier's to say and is exactly what could not be established here.
_UNBINDABLE_REASON = (
    "This capability's code could not be read when this check was recorded, so "
    "there is nothing to tie the check to and it cannot be relied on. Fix step: "
    "check that this capability's file, and the folder holding it, can be "
    "opened, then have this check recorded again.")


@dataclass(frozen=True)
class CompatibilityRecordOutcome:
    """What one recording pass did.

    recorded:          True only when the record on disk was replaced by this
                       pass. False means the pass wrote nothing -- and, when a
                       record was already there, that it was left exactly as it
                       was.
    record_path:       the file written, or None when nothing was written.
    verdicts_written:  how many verdicts the record now holds, counted over the
                       capabilities this project DECLARES -- not over the files
                       in its capabilities folder, and not over the capabilities
                       that passed. 0 when nothing was written.
    operator_message:  plain language, for someone who cannot read a traceback.
    """

    recorded: bool
    record_path: Optional[str]
    verdicts_written: int
    operator_message: str


def _sha256_of_file(path: Path) -> Optional[str]:
    """The SHA-256 of ``path``'s RAW BYTES, or None when it could not be read.

    Bytes, never text. Reading through a text API translates ``\\r\\n`` to
    ``\\n``, so a writer using text and a reader using bytes would compute two
    different digests for one file whose lines end the Windows way -- the
    verdict would then read stale forever, and nothing the operator did would
    clear it. The reader digests bytes for the same reason, and a test drives
    both sides against a capability written with CRLF endings."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def _capability_source_path(project_root: Path, capability_id: str) -> Path:
    """The file the emitter authored for this capability. Asked of the emitter's
    own naming function rather than rebuilt here, so this digests the file the
    classifier read rather than one it guessed at."""
    return (project_root / DEFAULT_CAPABILITIES_REL
            / f"{module_stem_from_canonical_id(capability_id)}.py")


def record_capability_compatibility(project_root: Any) -> CompatibilityRecordOutcome:
    """Classify every capability this project declares, and write the verdicts
    where the project itself can read them.

    Writes nothing else, and decides nothing itself: the verdicts come from the
    one classifier, and what this adds is the bindings that let a later reader
    tell whether they still apply.

    Never raises for anything about the project it is given -- an unreadable
    inventory, a missing kernel and an undigestable capability all come back as
    an outcome carrying a plain-language reason. (The classifier RAISES on an
    unreadable inventory rather than returning an empty verdict set; catching
    that is this function's obligation and it is met here.)

    ★★ WHOEVER WIRES THIS UP, READ THIS FIRST -- IT IS AN OBLIGATION, NOT A NOTE.

    THIS FUNCTION HAS TO SIT ON THE PROJECT-UPDATE PATH, and it is written here
    rather than anywhere else because this is the function that gets called and
    therefore the docstring that gets read.

    The reason is not tidiness. The emitted battery refuses a capability whose
    verdict is missing or no longer matches, and the sentence it puts in front of
    an operator names ONE repair: have this project updated with the wizard,
    which records this check. That sentence is TRUE ONLY WHILE THIS FUNCTION RUNS
    AS PART OF THAT UPDATE. Take it off that path -- or wire it somewhere the
    operator cannot reach -- and every one of those refusals names a repair that
    cannot clear it, which is a state the operator has no way out of and the
    exact defect this work exists to remove.

    IF IT EVER MUST MOVE, THERE ARE THREE SURFACES TO MOVE WITH IT, NOT ONE.
    Counted by reading them, because an enroller who fixes only the obvious one
    leaves the rest saying something that is no longer true:

      1. ``_COMPATIBILITY_REPAIR`` and ``_COMPATIBILITY_DECLARE_REPAIR`` in
         ``capability_invariants.py``. Both promise that updating the project
         records this check, so both are false the moment that stops happening.
         Each carries this same warning at its own definition.
      2. One further sentence inline in that module -- the branch for a kernel
         module it cannot digest -- which promises the update *installs that
         file*. That claim does not depend on where the recorder sits, and it
         is listed here so that whoever sweeps for the phrase knows to leave it
         alone rather than "fixing" a sentence that is not affected.
      3. The classifier's own sentences, which this record carries and the
         battery prints VERBATIM. Six of them name an update; five can reach an
         operator this way (the sixth, for a kernel that is missing entirely,
         cannot -- this function refuses to write any record in that state, so
         there is nothing to print). Those five stay literally true, because the
         update really does install the file they are about. What breaks is
         subtler and worse: each is the way out of a refusal that only lifts
         once a NEW verdict is recorded against the updated file, so with the
         recorder off the update pass they name a route that no longer reaches
         the exit. They are not built from either constant above, and a sweep
         for the constants will not find them.

    Three things follow for the wiring, and none is decided here:

      * ORDER. Verdicts are bound to the bytes of the module that declares what
        a capability must provide, so recording BEFORE an update replaces that
        module leaves every verdict stale the moment the update finishes. Record
        AFTER the library files are in place.
      * THE OPERATOR'S OWN RE-RUN. An operator who edits a capability -- the
        normal case -- invalidates its verdict immediately, and cannot wait for
        the next update to get it back. A re-run they can invoke themselves is
        what makes the refusal recoverable in the ordinary case.
      * ``recorded=False`` IS A FAILED PASS, NOT A QUIET SUCCESS. This returns
        ``recorded=False`` from three places -- no kernel to bind verdicts to,
        an inventory the classifier could not read, and a write that failed --
        and in every one of them it has written NOTHING and left any earlier
        record exactly as it was. To a caller that does not look at the return
        value that is indistinguishable from a successful pass: the update
        reports success, the record on disk is whatever it already was, and
        every capability edited since then stays refused with nobody told why.
        So a caller must branch on ``recorded`` and surface
        ``operator_message``, and must never report the step as having recorded
        anything on the strength of not having raised. Nothing here raises for
        any of these; that is deliberate, and it is exactly what makes ignoring
        the return value silent.

    WHERE IT IS CALLED FROM, so that the warning above can be checked rather
    than trusted: the upgrade engine's reconcile pass, unconditionally, after
    every pass that rewrites anything and after the library files are in place.
    That one site is reached by both routes the refusal's sentence can mean --
    an update that applies a new version, and the standalone reconcile command an
    operator runs themselves, which is what makes the ordinary case (they edited
    a capability, so its verdict no longer matches) recoverable without waiting
    for a new version. It was written before any of that existed and said so
    here; the sentence recording that state has been replaced by this one rather
    than left to read as though it were still true.
    """
    root = Path(project_root)

    kernel_path = kernel_runner_path(root)
    # os.stat, never an existence test: a file that is there and cannot be
    # opened must not be reported as one that is not there. Those are opposite
    # facts, and they send an operator to opposite repairs.
    try:
        os.stat(str(kernel_path))
        kernel_present = True
    except FileNotFoundError:
        kernel_present = False
    except OSError:
        kernel_present = True

    abi_digest = _sha256_of_file(kernel_path) if kernel_present else None
    if abi_digest is None:
        detail = ("it is not there" if not kernel_present
                  else "it could not be opened")
        return CompatibilityRecordOutcome(
            recorded=False, record_path=None, verdicts_written=0,
            operator_message=(
                "Nothing was recorded about this project's capabilities: the "
                "file that runs them could not be read, so there is nothing to "
                f"tie a check to ({detail}). Fix step: update this project with "
                "the wizard, which installs that file, then run this again."))

    try:
        verdicts = classify_declared_capabilities(root)
    except CapabilityCompatibilityError as exc:
        # Deliberately NOT an empty record. Writing one would drop every verdict
        # already on disk and leave every capability in the project refused over
        # one file that could not be read -- and the verdicts already there are
        # each still bound to their own code, so leaving them is not a pass
        # granted to anything.
        return CompatibilityRecordOutcome(
            recorded=False, record_path=None, verdicts_written=0,
            operator_message=(
                f"Nothing was recorded about this project's capabilities: {exc} "
                "Anything recorded earlier has been left exactly as it was."))

    entries: List[Dict[str, Any]] = []
    unnamed = 0
    recorded_ids = set()
    for verdict in verdicts:
        if not verdict.capability_id:
            # A verdict with no capability to be about cannot be joined to
            # anything on the reading side, so writing it would put a row in the
            # record that no lookup can ever reach.
            unnamed += 1
            continue
        if verdict.capability_id in recorded_ids:
            # An inventory that declares one capability twice yields one verdict
            # per entry, and the reader refuses a record that says more than one
            # thing about a capability -- rightly, since two answers are not an
            # answer. Writing both would put the project in a state that
            # recording again could not clear, which is the one shape a refusal
            # must never have. Both verdicts are the classifier asked the same
            # question about the same id, reading the same files, so the second
            # says nothing the first does not.
            continue
        recorded_ids.add(verdict.capability_id)
        source_digest = _sha256_of_file(
            _capability_source_path(root, verdict.capability_id))
        bindable = source_digest is not None
        entries.append({
            CAPABILITY_ID_KEY: verdict.capability_id,
            CAPABILITY_SOURCE_DIGEST_KEY: source_digest,
            ABI_DIGEST_KEY: abi_digest,
            # The only place this pass overrides what it was handed, and it can
            # only ever override towards refusal: a yes that cannot be tied to
            # the bytes it is about could never be confirmed current later.
            COMPATIBLE_KEY: bool(verdict.structurally_compatible) and bindable,
            REASON_KEY: verdict.reason if bindable else _UNBINDABLE_REASON,
        })

    dest = root / COMPATIBILITY_RECORD_REL
    payload = {SCHEMA_KEY: RECORD_SCHEMA, VERDICTS_KEY: entries}
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        # Temp file then replace, so a crash part-way through leaves the
        # previous record intact rather than a half-written one that the reader
        # would (correctly, but pointlessly) refuse as damaged.
        os.replace(str(tmp), str(dest))
    except OSError as exc:
        return CompatibilityRecordOutcome(
            recorded=False, record_path=None, verdicts_written=0,
            operator_message=(
                "The checks were worked out but could not be written down "
                f"({COMPATIBILITY_RECORD_REL}: {exc.strerror or exc}). Fix step: "
                "check that folder can be written to, then run this again."))

    message = (
        f"Recorded a check for each of the {len(entries)} capabilities this "
        f"project declares, in {COMPATIBILITY_RECORD_REL}.")
    if unnamed:
        message += (
            f" {unnamed} entry/entries in this project's list of capabilities "
            "do not say which capability they are, so nothing could be recorded "
            "for them.")
    return CompatibilityRecordOutcome(
        recorded=True, record_path=str(dest), verdicts_written=len(entries),
        operator_message=message)
