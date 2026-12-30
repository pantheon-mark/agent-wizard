"""TYPED HOLD CLASSIFICATION -- is this capability's pause a CONSENT hold or an INTEGRITY hold?

WHY THIS EXISTS. A paused capability's hold has always been two materially different things
wearing one name, and the product shipped a state the operator could not leave because of it:

  * an **integrity** hold -- the capability's own code carries a measured build-time
    violation. Its repair is a code rebuild.
  * a **consent** hold -- the operator's approval lapsed or was withdrawn. Nothing is wrong
    with the code, and the repair is a fresh trial plus a fresh acceptance.

A supervised trial is a REAL LIVE WRITE that is immediately reverted -- it is not
copy-isolated, whatever the ``copy_run_proof`` artifact is named. So a trial may be admitted
through a CONSENT hold (an approval is precisely what a trial re-earns) and must NEVER be
admitted through an INTEGRITY hold (the code is measurably broken).

THE DANGEROUS CASE IS THE KINDLESS ONE, AND "KINDLESS IMPLIES CONSENT" IS THE DEFECT.
Nine released bundles (v0.14.0 - v0.22.0) wrote re-trial entries with no ``kind``; AWB-side
upgrades between 2026-07-11 and 2026-07-26 wrote gate-violation entries with no ``kind``
either. The declared field that separates them is ``writer_relpath``: every integrity
producer sets it, and this family's re-trial writer has never written it in any released
version.

COMPOSITION, NEVER A SECOND COPY. ``lifecycle_state.is_retrial_family_entry`` declares itself
THE ONE IMPLEMENTATION of the family join and already carries that veto; this module CALLS
it. Integrity recognition likewise defers to ``writer_state_core.is_bypass_writer_entry``
rather than re-listing kinds. **Nothing here re-spells a kind set**, because a second copy of
a classification is the shape of this family's worst defects.

ONE DELIBERATE DIVERGENCE, and it is stricter, not looser: ``is_retrial_family_entry`` accepts
``writer_relpath == ""`` as ours. This module treats it as UNKNOWN. An empty string is
malformed rather than absent, and it is invisible to the bespoke-writer safety set (which
requires a non-empty relpath) -- so admitting it would put an entry no safety view can see in
front of a live write.

SILENCE REFUSES, THROUGHOUT. Unrecognised kind, unhashable kind, non-dict entry, unreadable
queue: all UNKNOWN, and UNKNOWN never admits.

ENFORCEMENT CEILING, restated because this module sits at an authorization boundary:
build-time + operator-as-approver. It is NOT a runtime sandbox and NOT an OS-level guarantee.
Refusing admission here does not stop anything at runtime; it withholds a sanctioned route.
"""

from typing import Any, Dict, NamedTuple, Optional, Tuple

from external_write import lifecycle_state as _lifecycle
from external_write import writer_state_core as _writer_state
from external_write import _ext_write_state as _state

# THE HOLD-CLASS VOCABULARY IS IMPORTED, NOT RE-SPELLED. These three names are what BOTH
# authorization-affecting consumers key on -- the ledger validates every event's ``hold_class``
# against them and this module returns them as its verdict -- so a second spelling is the
# "two paths that must agree" shape at an authorization surface. They were spelled here as string
# literals identical to the ledger's, which is the invisible form of that defect: two definitions
# that AGREE drift only when someone renames one, and then two readers disagree about what a hold
# IS while every test still passes.
#
# Module scope is safe and was measured rather than assumed: ``hold_ledger``'s own module-scope
# import closure is ITSELF -- it imports nothing from this package -- so this edge closes no
# cycle. Re-exported under the same names so every existing reference in this module, and every
# caller reading them off this module, is unchanged.
# ★ THE IMPORT FORM IS THE PACKAGE-LEVEL ONE, AND IT IS NOT A STYLE CHOICE. A first version of
# this used `from external_write.hold_ledger import HOLD_CONSENT, ...` and the scanner refused it
# as a `sealed_kernel_import` violation, in 8 tests. This module is scanned in the CAPABILITY
# zone, where the sanctioned external_write surface is the allowlist
# {capability_api, operations, read_facade} and any other SUBMODULE import is the estate's exact
# historical bypass shape. `from external_write import <module>` is package-level, which the rule
# deliberately does not treat as a submodule reach -- which is why every pre-existing import in
# this file is already written that way. The boundary corrected the fix; it is recorded here so
# the next person does not re-derive it from a red suite.
from external_write import hold_ledger as _hold_ledger  # noqa: E402

# RE-EXPORTED, NOT RE-SPELLED. The string literals live in `hold_ledger` alone; these three names
# read their values, so a rename there propagates instead of diverging. Every existing reference
# in this module, and every caller reading these off this module, is unchanged.
HOLD_CONSENT = _hold_ledger.HOLD_CONSENT
HOLD_INTEGRITY = _hold_ledger.HOLD_INTEGRITY
HOLD_UNKNOWN = _hold_ledger.HOLD_UNKNOWN


class TrialAdmission(NamedTuple):
    """The aggregate verdict: TWO DECLARED ANSWERS FROM ONE PASS, plus a sentence.

    THE TWO ANSWERS ARE DIFFERENT QUESTIONS, and conflating them would ship a brick.

      * ``admitted`` -- *may a PAUSE-EXIT trial run for this capability?* This requires a
        CONSENT hold to exist, because re-earning a lapsed approval is what a pause-exit
        trial is FOR. It is the answer the pause-exit surface wants.
      * ``refused`` -- *is anything on record FORBIDDING a trial here?* An integrity hold,
        an unknown hold, a project-wide blocking violation, or state that cannot be read.
        **Nothing queued forbids nothing.** This is the answer an authorization gate wants.

    A GATE KEYED ON ``admitted`` WOULD REFUSE EVERY FIRST TRIAL EVER RUN. A brand-new
    capability seeking its first acceptance has no queue entry at all, and a trial is
    precisely how it earns the copy-run proof acceptance requires. So the safety-bearing
    answer is refusal-only, and the two are reported separately rather than one being
    derived from the other by a caller.

    ONE FUNCTION, ONE PASS. Two functions over one classification would be "two paths that
    must agree" -- the shape of four of the last five defects in this family.

    ``reason`` is a UX affordance and must NEVER be parsed by a caller to re-derive either
    answer. That is what the two booleans are for.

    INVARIANT, asserted by test over every shape this module can return, in both
    directions: ``admitted`` and ``refused`` are never both true.
    """
    admitted: bool
    refused: bool
    hold: Optional[str]
    reason: str


def classify_queue_entry(entry: Any, canonical_id: str) -> Optional[str]:
    """Classify ONE queue entry as this capability's consent hold, integrity hold, or unknown.

    Returns ``None`` when the entry is not about ``canonical_id`` at all -- deliberately
    distinct from ``HOLD_UNKNOWN``, which means *it is about this capability and we cannot
    tell what it is*. Collapsing those two would let a foreign entry refuse a trial.
    """
    if not isinstance(entry, dict):
        return HOLD_UNKNOWN
    if entry.get("mechanism_id") != canonical_id:
        return None

    # STATUS FIRST, and it is the difference between a hold and a memory of one.
    #
    # This function used to read ``kind`` and ``writer_relpath`` and never ``status``,
    # so an entry marked RESOLVED still read as this capability's integrity hold --
    # producing a refusal that says *rebuild it first* about code the entry itself
    # records as already repaired, with nothing left to clear. A state the operator
    # cannot leave, in the module built to end that class.
    #
    # It is REACHABLE rather than theoretical: closing a structurally-non-live entry
    # terminally IN THE QUEUE, with a resolved status, is the prescribed disposition
    # for one of this cut's own findings -- so fixing that one would have created a
    # permanent trial refusal for whichever capability owned it.
    #
    # A RESOLVED entry is NOT this capability's hold, and returns the same ``None`` a
    # foreign entry returns: in both cases nothing here is holding this capability.
    #
    # ANY OTHER STATUS IS UNKNOWN, which refuses -- the fail-closed direction, and the
    # one that was missing. A status this build cannot read is not evidence that
    # nothing is wrong; before this, an entry with an unrecognised status was
    # classified on its ``kind`` alone, so a consent kind under an unreadable status
    # ADMITTED a trial. Bounded on purpose: the declared statuses are the two this
    # package's own recorders write, so a project it wrote always has an exit.
    if entry.get("status") == _writer_state.QUEUE_STATUS_RESOLVED:
        return None
    if not _writer_state.is_open_queue_entry(entry):
        return HOLD_UNKNOWN

    kind = entry.get("kind")
    if kind is not None:
        # A NON-STRING kind is malformed and is refused HERE, before any delegation. This is
        # not defensiveness for its own sake: ``is_bypass_writer_entry`` evaluates
        # ``kind in _BYPASS_WRITER_KINDS`` against a FROZENSET, which hashes its left operand
        # and raises ``TypeError: unhashable type`` on a list or dict off disk. That crash
        # class is a known, deliberately FENCED defect at three sibling sites, and the
        # standing instruction is not to add a fourth. Guarding the input at this boundary
        # honours that: this module neither crashes nor becomes a new instance of it.
        # (``bool`` is excluded because ``True``/``False`` are ints, not kinds, and would
        # otherwise sail through every string test below.)
        if not isinstance(kind, str) or isinstance(kind, bool):
            return HOLD_UNKNOWN
        # `in tuple(...)` and never `in RETRIAL_TEXT`: same single source, but a tuple only
        # compares where a mapping would hash.
        if kind in tuple(_lifecycle.RETRIAL_TEXT):
            return HOLD_CONSENT
        if _writer_state.is_bypass_writer_entry(entry):
            return HOLD_INTEGRITY
        # A declared kind this build does not recognise -- an older classifier meeting a newer
        # bundle. Refuse rather than guess; this is what makes the module forward-safe.
        return HOLD_UNKNOWN

    # Kindless. The one deliberate divergence from is_retrial_family_entry: "" is malformed.
    if entry.get("writer_relpath") == "":
        return HOLD_UNKNOWN
    if _lifecycle.is_retrial_family_entry(entry, canonical_id):
        return HOLD_CONSENT
    return HOLD_INTEGRITY


class CapabilityHoldFacts(NamedTuple):
    """What this capability's queue entries SAY -- facts only, no policy.

    ``hold_class`` is the STRONGEST class across every entry about this capability, by the
    precedence unknown > integrity > consent, or ``None`` when nothing is about it. ``evidence``
    is the entries that produced it, in queue order, so a caller recording a hold can say what
    caused it instead of asserting a class with nothing behind it.

    WHY THIS EXISTS SEPARATELY FROM ``trial_admission``: two consumers now need the same
    precedence -- the trial-admission policy, and the hold ledger's writer -- and a second copy
    of a precedence order is how two readers come to disagree about what is holding a capability.
    This is the FACT REDUCTION only. Every policy decision stays in its own caller, which is why
    ``trial_admission`` below still spells out its own arms rather than deriving them from here.
    """
    hold_class: Optional[str]
    evidence: Tuple[Any, ...]


#: THE INTEGRITY WRITERS' OWN STRUCTURAL SIGNATURE, and it is a signature rather than a guess.
#: Measured by `ast` over both trees, across BOTH producers of an integrity pause marker --
#: ``upgrade_reconcile._write_paused_live_write_state`` and
#: ``upgrade_reconcile._safe_pause_entrypoint`` -- and all four fields appear in both. The
#: consent path (``lifecycle_state._fresh_marker_state`` / ``_merge_marker_state``) writes NONE
#: of them, verified on a copy of the real operator estate's own markers: two markers, zero
#: integrity fields between them.
#:
#: WHY STRUCTURAL FIELDS RATHER THAN THE INTEGRITY WRITER'S ``reason`` STRING. That writer is
#: TOOLKIT-side and cannot be imported from this emitted package, so keying on its reason would
#: mean re-spelling it here -- a second copy of an authorization input across a channel
#: boundary, which is strictly worse than keying on dict keys that need no import to name.
#:
#: WHY PRESENCE AND NOT TRUTHINESS. A present-but-empty ``violations`` still means an integrity
#: writer wrote this marker. Reading an empty list as "no integrity" would be the fail-open
#: direction on a malformed record.
MARKER_INTEGRITY_PROVENANCE_FIELDS = frozenset({
    "violations",
    "from_version",
    "to_version",
    "paused_content_sha256",
})


def classify_marker_provenance(marker_state: Any) -> str:
    """THE ONE ANSWER to "what CAUSE does this pause marker embody?", from the marker itself.

    ★ WHY THIS EXISTS, and it is the correction of a defect this module's own neighbour named.
    ``hold_ledger``'s opening rationale reads: *"a marker's ``canonical_id`` says WHOSE file it
    is, never WHICH cause it represents. Owner is not cause. Two designs died on that seam."*
    Both ledger writers then took each marker's declared OWNER, looked that capability up in the
    pending-migration queue, and used the resulting class as THE MARKER'S class. A queue entry
    for capability A proves A has a queued cause; it never proves A's MARKER was written by it.

    THE DIVERGENCE IS REAL, NOT THEORETICAL. An upgrade-time writer creates a marker carrying
    its own diagnostic fields; ``_merge_marker_state`` deliberately PRESERVES those foreign
    fields (its docstring: a full rewrite *"would silently destroy which-upgrade-introduced-the-
    violation context"*); and a RESOLVED entry is invisible to ``classify_queue_entry``. So the
    live queue can reduce to consent-only while the marker still carries integrity provenance.

    AND IT MATTERS EXACTLY WHERE IT DOES: ``consent`` is the ONE class a supervised trial may be
    admitted through, so a hold classified ``consent`` on owner-level coincidence is
    DISCHARGEABLE when the truth may be that the capability's code is measurably broken.

    ★ A TIMESTAMP JOIN WAS PROPOSED FIRST AND IS DEAD. Matching the marker's ``paused_at`` to a
    queue entry's ``requested_at`` proves the two records share a serialized SECOND, not a
    shared CAUSE -- so an older marker embodying an unresolved integrity cause and a later,
    unrelated consent entry inside the same second MATCH, and the match records ``consent``.
    That is fail-OPEN at an authorization boundary. The opposite direction fails too: a
    precision change or a second-boundary straddle turns every contemporaneous hold into
    ``unknown`` and locks trials out globally. Both directions fail and the costs are not
    comparable. **A timestamp coincidence is never an authorization input.** Do not re-propose
    it; and note the write-ORDER asymmetry that makes calibration impossible anyway -- the
    upgrade path writes the MARKER BEFORE the queue entry, while the lifecycle path queues the
    entry and writes no marker there at all.

    THREE ARMS, EACH A POSITIVE DECLARATION, SILENCE REFUSES:

      * any field from ``MARKER_INTEGRITY_PROVENANCE_FIELDS`` PRESENT -> ``integrity``
      * else this path's own declared reason (``lifecycle_state.CONSENT_PAUSE_REASON``)
        -> ``consent``
      * else -> ``unknown``

    INTEGRITY OUTRANKS CONSENT, matching ``capability_hold_facts``' own fail-closed precedence
    (unknown > integrity > consent). The sanctioned writers cannot produce a marker carrying
    both signatures -- the merge only ``setdefault``s a reason -- so such a marker is malformed,
    and ``integrity`` is the fail-closed reading of it.

    ``unknown`` IS NOT AN ERROR VALUE, IT IS A FACT: *the pause is real and its cause cannot be
    established.* It refuses, and no consent trial can release it. Guessing ``consent`` from
    missing evidence would invent a releasable state, which is the whole defect being closed
    here. A machine must never manufacture the one dischargeable class in order to restore
    reachability -- the honest remedy for an unestablishable cause is a recorded human
    adjudication, which is deliberately NOT built here (it is an event-model change to a
    released ledger and travels with the authority cutover).

    NEVER RAISES. This sits in front of a write-authorizing decision on a best-effort recorder
    that must not break a reconcile which has always worked; a malformed marker returns
    ``unknown`` rather than aborting. Note the ``bool`` exclusion below is unnecessary here (a
    ``bool`` is not a mapping) and is not written -- unlike ``classify_queue_entry``, which
    needs it because ``True``/``False`` are ``int``s and would sail through its string tests.
    """
    if not isinstance(marker_state, dict):
        return HOLD_UNKNOWN
    #: KEY PRESENCE, never a truthiness test. See the constant's own note.
    if MARKER_INTEGRITY_PROVENANCE_FIELDS & set(marker_state):
        return HOLD_INTEGRITY
    #: The consent path's declared reason, IMPORTED from the module that writes it rather than
    #: re-spelled -- a second spelling of a string that decides a class is the "two paths that
    #: must agree" shape at an authorization surface.
    if marker_state.get("reason") == _lifecycle.CONSENT_PAUSE_REASON:
        return HOLD_CONSENT
    return HOLD_UNKNOWN


def resolve_hold_class(marker_state: Any, queue_facts: Any) -> str:
    """THE ONE FUNCTION BOTH LEDGER WRITERS CALL. The marker decides the class; the queue may
    only WEAKEN it, never strengthen it.

    ★ WHY THE QUEUE IS STILL AN INPUT AT ALL, having just been removed as the decider. Because
    dropping it entirely would be a fail-OPEN WIDENING, and that has to be said plainly rather
    than discovered by a reader diffing behaviour. Before this repair, a marker with NO queue
    entry produced ``unknown`` -- ``facts.hold_class or HOLD_UNKNOWN``, with ``None`` meaning
    "the queue says nothing about this capability". If the class came from the marker ALONE, a
    marker carrying the consent reason with no queue entry behind it would newly resolve to
    ``consent``, which is the one class a supervised trial may discharge. A previously-refusing
    hold would have become releasable, on a change whose entire purpose is the opposite.

    THE RULE, therefore, is asymmetric ON PURPOSE:

      * ``integrity`` and ``unknown`` need the MARKER only. Both refuse; neither can be
        discharged by a trial, so no corroboration is owed before recording them. Refusing on
        one source is never the fail-open direction.
      * ``consent`` needs the marker's declared consent reason AND queue evidence about this
        capability. **A marker may never be the SOLE authority for the dischargeable class.**

    So this is strictly no weaker than what shipped, at every input, and strictly stronger where
    the marker carries integrity provenance the queue cannot see.

    NOTE WHAT IS *NOT* CLAIMED. The queue evidence is a presence check, not a match: it does not
    prove the queue entry caused THIS marker -- nothing available here can, which is the whole
    finding. It is a second condition on the releasable class, and its honest name is
    corroboration. Full continuous corroboration (typed per-marker projections bound to a hold by
    id and fingerprint, markers as a refusal-only tripwire that can never authorize) is the
    authority cutover's, and is deliberately not built here.

    ``queue_facts`` is a ``CapabilityHoldFacts`` or anything with an ``evidence`` attribute; a
    value without one contributes NO corroboration, which is the fail-closed reading.
    """
    hold_class = classify_marker_provenance(marker_state)
    if hold_class != HOLD_CONSENT:
        return hold_class
    if not getattr(queue_facts, "evidence", None):
        return HOLD_UNKNOWN
    return hold_class


#: THE CLASSES A MACHINE MAY NOT DISCHARGE ITS WAY OUT OF. ``consent`` is the one class a
#: supervised trial may be admitted through; these two refuse, and nothing automatic may convert
#: them into the one that does not.
PROTECTED_HOLD_CLASSES = frozenset({HOLD_UNKNOWN, HOLD_INTEGRITY})


def may_supersede(existing_hold_class: Any, new_hold_class: Any) -> bool:
    """May a hold of ``new_hold_class`` replace an ACTIVE hold of ``existing_hold_class``?

    ★ WHY A SEPARATE GUARD EXISTS AT ALL, given that both writers now classify from the same
    marker. Because ``derive_hold_id`` hashes the hold CLASS, so the instant two writers -- or
    two RUNS -- disagree about a class, the id moves, and the recorder's own "the cause MOVED"
    path resolves the live hold and opens the replacement. That path is correct for a genuine
    cause move and catastrophic for a downgrade: it is exactly how the previous repair was
    measured INERT, with the migration writing ``unknown`` and the recorder replacing it with an
    owner-derived ``consent`` one statement later.

    Sharing one classifier makes the disagreement unlikely; this REFUSES the downgrade on the
    sanctioned path even when it happens. Bounded honestly, because this package's ceiling is
    build-time plus operator-as-approver and nothing here is a runtime guarantee: a caller that
    reaches `hold_ledger.append_events` directly can still write whatever class it likes. What
    this makes impossible is nothing; what it makes REFUSED is the recorder's own path, which is
    the only path that writes a hold in the reconcile flow. A shape with no failure mode would be better than a guard, and it is
    not available here: the id must depend on the class (a payload or cause change has to yield
    a new identity), and a pre-existing ledger written by an older build can hold a class this
    run would classify differently. So the two halves are complementary, not redundant.

    THE RULE, and it is a DOWNGRADE ban rather than a freeze: an active ``unknown`` or
    ``integrity`` hold may never be replaced by a ``consent`` one. Everything else is permitted,
    including ``unknown`` -> ``integrity`` (a cause that becomes establishable must be allowed
    to become establishable) and ``consent`` -> anything (consent is the weakest class and holds
    nothing back that a stronger one would not).

    FAIL-CLOSED ON AN UNRECOGNISED EXISTING CLASS. An older classifier meeting a newer bundle's
    hold refuses to supersede it: resolving a record whose meaning this build cannot read is the
    fail-open direction, and this module's whole doctrine is that an unreadable thing refuses.
    A non-string, a ``bool`` (which is an ``int``, and would otherwise compare its way through)
    and an unknown vocabulary word all refuse.
    """
    if isinstance(existing_hold_class, bool) or not isinstance(existing_hold_class, str):
        return False
    #: THE LEDGER'S OWN VALIDATION SET, read off the already-imported module rather than
    #: re-spelled here. `hold_ledger` is the leaf and is where this set enforces every event's
    #: class, so it is the single source; a local `{HOLD_CONSENT, HOLD_INTEGRITY, HOLD_UNKNOWN}`
    #: would be the duplicate-that-agrees this package has already had to remove once. And the
    #: access is an ATTRIBUTE on a package-level module import, never
    #: `from external_write.hold_ledger import ...` -- that form is a `sealed_kernel_import`
    #: violation in this module's zone, as the import note above records.
    if existing_hold_class not in _hold_ledger._HOLD_CLASSES:
        return False
    if existing_hold_class in PROTECTED_HOLD_CLASSES and new_hold_class == HOLD_CONSENT:
        return False
    return True


def capability_hold_facts(entries: Any, canonical_id: str) -> CapabilityHoldFacts:
    """Reduce every entry about ``canonical_id`` to one class plus the evidence behind it.

    PRECEDENCE, and the order is the fail-closed one: an entry this build cannot read
    (``unknown``) outranks a measured violation (``integrity``), which outranks a lapsed
    approval (``consent``). Silence about a capability is ``None`` -- deliberately NOT
    ``unknown``, because "nothing is queued about this" and "something is queued and cannot be
    read" are opposite facts, and collapsing them is a mistake this module has already had to
    correct once in its own return value.
    """
    if not isinstance(entries, list):
        return CapabilityHoldFacts(HOLD_UNKNOWN, ())
    mine = []
    for entry in entries:
        verdict = classify_queue_entry(entry, canonical_id)
        if verdict is not None:
            mine.append((verdict, entry))
    if not mine:
        return CapabilityHoldFacts(None, ())
    for wanted in (HOLD_UNKNOWN, HOLD_INTEGRITY, HOLD_CONSENT):
        if any(v == wanted for v, _ in mine):
            return CapabilityHoldFacts(
                wanted, tuple(e for v, e in mine if v == wanted))
    return CapabilityHoldFacts(HOLD_UNKNOWN, tuple(e for _, e in mine))


def trial_admission(project_root: str, canonical_id: str) -> TrialAdmission:
    """Both answers about a supervised trial for ``canonical_id``, from one pass.

    READ ``TrialAdmission`` FIRST: ``admitted`` and ``refused`` are different questions and
    an authorization gate wants the second one. What follows describes ``admitted``.

    Three independent conditions, ALL required for ``admitted``:

      1. **No blocking integrity anywhere in the project.** Attribution-free, per the standing
         principle that safety keys on the PRESENCE of an unresolved violation and never on
         attributing it to an owner. The authority is
         ``blocking_bespoke_writer_migrations`` -- the project's single declared answer to
         "what holds back live-enable" -- NOT the wider open set. Deriving a second, stricter
         set here would be "two paths that must agree", and it would render a recorded
         operator risk-acknowledgement inert, which is the one thing such a record is for.
      2. **No UNKNOWN entry for this capability.** Silence refuses.
      3. **A CONSENT hold for this capability exists.** Nothing to admit otherwise.

    An unreadable queue REFUSES; it never reads as "nothing queued".

    ``refused`` is conditions 1 and 2 alone -- *is anything on record forbidding a trial?* It
    is deliberately NOT the negation of ``admitted``: the arm where no hold exists at all
    admits nothing and forbids nothing, and a gate that treated the two as complements would
    refuse a brand-new capability's first trial, which is the one it cannot become acceptable
    without.
    """
    try:
        entries = _writer_state.read_migration_queue(project_root)
    except Exception:
        # HOLD IS ``UNKNOWN``, NOT ``None``, and that is this module's own doctrine
        # applied to its own return value: "unrecognised kind, unhashable kind, non-dict
        # entry, unreadable queue: all UNKNOWN". It reported ``None`` here, which is the
        # value the NOTHING-IS-QUEUED arm reports -- so a broken queue and an unheld
        # capability said the same thing to a caller, and they are opposite facts.
        return TrialAdmission(
            admitted=False, refused=True, hold=HOLD_UNKNOWN,
            reason="the pending-migration queue could not be read, so this check "
                   "cannot establish that a trial is safe. Repair or restore "
                   "agents/handoffs/pending_migrations.json, then try again.")

    # THE FACTS come from the one shared reduction; the ARMS below stay here, spelled out.
    # That split is deliberate: sharing the precedence removes a second copy of it, and moving
    # the arms would delete this module's own explicit statements of what refuses a trial.
    facts = capability_hold_facts(entries, canonical_id)
    mine = [facts.hold_class] if facts.hold_class is not None else []

    if HOLD_UNKNOWN in mine:
        return TrialAdmission(
            admitted=False, refused=True, hold=HOLD_UNKNOWN,
            reason="this capability has a pending record whose cause cannot be "
                   "determined, so a trial is refused.")
    # ★ THIS ARM IS NOT INDEPENDENTLY EXERCISED, and that is measured rather than
    # suspected. Removing it -- even deleting it outright -- leaves every test in this
    # package green, because every own-capability integrity entry the fixtures can
    # produce is ALSO in the project-wide blocking set below, which then answers.
    # The control that makes this a real finding rather than a guess: disabling the
    # project-wide arm instead DOES kill, on the foreign-violation cases only that arm
    # can see. So the two arms are mutually redundant on the shipped population, and
    # this one carries no case of its own there.
    #
    # THE POPULATION THAT WOULD DISTINGUISH IT is an own-capability integrity entry
    # that is open but NOT blocking -- i.e. one in the acknowledged-risk or
    # structurally-non-live state. AND THAT IS EXACTLY THE CASE THE TWO REVIEWERS
    # SPLIT ON: one held that an acknowledgement is a recorded human decision the
    # gate must respect, the other that acknowledgement is not resolution and
    # integrity evidence still refuses. Writing a test that asserts either side would
    # settle by fixture a question that was put to review and came back split.
    #
    # SO: DO NOT DELETE IT, and DO NOT MANUFACTURE A CASE FOR IT. It is the only
    # positive statement in this module that an own-capability integrity hold refuses
    # a trial, which one reviewer's boundary condition requires in those words -- and
    # a module whose design is that silence refuses should not lose its one explicit
    # statement of a refusal because the redundant path currently gets there first.
    if HOLD_INTEGRITY in mine:
        return TrialAdmission(
            admitted=False, refused=True, hold=HOLD_INTEGRITY,
            reason="this capability's own code has an unresolved violation on "
                   "record. Rebuild it first; a trial cannot stand in for that.")

    try:
        blocking = _state.blocking_bespoke_writer_migrations(project_root)
    except Exception:
        return TrialAdmission(
            admitted=False, refused=True, hold=HOLD_UNKNOWN,
            reason="the external-write state could not be read, so this check "
                   "cannot establish that a trial is safe.")
    if blocking:
        return TrialAdmission(
            admitted=False, refused=True, hold=HOLD_INTEGRITY,
            reason="this project has an unresolved external-write violation "
                   "outstanding, so no trial runs anywhere in it until that is "
                   "resolved.")

    if HOLD_CONSENT in mine:
        return TrialAdmission(
            admitted=True, refused=False, hold=HOLD_CONSENT,
            reason="this capability is switched off pending your approval, and "
                   "nothing else is outstanding, so a trial may run.")
    # NOT ADMITTED AND NOT REFUSED, and this is the one arm where the two answers
    # genuinely differ. There is no pending approval to re-earn, so a pause-exit trial has
    # nothing to do -- and nothing on record forbids a trial either. A gate that read
    # ``admitted`` here would refuse a brand-new capability's FIRST trial, which is the one
    # a capability cannot become acceptable without.
    return TrialAdmission(
        admitted=False, refused=False, hold=None,
        reason="no pending approval record was found for this capability, so "
               "there is nothing for a trial to re-earn.")
