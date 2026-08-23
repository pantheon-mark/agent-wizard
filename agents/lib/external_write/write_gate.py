"""The deterministic pre-write gate: the runtime-enforcement heart of the safety
substrate.

`run_operation` (adapters.py) is the single chokepoint every external write passes through.
This module supplies the deterministic gate it runs BEFORE anything touches the
surface, making the design's core invariant mechanically true:

    No high-risk external action may run unless it is covered by a descriptor-declared,
    ACCEPTED phase — and until accepted, only against the declared test target (copy /
    bounded_sample / dry_run / native_undo), never live. An accepted phase authorizes only
    the declared bounded-test actions during build/supervised — it is NOT blanket live
    authorization.

THE OVERRIDING PROPERTY is fail-safe everywhere: a missing input (absent target signal,
absent/unreadable/malformed descriptor set, unknown/unclassified risk) must NEVER open the
gate. Every branch below defaults to refuse.

Design points settled from the code:

  * Target signal — an explicit, machine-readable `target` argument threaded through
    run_operation, whose test-target vocabulary REUSES dependency_projection.TEST_TARGETS and
    whose copy value reuses copy_run_proof's copy-surface convention: an Operation whose
    surface is COPY_SURFACE ("copy_surface") is implicitly a copy target even with no explicit
    target. A declared test target is honored ONLY when the op physically targets a recognized
    test/copy surface (is_test_surface); a test-target claim on a live surface is refused (I1),
    because the target string is a caller assertion and the write lands on op.surface.
    For a gated op an ABSENT target (no arg + a non-copy surface) fails safe to refuse
    — the gate never defaults to live. Extending the Operation record was rejected: its
    canonical_repr / digest is hash-bound (broker receipts key off it) and a target is an
    execution-context signal, not part of the operation's approved identity.

  * Blast-radius counter — an injected ledger the gate consumes through ONE atomic
    `reserve(units, ceilings)`, which performs the ceiling checks and the increment inside a
    single critical section. The counter is NOT keyed on anything the operation carries. The
    in-memory `InvocationLedger` holds one monotone unit count for its own instance lifetime,
    owned by the caller (per-session / per-batch). The disk-authoritative
    `PersistentInvocationLedger` is keyed by a `ledger_window_id` DERIVED
    (`derive_ledger_window_id`) from the six verified run-identity inputs named in
    `LEDGER_SCOPE_FIELDS`, and is constructed from a `LedgerScope`, never from a bare window
    id. An earlier form keyed the count on `surface::op_kind`, so the operation itself chose
    which count its own limit was enforced against; that key is DELETED rather than
    re-spelled, because the window id already names the window and a second name for it is a
    second thing to keep in agreement. Each implementation DECLARES its lifetime in
    `WINDOW_DURABILITY`, which is what the gate reads — never a type.

    The surface is still required at the funnel, on its own separate merits and no longer as
    a key defence: every op reaching the live-enforcement funnel must carry the surface the
    RUNNING capability itself declares (`bound_surface`, obtained from the capability module
    the trusted identity selected, NEVER from the operation), because the descriptor entry
    and the per-operation limit it carries were granted to that capability for the outside
    system it declares. An absent `bound_surface` refuses and a mismatch refuses; there is no
    fallback arm.

    For a live irreversible op an ABSENT ledger fails safe to refuse (the cap cannot be
    enforced without a counter), and an op whose effective target is live additionally
    refuses a ledger that does not declare disk-authoritative durability, since a count that
    dies with the process is the same as no limit. A stored record that is unreadable,
    malformed, of an unknown schema, or belonging to a different window REFUSES rather than
    reading as zero consumed — an ABSENT file is still the sound zero (nothing spent yet),
    and that distinction is the decoder's, not the caller's. Recording happens at gate-permit
    time; over-counting on a later refusal is the SAFE direction for a blast-radius cap.

Vocabulary constants below are duplicated from wizard/scripts/lib/dependency_projection.py
(external_write cannot import the build-side tree, a deliberate boundary) and pinned equal by cross-tree
tests in test_external_write_write_gate.py, exactly as contracts.RISK_CLASSES is.

Stdlib only — no third-party dependencies.
"""

import hashlib
import json
import os
import stat as _stat
import tempfile
from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

try:  # POSIX advisory file locking (mac/Linux — the operator-project target).
    import fcntl as _fcntl
except Exception:  # pragma: no cover - non-POSIX fallback (no cross-process lock)
    _fcntl = None

from external_write.operations import Operation, Result
from external_write.contracts import OperationContract, get_contract


# ---------------------------------------------------------------------------
# Vocabulary (duplicated from dependency_projection.py; cross-tree-tested)
# ---------------------------------------------------------------------------

# The one risk class the gate must NEVER reach by silent fallback (design §4.5): an explicit
# read_only_local classification skips the gate; an ABSENT/unknown one never resolves here.
READ_ONLY_LOCAL = "read_only_local"

# An absent/unrecognized risk_class resolves to the MOST-protected class, never the safe
# one. Mirrors dependency_projection.FAIL_SAFE_RISK_CLASS / resolve_risk_class().
FAIL_SAFE_RISK_CLASS = "irreversible_external"

# The classes the gate treats as high-risk: acceptance + test-target required. Everything in the
# risk vocabulary except read_only_local (never gated) and reversible_external (already gated by
# the broker + copy_run_proof; the seeded status ops live here and stay ungated by this module).
GATED_RISK_CLASSES = frozenset({
    "irreversible_external", "standing_automation", "sensitive_data",
})

# The declared-test-target vocabulary (design §4.5/§4.7/§5.1), reused verbatim from
# dependency_projection.TEST_TARGETS. A gated op may run against any of these before acceptance.
TEST_TARGETS = frozenset({"copy", "bounded_sample", "dry_run", "native_undo"})

# TEST_TARGETS splits into
# two safety classes by LIVE BLAST RADIUS, not by the word "test" — a bounded live sample is a
# subset of the LIVE resource and cannot be made safe by surface separation the way copy is.
# The two classes below partition TEST_TARGETS EXACTLY (pinned by a test in
# test_external_write_write_gate.py) so a future test-target string can never silently default
# into the wrong safety class.
#
#   ISOLATED_TEST_TARGETS   — no live blast radius at all. `copy` is surface-based
#     (COPY_SURFACE, descriptor-independent) — unchanged/byte-identical. `dry_run` permits
#     unconditionally at THIS gate; that permit is SAFE only because a separate adapter
#     guarantees dry_run never reaches client.write (the gate authorizes the intent, the
#     adapter enforces no-mutation) — see evaluate_write_gate below.
#   LIVE_BOUNDED_TEST_TARGETS — a REAL live write to a bounded subset of the live resource
#     (perform-then-revert for native_undo; a bounded live sample for bounded_sample). These
#     are NOT surface-isolated, so they run the SAME live-enforcement funnel as an accepted
#     live write (recovery floor + mandatory cap + ledger) — the only relaxation vs. the
#     accepted live path is dropping the `accepted: true` requirement (a DECLARED capability
#     whose declared_test_target exactly matches suffices; see _declared_entry below).
ISOLATED_TEST_TARGETS = frozenset({"copy", "dry_run"})
LIVE_BOUNDED_TEST_TARGETS = frozenset({"bounded_sample", "native_undo"})

# The ONE live-bounded target a journaled trial (apply -> verify -> undo -> verify-restored) runs
# against. Defined HERE, in the module that owns the target vocabulary, and imported by
# `write_authorization` — which holds the reasoning for why a trial is narrowed to this one of the
# two live-bounded targets, and is the module that enforces the narrowing. One definition, so the
# gate's additive trial declaration below and the trial's own target check can never be spelled
# differently.
TRIAL_TARGET = "native_undo"

# The ADDITIVE trial declaration on a descriptor entry. A capability declares ONE ordinary test
# target in `declared_test_target`; this second, independent key declares that the capability may
# ALSO be trialled. It is additive by construction — recording it never touches, rewrites or
# reinterprets `declared_test_target`, which stays the single validated string it has always been,
# so every descriptor written by an earlier bundle keeps meaning exactly what it meant.
#
# It grants the TRIAL target and nothing else (see _declared_entry): a value other than
# TRIAL_TARGET in this key grants nothing, so it can never be used to widen a capability into some
# other test target. ABSENCE REFUSES — silence is not a trial declaration, and there is no fallback
# arm. The operator-reachable writer that records it is
# `capability_registration.record_trial_declaration`, which writes only on the operator's own
# words and never infers the declaration from anything in the code.
TRIAL_DECLARATION_KEY = "declared_trial_target"

# The operator's own words authorizing the trial declaration above, recorded alongside it as
# provenance. Nothing in this module reads it: it exists so the declaration on disk names the
# operator turn it came from, and so a reviewer can tell a recorded decision from an assumed one.
TRIAL_DECLARATION_APPROVAL_KEY = "declared_trial_target_approval"

# The explicit live-target signal. A gated op must carry target=LIVE_TARGET affirmatively to
# even attempt a live write — it can never reach live by omission.
LIVE_TARGET = "live"

# The targets that reach the outside system's REAL resource — the live target itself plus the
# live-bounded test targets, which write to a bounded subset of it rather than to a copy. Spelled
# ONCE, here, beside the two sets it unions, because "does this touch the live resource?" is asked
# in more than one place and three spellings of one question is how they drift apart. An isolated
# copy and a dry run are deliberately NOT members: neither reaches the real resource.
_LIVE_OR_LIVE_BOUNDED_TARGETS = frozenset({LIVE_TARGET}) | LIVE_BOUNDED_TEST_TARGETS

# The preview target. Defined HERE, in the module that owns the target vocabulary and for the
# same reason TRIAL_TARGET is, and imported by the modules that ask "is this a preview?" — the
# gate skips the blast-radius reservation for one, `write_authorization` skips the pure plan()
# hoist for one, and the adapter returns before any write for one. Three comparisons that must
# agree, so they compare against one name rather than three spellings of a string.
DRY_RUN_TARGET = "dry_run"

# copy_run_proof's copy-surface convention (copy_run_proof._synthetic_op). An Operation on this
# surface is inherently a copy target. Reusing it is why this module introduces no parallel mechanism.
COPY_SURFACE = "copy_surface"

# The recognized bounded/copy/test surfaces (I1): physical surfaces a write can land on WITHOUT
# reaching the operator's live record. A declared test target (copy/bounded_sample/dry_run/
# native_undo) is a caller ASSERTION about intent; it is honored only when the op physically
# targets one of these surfaces — otherwise a caller could pass target="copy" on a live surface
# and the write would still hit the live record. The sole convention today is copy_run_proof's
# COPY_SURFACE; a real bounded_sample / dry_run surface is a future concern and must be added here
# EXPLICITLY (never inferred), exactly like the vocabulary constants above.
TEST_SURFACES = frozenset({COPY_SURFACE})


def is_test_surface(surface: Any) -> bool:
    """True iff `surface` is a recognized bounded/copy/test surface — one a write cannot use to
    reach the operator's live record. Deterministic and fail-safe: an unrecognized surface is
    NOT a test surface, so a claimed test target on it is refused (I1)."""
    return surface in TEST_SURFACES


# ---------------------------------------------------------------------------
# System clock — the single source of any date this module writes
# ---------------------------------------------------------------------------

def system_clock() -> datetime:
    """Return the current UTC time from the system clock. The gate NEVER accepts a
    model-authored / passed-in 'today' string; every timestamp it writes originates here.
    Injectable in run_operation via `clock=` for deterministic tests. Reusable by any future
    module that needs the same clock discipline."""
    return datetime.now(timezone.utc)


def _iso_z(dt: datetime) -> str:
    """ISO-8601 UTC with Z suffix (matches the receipt/broker timestamp format)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Fail-safe descriptor-set loader
# ---------------------------------------------------------------------------

# The project-root-relative path to the ONE descriptor-set file every emitted
# writes-back system carries (security/capability_descriptors.json). It holds the FULL
# descriptor set — every declared descriptor, `accepted` flags varying — not only the accepted
# ones; the prior name (ACCEPTED_DESCRIPTOR_SET_PATH) misled at a trust surface. BOTH gates read
# this SAME file: this module (write_gate, runtime) filters on `accepted: true` plus the join
# below — an entry's own `id` equal to the RUNNING capability's identity, at the op's effective
# risk class, never the operation's surface; the build-time coverage gate (coverage_gate.py)
# ignores `accepted` entirely and checks only DECLARATION. The loader's `open(path)` resolves
# against cwd — both the coverage-gate CLI and agent invocations run from the operator project
# root (see coverage_gate.py's CLI docstring and the project's operating rule that agents run
# from project root), so this project-root-relative path resolves correctly from either caller.
DESCRIPTOR_SET_PATH: Optional[str] = "security/capability_descriptors.json"

# The project-root-relative directory holding the persistent, per-run
# blast-radius ledgers (one JSON file per ledger_window_id — see
# PersistentInvocationLedger). Disk-first + audit convention, resolved against
# cwd exactly like DESCRIPTOR_SET_PATH (agents run from the operator project
# root). Fail-safe: an absent ledger file reads as zero consumed, not an open
# gate — see PersistentInvocationLedger._read_counts.
DEFAULT_LEDGER_DIR = "security/invocation_ledgers"

# THE SUFFIX A LEDGER RECORD'S FILENAME ENDS IN, and its one spelling here.
# `PersistentInvocationLedger` builds every record path from it below, so a
# reader that has to pick the records out of that directory joins on the value
# the WRITER declares rather than re-spelling it. That matters more than tidiness
# here: the same directory also holds one zero-byte `<record>.lock` per window —
# 15 records and 15 locks on a real operator estate — and a reader that enumerates
# it without this filter hands a lock file to the record decoder, which correctly
# refuses it as unreadable. A fail-closed reader would then refuse every project
# that has ever run one operation.
LEDGER_FILE_SUFFIX = ".ledger.json"

# The project-root-relative directory the emitted upgrade-reconcile step
# (wizard/scripts/lib/upgrade_reconcile.py, build-side) writes per-mechanism
# pause-state JSON into (F-55 B2). BUILD<->RUNTIME VALUE CONTRACT: that module
# defines its own PAUSED_MECHANISMS_DIR_REL constant with this SAME string
# value -- it WRITES the markers, this module READS them, and neither can
# import the other (upgrade_reconcile.py is a build-side script; this module
# is emitted into the operator runtime and must not import the build-side
# tree). The two constants are pinned equal BY VALUE in
# test_external_write_write_gate.py (a cross-tree test, run from
# wizard/scripts/lib, which CAN import both modules) -- never let them drift
# independently. Resolved against cwd exactly like DESCRIPTOR_SET_PATH /
# DEFAULT_LEDGER_DIR above (agents run from the operator project root).
PAUSED_MECHANISMS_DIR = ".wizard/paused-mechanisms"


def load_descriptor_set(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load the machine-readable descriptor set (the render_descriptor_registry_json shape: a
    JSON array of entries with id/name/action_class/risk_class/recovery_profile_ref/
    declared_test_target/blast_radius_cap/accepted). Holds the FULL set — every declared
    descriptor, `accepted` flags varying; write_gate filters on `accepted: true` plus the join
    below — an entry's own `id` equal to the RUNNING capability's identity, at the op's effective
    risk class, never the operation's surface; the build-time coverage gate ignores `accepted`
    entirely.

    FAIL-SAFE by construction: any missing input — no path configured, absent file, unreadable
    file, malformed JSON, or a non-array payload — returns [] (nothing accepted/declared), so a
    live gated op is refused. It NEVER raises and NEVER treats an unreadable set as permissive."""
    if path is None:
        path = DESCRIPTOR_SET_PATH
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return data


class CapabilityHolds(NamedTuple):
    """The pause markers, WITH the attribution they have always carried on disk.

    scoped:       capability_id -> frozenset(op_kind) for every marker declaring a usable
                  ``canonical_id``. Holds only that capability.
    unattributed: the union of op_kinds from markers that declare NO usable
                  ``canonical_id``. Holds EVERYTHING, which is the pre-scoping behaviour
                  preserved exactly -- a hold that cannot be attributed cannot be ruled out
                  as applying to you, so it must not be narrowed.
    marker_state: each attributed marker's OWN parsed object, verbatim and UN-INTERPRETED,
                  keyed by the capability that declared it. NOTHING in this gate's decision
                  reads it. It exists so a hold's CAUSE CLASS can be established from the
                  marker's own typed provenance instead of from a queue lookup on the marker's
                  declared OWNER -- "a marker's ``canonical_id`` says WHOSE file it is, never
                  WHICH cause it represents", which is ``hold_ledger``'s own founding sentence
                  and was contradicted by its own migration.

                  DELIBERATELY UN-INTERPRETED, AND THAT IS THE WHOLE POINT. This loader hands
                  over what the marker SAID and declares nothing about what any field MEANS;
                  ``hold_classification`` is the single authority on meaning. A field list here
                  would be a second copy of that authority -- two sets that must agree, which
                  is this family's most-repeated defect -- and it would also make this module
                  import the classifier -- an edge `ast` finds nowhere in this module today,
                  at module scope OR inside a function (control: the same walk does find
                  `hold_classification`'s own import of `hold_ledger`, so the zero is real).

                  An UNATTRIBUTED marker contributes NOTHING here, by construction: it has no
                  declared capability to key on, and keying it by its FILENAME would be
                  identity inferred from incidental structure. Its op_kinds still land in
                  ``unattributed`` and still hold everything.

    IDENTITY IS NEVER INFERRED FROM THE MARKER'S FILENAME. A marker is named
    ``<canonical_id>.json`` by construction, so a stem would usually be right -- and
    "usually right, derived from incidental structure" is the exact family this package has
    spent five cuts removing. A stem is not a declaration.
    """
    #: PARSED, NOT AUTHORIZING (2026-08-21). Nothing in the gate's decision reads this;
    #: letting it narrow a hold breached the coarse-safety principle. Kept because the loader's
    #: fail-closed shape checks read each marker's declared id.
    scoped: Dict[str, frozenset]
    unattributed: frozenset
    #: PARSED, NOT AUTHORIZING, for the same reason ``scoped`` is. REQUIRED rather than
    #: defaulted on purpose: a default would let a construction site that forgot to populate it
    #: return silent emptiness, and every capability would then classify ``unknown`` and refuse
    #: every trial globally -- fail-closed, but SILENTLY, which is the direction that reads as
    #: "safely fixed". Required means a forgotten site fails loudly at the call. Both
    #: construction sites are in this module and both are updated.
    marker_state: Dict[str, Dict[str, Any]]

    @property
    def all_op_kinds(self) -> frozenset:
        """Every held op_kind regardless of attribution -- the pre-scoping union, DERIVED.

        A VIEW, never a second authority: it is computed from this object's own fields, so it
        cannot disagree with the decision. Nothing in the gate consults it; it exists for
        callers asking "is anything at all holding this kind", which is a different and
        weaker question than the one `_hold_refusal_condition` answers.
        """
        out = set(self.unattributed)
        for kinds in self.scoped.values():
            out.update(kinds)
        return frozenset(out)


def _hold_refusal_condition(holds: "CapabilityHolds", op_kind: str,
                            ledger_kinds: frozenset = frozenset()) -> Optional[str]:
    """Does a pause hold this operation? ONE membership test against the ATTRIBUTION-FREE union.

    ★ RESTORED TO COARSE 2026-08-21, and the capability-scoped form it replaces is recorded rather
    than quietly dropped. That form took a ``capability_id`` and let a marker's DECLARED
    ``canonical_id`` narrow whom the pause held. **It breached this project's standing
    coarse-safety rule** -- safety at a trust boundary depends on the PRESENCE of an unresolved
    violation, never on ATTRIBUTING it to an owner, and precision is a UX affordance rather than a
    safety input -- because a permission that exists BECAUSE attribution resolved is attribution
    deciding safety. Two independent reviewers reached that conclusion, the same design had already
    been proposed and withdrawn by its own proposer at an earlier revision, and the comment at this
    function's own call site already said the union was *"deliberately coarse: a disclosed bound,
    ruled correct twice"* while the scoped code contradicted it.

    THE COST IS REAL AND IS ACCEPTED, NOT HIDDEN: two capabilities sharing an ``op_kind`` hold each
    other. That is the pause's long-disclosed coarseness -- **DO NOT FIX**, *"not clearable within
    the principle"*. Pinned by ``test_an_ATTRIBUTED_marker_STILL_contributes_to_the_coarse_union``.

    ``holds.scoped`` is still PARSED -- the loader's fail-closed shape checks depend on reading each
    marker's declared id -- but it is **NOT AUTHORIZING**, and nothing here reads it. The union view
    is computed from the object's own fields, so it cannot disagree with what was loaded.
    """
    if op_kind in holds.all_op_kinds or op_kind in ledger_kinds:
        return CONDITION_OP_KIND_PAUSED
    return None


def _ledger_held_op_kinds(project_root: Optional[str]) -> frozenset:
    """The COARSE union from the hold ledger, or an empty set when it is not established.

    ★ WHY THIS IS UNIONED WITH THE MARKERS RATHER THAN REPLACING THEM. The ledger is becoming the
    one authority for what holds a capability, because a marker's owner is not a marker's CAUSE
    and nothing could join the two. During that migration BOTH exist, and the only safe
    composition is the UNION: a hold recorded in either place holds. Reading the ledger ALONE
    while markers still carry holds would let a ledger that is merely incomplete SHRINK the
    refusal set -- fail-open at a write-authorizing surface, which is the same
    stale-cache-shrinks-safety shape that killed two designs in this cut.

    So this can only ever ADD refusals, never remove one. For every project that has no ledger --
    which is every project today -- it contributes nothing and the marker behaviour is unchanged.

    ATTRIBUTION-FREE by construction: it calls ``union_op_kinds``, whose signature takes no
    capability and whose result carries none. The attributed question lives in a different
    function of that module and the ordinary path cannot reach it from here.

    A ledger that cannot be TRUSTED contributes nothing rather than refusing everything, and that
    is deliberate at this stage: the ledger is not yet the authority, so a broken one must not
    brick a project whose real holds are still in its markers. It becomes a refusal when the
    ledger becomes the authority, and not before.

    ★ THERE ARE THREE ROUTES TO AN EMPTY SET AND ALL THREE ARE NOW DECLARED. An earlier form
    declared only the first and left the other two inside one bare ``except Exception``, so a
    project that simply has no ledger module was indistinguishable both from a real fault and from
    "nothing is holding anything". Two of the three were invisible in the code and in this
    docstring, which is the part that mattered: the inversion below has to change each of them,
    and an undeclared route is one nobody remembers to invert.

      1. **NOT TRUSTWORTHY** -- absent, unreadable or malformed, per the four declared statuses.
      2. **NO LEDGER MODULE IN THIS PROJECT AT ALL** -- its emitted library predates the ledger, so
         the import fails. This is EXPECTED and legitimate rather than a fault: such a project's
         holds live in its markers, which the gate reads regardless. It is separated from route 3
         precisely so that a genuine fault stops hiding behind the ordinary case.
      3. **AN UNEXPECTED FAULT** -- anything else. Contributing nothing is the additive-stage
         answer, and the clause is now on its own line with its own name rather than sharing one
         with route 2.

    ALL THREE INVERT WHEN THE LEDGER BECOMES THE AUTHORITY, and they do not invert to the same
    thing: routes 1 and 3 become refusals, while route 2 -- a project that never had the module --
    is a version-skew condition that a refusal would brick, and needs its own answer rather than
    inheriting theirs.
    """
    if not project_root:
        return frozenset()
    try:
        from external_write import hold_ledger as _ledger
    except ImportError:
        return frozenset()          # route 2: this project predates the ledger
    try:
        view = _ledger.active_holds(project_root)
        if not view.trustworthy:
            return frozenset()      # route 1: absent / unreadable / malformed
        return _ledger.union_op_kinds(view)
    except Exception:
        return frozenset()          # route 3: an unexpected fault

def _load_capability_holds(paused_root: str) -> Optional["CapabilityHolds"]:
    """(F-55 B2; corrected by the xvendor Fix A stat-based check) Load the pause holds
    across every ``*.json`` marker file directly under ``paused_root``, KEEPING each
    marker's own ``canonical_id`` attribution instead of collapsing them.

    This used to return one flat ``frozenset`` union, which made a pause the OPERATION
    KIND's rather than the HELD CAPABILITY's: two capabilities may legitimately issue one
    op_kind, so pausing A denied it to B, and a release computed for A withdrew a denial B
    relied on. The markers already recorded ``canonical_id``; this function discarded it one
    line before the decision.

    EVERY fail-closed property below is unchanged. The ONLY change is that the accumulated
    value keeps its attribution.

    ★ WIDENED AGAIN, AND THE SAME SENTENCE APPLIES: every fail-closed property below is
    unchanged, and the only change is that the accumulated value ALSO keeps each attributed
    marker's own parsed object (``CapabilityHolds.marker_state``). Nothing in this gate's
    decision reads it. It exists so a hold's CAUSE CLASS can be established from the marker's
    own typed provenance rather than from a queue lookup on the marker's declared OWNER --
    ``hold_ledger``'s own founding sentence says "owner is not cause", and both of its ledger
    writers contradicted it.

    THIS IS A WIDENING OF THE ONE LOADER AND NOT A SECOND PARSER, deliberately. The provenance
    comes from the SAME pass, the SAME ``json.load``, and behind the SAME refusals -- including
    the corroborated-only rule, so a marker whose declared id disagrees with its filename
    refuses the whole directory instead of supplying provenance for a capability it was not
    written about. A caller reading one marker directly would bypass both that rule and the
    refusals, which is precisely the second-answer shape this loader exists to prevent.

    Returns:
      * an EMPTY ``CapabilityHolds`` when ``paused_root`` is genuinely ABSENT
        (``os.stat`` raises ``FileNotFoundError``), or exists as a directory
        but contains no ``*.json`` files at all. No new denial: byte-identical
        to the prior (pre-F-55-B2) behavior.
      * a ``CapabilityHolds`` carrying the per-capability holds and the unattributed
        union when every marker present parses cleanly.
      * ``None`` -- the FAIL-CLOSED signal -- when ``paused_root`` EXISTS but
        is INACCESSIBLE (``os.stat`` raises any ``OSError`` other than
        ``FileNotFoundError`` -- e.g. permission-denied), when a NON-DIRECTORY
        sits at that path, when the directory EXISTS but cannot be listed
        (e.g. a permission-denied ``os.listdir`` failure), or when ANY
        ``*.json`` file in the directory is unreadable, is not valid JSON, is
        not a JSON object, or carries a ``paused_op_kinds`` value that is not
        a list of strings. A missing ``paused_op_kinds`` KEY (e.g. an existing
        B1 ``entrypoint_paused`` state file, which never carries this field)
        is NOT malformed -- it contributes the empty list, same as an absent
        key entirely. The caller MUST treat ``None`` as "the true paused set
        cannot be computed" and refuse the write in front of it: an
        inaccessible/corrupt/unlistable marker directory could be hiding a
        real pause for exactly the op_kind about to run, so ONE unreadable
        marker -- or an inaccessible/non-directory/unlistable path -- anywhere
        in this check is enough to refuse EVERY write reaching it (never just
        the op_kind the corrupt file happens to name) -- matching this
        module's "every branch defaults to refuse" posture. An
        existing-but-INACCESSIBLE or existing-but-UNLISTABLE path is
        unreadable markers, not an absent directory: it must NOT be conflated
        with the genuinely-absent case above, which is the only one that is
        safe to permit through.

    Fix A (xvendor trust-surface finding): the prior implementation used
    ``os.path.isdir(paused_root)`` to decide "absent vs. present", but
    ``os.path.isdir`` INTERNALLY SWALLOWS ``PermissionError``/``OSError`` and
    returns ``False`` on any stat failure -- so an EXISTING-but-UNREADABLE
    marker directory (a marker naming the op_kind about to run could be
    hiding inside it) was indistinguishable from a genuinely-absent one and
    fell through to the permissive "absent" branch: a fail-OPEN hole. This
    stat-based check distinguishes the two: ``FileNotFoundError`` from
    ``os.stat`` is the ONLY genuinely-absent signal; every other ``OSError``
    (including a swallowed-by-isdir permission failure) and every
    non-directory result at that path fail closed (``None``).
    """
    # These checks are DELIBERATELY split into separate try/except blocks (not
    # one try wrapping everything): a `FileNotFoundError` from `os.stat` means
    # the path genuinely isn't there (safe to permit through as "absent"),
    # but ANY OTHER `OSError` from `stat` (e.g. permission-denied -- which
    # `os.path.isdir` would have swallowed into a bare `False`), a
    # non-directory at that path, or a `listdir` that then raises `OSError`,
    # is an EXISTING, UNREADABLE/WRONG-SHAPE marker set -- that must fail
    # closed (`None`), never be conflated with the absent case.
    #: The genuinely-absent answer, in the new shape. THIS RETURN WAS MISSED on the first
    #: pass of the attribution change -- the accumulator and the docstring moved and this
    #: branch did not, so an absent marker directory returned a bare `frozenset()` into a
    #: caller that then read `.unattributed` off it. Caught by the suite (371 errors of one
    #: kind), and recorded because "I changed the description and one branch" is the shape.
    _EMPTY = CapabilityHolds(scoped={}, unattributed=frozenset(), marker_state={})
    try:
        st = os.stat(paused_root)
    except FileNotFoundError:
        return _EMPTY
    except OSError:
        # Exists but could not be stat'd (e.g. permission-denied) -- fail
        # closed. This is exactly the case `os.path.isdir` used to swallow.
        return None
    if not _stat.S_ISDIR(st.st_mode):
        # A non-directory sits at this path -- something is wrong; never
        # treat it like "absent".
        return None
    try:
        names = sorted(n for n in os.listdir(paused_root) if n.endswith(".json"))
    except OSError:
        # The directory EXISTS but could not be listed -- unreadable markers,
        # not an absent directory. Fail closed: a marker naming the op_kind
        # about to run could be hiding behind this listing failure.
        return None

    scoped: Dict[str, set] = {}
    unattributed: set = set()
    #: Each attributed marker's own parsed object. Accumulated in the SAME pass, from the SAME
    #: parse, behind the SAME fail-closed checks -- never a second read of the directory. A
    #: second parse would be a second answer to what a marker says, which is the property this
    #: loader's own docstring exists to guarantee.
    marker_state: Dict[str, Dict[str, Any]] = {}
    for name in names:
        path = os.path.join(paused_root, name)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        kinds = data.get("paused_op_kinds", [])
        if kinds is None:
            kinds = []
        if not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
            return None
        # A marker's OWN declared identity, or nothing. `_is_capability_identity` is the same
        # validity test the join and the absent-identity refusal use, so the three can never
        # disagree about what counts as declared. A non-string, blank or absent value is NOT
        # malformed -- markers written before this shape existed simply carry no attribution,
        # and they keep their old project-wide reach rather than being narrowed by a guess.
        owner = data.get("canonical_id")
        if _is_capability_identity(owner):
            # CORROBORATED, never inferred. The filename is NOT the identity -- deriving one
            # from a stem is the incidental-structure family this package spent five cuts
            # removing. It is a CHECK on the declared one: the sanctioned writer names every
            # marker `<canonical_id>.json`, so a declared id that disagrees with its own
            # filename is a CORRUPT marker, not an attribution. Trusting the declaration
            # alone there would let a marker mis-stamped with some other capability's id
            # release the capability it was written to hold -- measured, by the shipped test
            # that stamps one marker with another capability's id. Corruption fails closed,
            # like every other malformed case in this loader.
            if owner != name[:-len(".json")]:
                return None
            scoped.setdefault(owner, set()).update(kinds)
            #: AFTER the corroboration check, never before. A marker whose declared id
            #: disagrees with its filename has already refused the whole directory above, so
            #: no mis-stamped marker can supply provenance for a capability it was not written
            #: about. This is also why the recorder must come through THIS loader rather than
            #: reading one marker directly -- a direct read has no corroboration rule.
            #:
            #: A SECOND MARKER FOR ONE CAPABILITY CANNOT ARISE: the sanctioned writer names
            #: every marker ``<canonical_id>.json`` and the corroboration check above enforces
            #: that, so ``owner`` is unique across this listing by construction. The plain
            #: assignment is therefore not silently dropping a rival marker's provenance.
            marker_state[owner] = data
        else:
            unattributed.update(kinds)
    return CapabilityHolds(
        scoped={k: frozenset(v) for k, v in scoped.items()},
        unattributed=frozenset(unattributed),
        marker_state=marker_state)


# ---------------------------------------------------------------------------
# Blast-radius invocation ledger (deterministic counter, outside the LLM)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# THE WINDOW'S IDENTITY — one immutable scope, one derivation, one constructor
#
# A blast-radius window is identified by SIX values taken from the verified run
# envelope. The digest over them selects which ledger FILE holds the window's
# counts. Until this section existed, the ledger was handed only that digest: a
# LOCATOR, with nothing on the ledger side binding it to the six inputs it came
# from, and nothing on disk from which it could be recomputed. So a stored digest
# was trusted because it was stored, which is the one thing a derived identity is
# supposed to make unnecessary.
#
# WHY THE SCOPE LIVES IN THE PAYLOAD AS WELL. The run envelopes are not durable:
# the emitted gitignore excludes both `security/run_envelopes/` and
# `security/invocation_ledgers/`, nothing in either directory is tracked, and the
# operator is free to delete them. A ledger whose only route to its own identity
# is a foreign key into disposable state cannot answer who consumed what once that
# state is gone. Carrying the scope in the record makes the record answer for
# itself: it RE-DERIVES its own window id from its own contents.
#
# WHY THAT IS CONTROLLED REDUNDANCY AND NOT A SECOND AUTHORITY — four properties,
# and all four are load-bearing:
#
#   1. ONE constructor builds both representations from ONE `LedgerScope`, and
#      neither API accepts independently assembled identity fields. The ledger is
#      constructed FROM a scope, never from a bare window id; the envelope derives
#      its window id THROUGH its own scope. There is one derivation in the package
#      and both sides call it.
#   2. The scope is WRITE-ONCE — a frozen value, so nothing can edit an identity
#      after the record it identifies has been written.
#   3. PRESENCE PLUS DISAGREEMENT REFUSES GLOBALLY. When the reader has a scope to
#      corroborate against and the record's own scope differs from it, the whole
#      record is refused — never partially accepted, never reconciled.
#   4. When there is no scope to corroborate against, the outcome is a DERIVED
#      RUNTIME STATUS computed at read time and never persisted. Nothing writes
#      "this was verified" to disk, because nothing verified it.
#
# THE CONSUMPTION BOUND, which is the half most easily lost. A record that
# self-validates but has no corroborating scope is an ORPHAN. It may be consumed
# for MONOTONE SAFETY DECISIONS ONLY: this window has history, so do not tombstone
# it; raise a pause; report an orphaned run record. It must NEVER authorize a
# write, clear a pause, prove acceptance, or claim an external effect occurred.
# `ledger_state_may_authorize_write` below is that bound, expressed as a predicate
# rather than a sentence in a comment.
#
# THE BOUND IS DECLARED, NOT YET ENFORCING ANYTHING, and saying so is the honest
# statement of what exists today. The orphan status it refuses CANNOT ARISE on any
# current path into `reserve`: the one read path always supplies the scope it was
# constructed with, so every decode is either the sound absence or a corroborated
# record, and both are allowed. Measured, not assumed — a mutation disabling the
# predicate at either of its two call sites changes no outcome and no test.
#
# So what actually stops an orphan authorizing a write today is property 3 above:
# a record that cannot be tied to this window is refused globally by the decoder,
# and that refusal IS mutation-proven. The predicate is here for the reader that
# will ask the monotone question with no envelope in hand — attribution and health
# reporting — and it is written now, at the point of use, because a bound
# discovered later by a caller who did not know about it is how a consumption rule
# becomes a convention. It is NOT a fail-open in the meantime: the state it guards
# is unreachable, so the two call sites are unreachable-safe rather than permissive.
# ---------------------------------------------------------------------------

# The six inputs, in ONE place. The derivation, the scope value, the payload's
# scope block and every validation below read this tuple, so a seventh input
# cannot be added to one of them and missed by the others.
LEDGER_SCOPE_FIELDS: Tuple[str, ...] = (
    "run_id", "capability_id", "op_kind",
    "contract_hash", "implementation_hash", "reviewed_set_digest",
)


def derive_ledger_window_id(*, run_id: str, capability_id: str, op_kind: str,
                            contract_hash: str, implementation_hash: str,
                            reviewed_set_digest: str) -> str:
    """DERIVE the persistent blast-radius window id from the verified envelope
    identity. Never read from a mutable stored field — an envelope whose stored
    ``ledger_window_id`` disagrees with this is not spendable (I1).

    THE one derivation in this package. It lives here, in the module that owns
    the ledger, and ``run_envelope`` imports it rather than spelling it again:
    the record on disk and the envelope in memory must agree about what a window
    id IS, and two implementations of a digest are two things that can drift."""
    canon = json.dumps(
        {
            "run_id": run_id,
            "capability_id": capability_id,
            "op_kind": op_kind,
            "contract_hash": contract_hash,
            "implementation_hash": implementation_hash,
            "reviewed_set_digest": reviewed_set_digest,
        },
        sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(canon.encode()).hexdigest()


@dataclass(frozen=True)
class LedgerScope:
    """The immutable identity of ONE blast-radius window: all six inputs the
    window id is derived from, carried together as one value.

    WRITE-ONCE by construction — a frozen dataclass, so assigning to a field
    raises rather than editing an identity in place.

    VALIDATED AT CONSTRUCTION, never normalised. Every field must be a non-blank
    string; a blank or missing one refuses here rather than producing a digest
    over a partially-empty identity that would look like a perfectly good hash.
    Nothing is trimmed, folded or rewritten: the values go into the digest exactly
    as the envelope declared them, because a normalisation on one side of a
    comparison and not the other is how two spellings of one identity appear."""

    run_id: str
    capability_id: str
    op_kind: str
    contract_hash: str
    implementation_hash: str
    reviewed_set_digest: str

    def __post_init__(self) -> None:
        for field in LEDGER_SCOPE_FIELDS:
            value = getattr(self, field)
            if not _is_supplied_string(value):
                raise ValueError(
                    f"LedgerScope.{field} must be a non-blank string; a window "
                    f"identity with a missing part still hashes to a plausible "
                    f"digest, so it is refused at construction (got {value!r})")

    @property
    def window_id(self) -> str:
        """The derived window id. A property, not a stored field: there is no
        value here to tamper with and nothing to keep in step."""
        return derive_ledger_window_id(**{f: getattr(self, f)
                                          for f in LEDGER_SCOPE_FIELDS})

    def as_payload_scope(self) -> Dict[str, str]:
        """The LEDGER-side representation — the scope block a v2 record carries.
        Built here, from this scope, so the record's identity and the window it is
        filed under cannot come from two different places."""
        return {f: getattr(self, f) for f in LEDGER_SCOPE_FIELDS}

    def as_envelope_identity(self) -> Dict[str, str]:
        """The ENVELOPE-side representation, from the SAME scope as the ledger
        side above. Two representations, one constructor — which is the whole
        reason carrying the scope twice is redundancy rather than a second
        authority."""
        return {f: getattr(self, f) for f in LEDGER_SCOPE_FIELDS}

    @classmethod
    def from_payload_scope(cls, block: Any) -> "LedgerScope":
        """Rebuild a scope from a record's own scope block. Refuses on anything
        that is not exactly the six declared fields, each a non-blank string —
        an unknown extra field is refused too, because a record carrying a
        seventh identity component is not a record this code wrote."""
        if not isinstance(block, dict):
            raise ValueError("scope block is not a mapping")
        if set(block) != set(LEDGER_SCOPE_FIELDS):
            raise ValueError(
                "scope block must carry exactly the six declared identity "
                f"fields; got {sorted(block)!r}")
        return cls(**{f: block[f] for f in LEDGER_SCOPE_FIELDS})


# ---------------------------------------------------------------------------
# THE LEDGER RECORD'S SCHEMA, and the strict decoder that is the ONLY way in
# ---------------------------------------------------------------------------

# v1 — the legacy record: a schema tag, a stored window id, and a counts map. It
# carries NO scope, so it cannot re-derive its own identity. It is RECOGNISED here
# — never converted, never rewritten — and it is READ FOR ITS HISTORY: the decoder
# validates it and reports what it says was set aside, while still refusing to let
# it stand behind a write. See `_legacy_v1_refusal` for what that split means and
# why the history rides on the refusal rather than on a decoded state.
LEDGER_SCHEMA_V1 = "invocation_ledger-v1"

# THE KEY THE EARLIER FORMAT FILED A RUN'S WHOLE-RUN TOTAL UNDER, and its ONE
# spelling in this package.
#
# IT LIVES HERE NOW, and the move is the point rather than tidying. This is a field
# of the v1 LEDGER RECORD, and every other thing that describes that record —
# the schema tag above, every condition it can be wrong in, the decoder that reads
# it — is in this module. It used to be declared in `run_envelope`, which IMPORTS
# this module, so the one decoder could not have read it from there without
# inverting the dependency; a second literal spelled here instead would have been
# two spellings of a key that exists in operator data, which is precisely the
# defect this line of work removed from the ledger's own key. `run_envelope`
# imports the name from here, so the symbol it exported still resolves and there
# is still exactly one object.
#
# IT IS LOADED AGAIN, HERE. It had no production loader for as long as there was
# nothing to key: a current record holds ONE count named by the window's own scope.
# The earlier-format records did not go away when the format changed — every
# released copy of this library that a project has not upgraded past writes them,
# and they are what the decoder below reads for history.
AGGREGATE_LEDGER_KEY = "__run_envelope_aggregate__"
# v2 — the current record: ONE monotone `reserved_units` integer, plus the
# window's complete immutable scope, so the record re-derives its own window id
# from its own contents.
#
# WHY ONE INTEGER AND NOT A MAP. v1's map was keyed by
# f"{op.surface}::{op.op_kind}", and `op.surface` is a plain string on the
# operation, chosen by whatever built it — so the count a limit was enforced
# against was SELECTED BY THE CALLER, and an operation naming a different surface
# reserved against a fresh key whose consumed count was zero. That key is deleted
# rather than re-spelled: a correctly-spelled key would still be a second
# representation of an identity the window id already carries. What is left is one
# counter, and the limits it is checked against are named `Ceiling`s supplied by
# the one transition's caller.
#
# THE TAG IS NOT BUMPED, and the note that used to say it must be is corrected
# rather than deleted. That note was written for a change to a SHIPPED payload:
# the decoder accepts an unknown top-level field, so two shapes sharing one tag
# could both validate and the unknown-schema arm could not police the boundary.
# Measured before relying on it, with the population stated because a count whose
# population is not named is not a measurement: over ALL 17 released copies of
# this module and ALL 15 ledger records on the operator estate this was checked
# against, `invocation_ledger-v2` appears in ZERO — while `invocation_ledger-v1`
# appears in 13 of those 17 and in all 15 records. So no file in the wild is in
# the map-shaped v2 form and there is no boundary to police. Its consumption
# field is `reserved_units` and it never had another one in a shipped artifact. A
# change after this one ships DOES have to bump the tag.
LEDGER_SCHEMA_V2 = "invocation_ledger-v2"

# WHICH IMPLEMENTATION OF THE WINDOW A LEDGER IS, AS A DECLARED VALUE — never
# inferred from a class name or from a position in an inheritance chain. The two
# implementations answer differently and a caller that must know which it holds
# joins on this, not on `isinstance`.
#
#   DISK_AUTHORITATIVE — the count lives in one file per window, so a freshly
#     constructed instance re-reads the SAME accumulated count. A restart, a new
#     chunk or a regenerated loop cannot reset it.
#   PROCESS_LOCAL — the window is this instance's lifetime. Legitimate where the
#     window is MEANT to be one invocation (see `InvocationLedger`), and never on
#     an enforced live write, where it would make the limit restart every time.
#
# Silence is neither: a counter store that declares nothing is not treated as
# disk-authoritative, so a third implementation cannot acquire that standing by
# omission.
WINDOW_DURABILITY_DISK_AUTHORITATIVE = "disk_authoritative"
WINDOW_DURABILITY_PROCESS_LOCAL = "process_local"

# WHY THESE TOKENS ARE ONE-PER-CONDITION. `detail["gate"]` is a single literal
# shared by every refusal this module emits, so it has cardinality 1 over the
# whole refusal population and tells two refusals apart no better than prose. A
# token that covered a FAMILY of conditions would reintroduce exactly that
# problem one level down. So there is one per condition, and a test that means to
# pin a single condition can.
LEDGER_REFUSAL_INACCESSIBLE = "ledger_file_inaccessible"
LEDGER_REFUSAL_UNPARSEABLE = "ledger_file_unparseable"
LEDGER_REFUSAL_NOT_A_MAPPING = "ledger_document_not_a_mapping"
LEDGER_REFUSAL_SCHEMA_ABSENT = "ledger_schema_absent"
LEDGER_REFUSAL_SCHEMA_LEGACY_V1 = "ledger_schema_legacy_v1"
LEDGER_REFUSAL_SCHEMA_UNKNOWN = "ledger_schema_unknown"
LEDGER_REFUSAL_WINDOW_ID_ABSENT = "ledger_window_id_absent"
LEDGER_REFUSAL_SCOPE_ABSENT = "ledger_scope_absent"
LEDGER_REFUSAL_SCOPE_MALFORMED = "ledger_scope_malformed"
LEDGER_REFUSAL_SCOPE_DOES_NOT_DERIVE_ITS_WINDOW_ID = (
    "ledger_scope_does_not_derive_its_window_id")
LEDGER_REFUSAL_SCOPE_DISAGREES_WITH_EXPECTED = (
    "ledger_scope_disagrees_with_expected")
# THE CONSUMPTION FIELD'S THREE CONDITIONS. There were five while the payload
# held a MAP: absent, not-a-mapping, a key that is not a string, a value that is
# not an int, and a negative value. Two of those were about the map's SHAPE, and
# one of them — a key that is not a string — was unreachable from a file at all,
# because a JSON object's keys are always strings. With one integer there is no
# map, so those two conditions describe a state that cannot exist and are DELETED
# rather than kept as inert weight. The three that remain are the three a single
# integer can actually be wrong in.
LEDGER_REFUSAL_RESERVED_UNITS_ABSENT = "ledger_reserved_units_absent"
LEDGER_REFUSAL_RESERVED_UNITS_NOT_AN_INT = "ledger_reserved_units_not_an_int"
LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE = "ledger_reserved_units_negative"

# THE EARLIER FORMAT'S OWN CONDITIONS. One token per condition here too, and for
# the same reason one level down: a single "the earlier-format record is damaged"
# token would be a FAMILY token, and a family token discriminates no better than
# the one gate literal every refusal already shares. Twelve conditions, twelve
# tokens, each produced by an input that differs from a sound record in exactly one
# respect.
#
# THEY ARE SEPARATE FROM THEIR CURRENT-FORMAT SIBLINGS ON PURPOSE, and the reason
# is the repair rather than tidiness. The current format's missing-window-id
# condition is cleared by restoring the file from a backup; the earlier format's is
# NOT, because a restored copy is still in the earlier format and blocks again the
# moment it is read. Sharing one token would hand half of these an exit that does
# not open.
LEDGER_REFUSAL_LEGACY_WINDOW_ID_ABSENT = "ledger_legacy_window_id_absent"
LEDGER_REFUSAL_LEGACY_WINDOW_ID_DISAGREES_WITH_EXPECTED = (
    "ledger_legacy_window_id_disagrees_with_expected")
LEDGER_REFUSAL_LEGACY_COUNTS_ABSENT = "ledger_legacy_counts_absent"
LEDGER_REFUSAL_LEGACY_COUNTS_NOT_A_MAPPING = "ledger_legacy_counts_not_a_mapping"
LEDGER_REFUSAL_LEGACY_AGGREGATE_ABSENT = "ledger_legacy_aggregate_absent"
LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT = "ledger_legacy_aggregate_not_an_int"
LEDGER_REFUSAL_LEGACY_AGGREGATE_NEGATIVE = "ledger_legacy_aggregate_negative"
LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED = "ledger_legacy_entry_unrecognised"
LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN = (
    "ledger_legacy_entries_without_a_verified_run")
LEDGER_REFUSAL_LEGACY_ENTRY_NOT_AN_INT = "ledger_legacy_entry_not_an_int"
LEDGER_REFUSAL_LEGACY_ENTRY_NEGATIVE = "ledger_legacy_entry_negative"
LEDGER_REFUSAL_LEGACY_ENTRIES_EXCEED_AGGREGATE = (
    "ledger_legacy_entries_exceed_aggregate")

# The DERIVED read-time statuses. None of these is ever written to disk: a
# persisted "verification occurred" is an assertion no reader can check, so the
# status is recomputed on every read from what the reader could actually see.
#
#   ABSENT_FILE — nothing was ever consumed in this window. The ONE absence that
#     is sound, and it is sound because an absent file is positive evidence that
#     no reservation was ever committed. It is emphatically not the same as a file
#     that exists and cannot be read.
#   ENVELOPE_CORROBORATED — the record's own scope was compared, field by field,
#     against a scope the reader obtained independently, and they agree.
#   SELF_CONSISTENT_ENVELOPE_ABSENT — the record re-derives its own window id, but
#     there was no independent scope to corroborate it against. An ORPHAN: good
#     enough for a monotone safety decision, never good enough to authorize a
#     write. See `ledger_state_may_authorize_write`.
#
# COMPARE THESE BY EQUALITY, NEVER BY SUBSTRING. `CONDITION_LEDGER_ABSENT` below
# is a proper PREFIX of the first one here, so an `in` test against either would
# silently match the other. No consumer does that today and none should start:
# these are typed tokens, and the whole reason they exist is that prose matching
# cannot tell two outcomes apart.
LEDGER_STATUS_ABSENT_FILE = "ledger_absent_nothing_consumed"
LEDGER_STATUS_ENVELOPE_CORROBORATED = "ledger_scope_corroborated_by_envelope"
LEDGER_STATUS_SELF_CONSISTENT_ENVELOPE_ABSENT = (
    "ledger_scope_self_consistent_envelope_absent")

# HOW MUCH AN EARLIER-FORMAT RECORD'S IDENTITY IS WORTH TO A READER, and these are
# deliberately NOT members of the status family above. Those three are statuses of
# a DECODED STATE; an earlier-format record never produces one, so it never carries
# one of them and can never be forgotten out of the write-authorizing allowlist.
# These two say something weaker and different: what the reader was able to
# establish about WHOSE record it is.
#
#   RECOMPUTED — the reader derived a window id from a verified run's six inputs
#     and the record's stored id equalled it. The record did not show this; the
#     READER did, from a source the record could not reach. It is the only identity
#     evidence the earlier format admits, because that format carries no
#     description of its run for the record to re-derive its own id from.
#   UNESTABLISHED — there was no verified run to derive anything from, so nobody
#     established whose record this is. NOT a weaker corroboration: no
#     corroboration. The file's NAME is not evidence either — the name and the
#     stored id were written by the same act, so they agree by construction and a
#     filename is a locator, never an identity.
LEDGER_LEGACY_IDENTITY_RECOMPUTED = "ledger_legacy_window_id_matches_recomputation"
LEDGER_LEGACY_IDENTITY_UNESTABLISHED = "ledger_legacy_identity_unestablished"


# ---------------------------------------------------------------------------
# THE REPAIR, CHOSEN BY CONDITION — because ONE repair for all of them is not
# true, and a blocking condition whose named repair does not clear it is a state
# the operator cannot leave.
#
# Two conditions need their own instruction, and the reason is measurable rather
# than stylistic:
#
#   * THE RECORD OR ITS FOLDER CANNOT BE OPENED. A fresh approval does NOT clear
#     this, because a fresh approval derives a new window, and the new window's
#     file goes in the same folder. Restoring from a backup does not clear it
#     either. What clears it is the folder's and the file's permissions.
#   * THE RECORD IS IN THE EARLIER FORMAT. Restoring it from a backup does NOT
#     clear this, because a restored copy is in the same earlier format. What
#     clears it is a fresh approval, whose new run keeps its own record in the
#     format this version writes.
#
#   * THE RECORD IS IN THE EARLIER FORMAT AND NOTHING IN IT COULD BE READ AS A
#     COUNT OF WHAT THIS RUN USED. A fresh approval clears it, exactly as above —
#     but the sound earlier-format sentence's closing promise ("leave it where it
#     is: it is the record of what happened") is FALSE here. A record that yields
#     no usable count is not a record of what happened, and telling an operator it
#     is would be an untrue claim about their own audit evidence. Restoring from a
#     backup does not clear it either: a restored copy is in the same earlier
#     format and blocks again on the next read, one condition over.
#
#     THE CLASS IS NOT "THE NUMBERS ARE UNREADABLE", AND ITS SENTENCE USED TO SAY
#     IT WAS. Measured against the twelve conditions this one sentence is chosen
#     for: on several of them the numbers read perfectly and what fails is
#     something else — they belong to another run, they contradict the total the
#     record also holds, or there is no verified run to establish what they cover.
#     For those the old clause was simply untrue, and the honest thing they all
#     share is that nothing in the record can be read as a count of what THIS run
#     used.
#
# Every other condition is a corrupted or foreign payload in a folder that works,
# and there BOTH repairs genuinely clear it.
#
# ONE implementation, and TODAY IT HAS EXACTLY ONE CALLER: the gate's sentence
# for a record that yielded no trustworthy count. It is written as the single
# owner of this choice rather than as a helper two callers share, and the
# difference matters to whoever adds the second one — a repair chosen at a new
# call site instead of here is a second answer to "what clears this condition",
# which is the shape this module's repeat defects take.
#
# IT USED TO SAY "this gate's AND THE RUN PATH'S", and that was measured false:
# by an AST count of load sites over both trees this function has ONE production
# caller, and the run path has none. The run path had its own hand-mirrored copy
# of these sentences until the two refusals were collapsed into one, and the
# claim of a redundancy that no longer existed outlived the redundancy.

# DECLARED, NEVER DERIVED FROM THE TOKENS' SPELLING. Matching a name prefix would
# be identity inferred from incidental structure — a token renamed for readability
# would silently fall through to a repair that cannot clear it. Membership is
# stated, and the coverage test partitions every declared condition by name, so a
# condition added later lands in the general class and FAILS that test rather than
# quietly inheriting someone else's exit.
_LEGACY_UNREADABLE_CONDITIONS = frozenset({
    LEDGER_REFUSAL_LEGACY_WINDOW_ID_ABSENT,
    LEDGER_REFUSAL_LEGACY_WINDOW_ID_DISAGREES_WITH_EXPECTED,
    LEDGER_REFUSAL_LEGACY_COUNTS_ABSENT,
    LEDGER_REFUSAL_LEGACY_COUNTS_NOT_A_MAPPING,
    LEDGER_REFUSAL_LEGACY_AGGREGATE_ABSENT,
    LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT,
    LEDGER_REFUSAL_LEGACY_AGGREGATE_NEGATIVE,
    LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED,
    LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN,
    LEDGER_REFUSAL_LEGACY_ENTRY_NOT_AN_INT,
    LEDGER_REFUSAL_LEGACY_ENTRY_NEGATIVE,
    LEDGER_REFUSAL_LEGACY_ENTRIES_EXCEED_AGGREGATE,
})


def ledger_repair_instruction(condition: str) -> str:
    """The repair sentence for ``condition``: the one an operator can actually
    perform to clear THIS block. Never a blanket instruction that is true for
    most conditions and false for the rest."""
    if condition == LEDGER_REFUSAL_INACCESSIBLE:
        return (
            "Fix step: this file, or the folder it sits in, could not be opened. "
            "Check that you can read and write that folder and that file, then "
            "run again. Getting a fresh approval will not clear this on its own, "
            "because the new record would be written into the same folder.")
    if condition == LEDGER_REFUSAL_SCHEMA_LEGACY_V1:
        return (
            "Fix step: get a fresh approval and run again — that starts a new "
            "run, which keeps its own new record in the format this version "
            "writes. Restoring this file from a backup will not clear it, "
            "because a restored copy is in the same earlier format. Leave this "
            "file where it is: it is the record of what happened.")
    if condition in _LEGACY_UNREADABLE_CONDITIONS:
        return (
            "Fix step: get a fresh approval and run again — that starts a new "
            "run, which keeps its own new record in the format this version "
            "writes. Restoring this file from a backup will not clear it, "
            "because a restored copy is in the same earlier format. Keep this "
            "file rather than deleting it — nothing in it could be read as a "
            "count of what this run used, so it does not show what was used, "
            "but it is still the only trace that this run happened.")
    return (
        "Fix step: restore that file from a backup if you have one — knowing "
        "that an older copy holds an older count, so it can give back allowance "
        "this run has already used. If you do "
        "not have a backup, do NOT delete it — get a fresh approval and run "
        "again instead: a new approval starts a new run with its own new record, "
        "and the unreadable one stays on disk as evidence of what happened.")


@dataclass(frozen=True)
class LegacyLedgerHistory:
    """WHAT AN EARLIER-FORMAT RECORD SAYS HAPPENED — and nothing more than that.

    Two fields, and the important thing about this value is what it does NOT
    carry. There is no action name and no outside-system name on it, because the
    earlier format's per-entry key is the ONE thing about the record that is not
    trusted enough to select one: a malformed record may expose no usable key at
    all, and a record that cannot be tied to a verified run cannot vouch for the
    key it does expose. A reader that wants to BLOCK on this record therefore has
    nothing narrower than the project to block — which is the correct answer, and
    it is enforced by having nothing here to be narrow with rather than by a
    sentence asking a caller not to.

    ``reserved_units`` is the run's WHOLE-RUN total, never the sum of the
    per-entry numbers. The total is set aside FIRST on every sanctioned operation,
    so it is the conservative reading; the per-entry numbers are ambiguous — one
    total with two entries adding to it fits at least two different histories and
    the record carries nothing to tell them apart. They are validated (a record
    whose entries exceed its own total disagrees with itself and is refused) and
    then discarded.

    RESERVED, NOT APPLIED. The total counts what was set aside; a refusal after a
    reservation leaves the reservation standing. Any sentence built from this must
    say set aside, never applied — the second is a claim about an outside system
    that this number cannot support."""
    reserved_units: int
    identity_status: str


@dataclass(frozen=True)
class LedgerRefusal:
    """WHY a ledger record was refused: the one condition, a sentence an operator
    can act on, and the path the sentence is about.

    ``legacy_history`` is set on exactly ONE arm — an earlier-format record that
    read cleanly — and is None on every other refusal in this module, including
    every other earlier-format condition. That is what makes "this record says N"
    and "this record says nothing anyone can use" different findings rather than
    one finding with a default number attached. It rides on the REFUSAL rather
    than on a decoded state on purpose: a decoded state is what the reserve path
    spends from, and an earlier-format record must never be spendable, so it never
    becomes one. Read it for history — has this window run, how much was set
    aside, is there anything here to preserve — never as authority for a write.

    ★ ``legacy_history`` HAS ITS PRODUCTION READER, AND WHAT THAT READER TAKES FROM
    IT IS ``identity_status``. The capability's own run-history report — the reader
    that asks whether a capability has ever run, holding no run of its own —
    consumes it, and must, because a sound earlier-format record refuses under the
    SAME condition whether or not a run was supplied to recompute its identity
    against. The condition cannot tell a recognised record from an unrecognised
    one; the identity verdict can, and nothing else here can. The other reader this
    was populated for — the pre-apply upgrade fence, which has to tell an
    unfinished earlier-format window from a finished one before the newer library
    lands — keys on the decoder's condition and does not read this field. It is
    populated here, once, rather than on demand: a decoder that returned the
    history only when someone asked for it would be a second implementation of this
    parse.

    NO COUNT OF READERS IS STATED HERE, ON PURPOSE. This paragraph used to assert
    that nothing in production read the field — zero load sites across both trees
    by an AST count. That was true when it was written and false one change later,
    and nothing failed when it went stale, because a sentence is not a test. Name
    the reader, which stays where it is; do not name a number, which does not.

    NOTHING MAY READ IT AS AUTHORITY FOR A WRITE. It reports what an
    earlier-format record SAYS was set aside; it is not a count a limit may be
    checked against, and it never becomes one, because the value it rides on is a
    refusal and the reserve path spends only from a decoded state. A reader that
    used this number to permit is killed by the gate test that drives a sound
    earlier-format record through the real gate and requires a refusal."""
    condition: str
    reason: str
    path: str = ""
    legacy_history: Optional[LegacyLedgerHistory] = None


@dataclass(frozen=True)
class LedgerState:
    """A ledger record that PASSED every check, and nothing else ever reaches a
    caller. ``verification_status`` is derived at read time (see the status
    constants above) and is never a stored field. ``schema`` and ``scope`` are
    None for the absent-file case, because there was no record to read a schema or
    a scope from — stamping a schema onto that state would assert something no
    file said."""
    schema: Optional[str]
    reserved_units: int
    scope: Optional[LedgerScope]
    verification_status: str


# Exactly one of `state` / `refusal` is set, and `decoded` says which. A
# namedtuple rather than an Optional the caller might read through: a decode that
# refused has no SPENDABLE count, and `state.reserved_units` on a refusal must not
# be reachable as a zero — a zero is the fail-open this whole section exists to
# remove.
#
# ONE REFUSAL ARM CARRIES A COUNT ANYWAY, and the distinction is the whole reason
# it sits there rather than on a state. An earlier-format record that read cleanly
# refuses — it can never be spent — while still reporting what it says was set
# aside, on `refusal.legacy_history`. Nothing on the reserve path reads that field,
# and nothing may: the count a limit is checked against comes from `state`, and an
# earlier-format record never produces one.
LedgerDecode = namedtuple("LedgerDecode", ["decoded", "state", "refusal"])


# WHICH read-time statuses may stand behind a write, as an explicit POSITIVE
# allowlist rather than a list of exclusions — so a status added later does not
# acquire write authority by being forgotten. Silence refuses.
#
#   ABSENT_FILE authorizes because it is positive evidence that nothing was
#     consumed: no reservation was ever committed in this window.
#   ENVELOPE_CORROBORATED authorizes because the record's own identity was checked
#     against one the reader obtained independently.
#
# SELF_CONSISTENT_ENVELOPE_ABSENT is deliberately absent from this set.
_WRITE_AUTHORIZING_LEDGER_STATUSES = frozenset({
    LEDGER_STATUS_ABSENT_FILE,
    LEDGER_STATUS_ENVELOPE_CORROBORATED,
})


def ledger_state_may_authorize_write(state: LedgerState) -> bool:
    """THE CONSUMPTION BOUND, as a predicate rather than a paragraph.

    An ORPHAN — a record that re-derives its own window id but had nothing to
    corroborate it against — is False here. It remains admissible evidence that
    this window HAS history (so: do not tombstone it, raise a pause, report an
    orphaned run record) and is inadmissible as authority for a write, for
    clearing a pause, for proving acceptance, or for claiming that an external
    effect occurred.

    CALLED BY THE RESERVE PATH BELOW, AND INERT THERE — stated plainly because
    "consulted by the reserve path" reads as "enforced on the reserve path" and it
    is not. That path always holds the scope its ledger was built from, so the
    orphan status never arises on it and this predicate never changes an outcome
    there.

    THE READER THIS ONCE NAMED AS ITS FUTURE CONSUMER WAS BUILT, AND IT DECLINED.
    That reader is the capability's own run-history report — the one that asks the
    monotone question with no envelope in hand — and the reason it does not call
    this is measured rather than argued: every state that reader can obtain answers
    this predicate False, because the corroborated status requires an independently
    held scope which that reader never supplies. So gating attribution on this
    predicate there is behaviourally indistinguishable from never reading the
    record's own declared identity at all — the consuming variant was built, and its
    failure set is identical to the variant that deletes that read outright. It
    would also make the tombstone-eligible verdict unreachable on any project that
    has ever written a record, which is a state with no operator repair.

    SO WHAT THIS IS, STATED RATHER THAN IMPLIED: a DECLARED bound at the point of
    use with no assigned consumer. It is kept because it is the only positive
    statement of which read-time statuses may stand behind a write, in a module
    whose whole design is that silence refuses, and because a status added later
    must not acquire write authority by being forgotten. It is not a zero-caller
    mechanism — both sites below are real calls on the enforced path — and it
    enforces nothing today. What enforces "an orphan may not authorize a write"
    today is the decoder's global refusal of a record that cannot be tied to the
    window being checked."""
    return state.verification_status in _WRITE_AUTHORIZING_LEDGER_STATUSES


def encode_ledger_document(scope: LedgerScope,
                           reserved_units: int) -> Dict[str, Any]:
    """Build the record. The window id and the scope block both come from the
    SAME `LedgerScope`, which is what makes the redundancy checkable rather than
    two independent claims — and it is why this function takes a scope and not a
    window id plus some fields.

    `reserved_units` is ONE monotone integer and there is no key to file it
    under: the window this record belongs to is named once, by the scope, and a
    second name for the same thing is what this merge removed."""
    if isinstance(reserved_units, bool) or not isinstance(reserved_units, int):
        raise TypeError(
            "a blast-radius record holds one whole-number reserved-unit count "
            f"(got {type(reserved_units).__name__})")
    if reserved_units < 0:
        raise ValueError(
            "a blast-radius record's reserved-unit count is monotone and never "
            f"negative (got {reserved_units})")
    return {
        "schema": LEDGER_SCHEMA_V2,
        "ledger_window_id": scope.window_id,
        "scope": scope.as_payload_scope(),
        "reserved_units": reserved_units,
    }


def _ledger_refuse(condition: str, reason: str, path: str) -> LedgerDecode:
    return LedgerDecode(False, None, LedgerRefusal(condition, reason, path))


def _legacy_v1_refusal(document: Dict[str, Any], *,
                       expected_scope: Optional[LedgerScope],
                       path: str) -> LedgerRefusal:
    """READ AN EARLIER-FORMAT RECORD FOR ITS HISTORY, AND REFUSE IT EITHER WAY.

    THE RETURN TYPE IS THE DESIGN. Every arm returns a refusal, so an earlier-format
    record can never become a `LedgerState` and there is no path from one to a count
    the reserve could spend. That property is structural rather than a status left
    out of an allowlist: there is no status to leave out. What varies is WHICH
    refusal, and whether the record was intact enough to report what it says.

    WHY IT IS READ AT ALL, when the answer is a refusal either way. The refusal it
    produces is now chosen by what the record actually contains, and the two answers
    do not share an exit: a record that read cleanly is the operator's own audit
    evidence and they are told to leave it alone, while a record that yields no
    count of what this run used is not evidence of what happened and must not be
    described as though it were — whether that is because its numbers could not be
    read, because they cover something else, or because they disagree with the
    total the record also holds. The history it reports is also the only thing a
    reader with no envelope in hand — attribution, health reporting, an upgrade
    deciding whether a window is still open — could ever learn from these files,
    and there are records like this in every project that has not upgraded past
    the format.

    EXACT EXPECTED-SUFFIX MATCHING, NEVER A SPLIT. An entry's key is compared
    against "::" + the verified run's own action, whole. The action has no character
    validation anywhere — the contract registry documents itself as a plain,
    unvalidated registration — so an outside-system name containing the separator
    and an ACTION containing the separator serialize to the SAME key, and each of
    the two obvious splitters rejects one of those two records as foreign. A record
    wrongly called foreign here is a record whose already-spent units stop being
    visible, which is the fail-open direction.

    ANY UNRECOGNISED ENTRY REFUSES THE WHOLE RECORD. Summing only the entries that
    ARE recognised is unsafe in both directions at once: it over-counts a record
    whose entries were duplicated by a partial conversion, and under-counts one
    whose unknown entry was real consumption. The file carries no provenance to tell
    those apart, so neither reading may be picked.

    WITH NO VERIFIED RUN THERE IS NOTHING TO RECOGNISE AN ENTRY AGAINST, so a record
    holding any entry refuses. Guessing which action an entry covers would be
    inferring an identity from the very artifact whose trustworthiness is in
    question. A record holding only the whole-run total is unaffected: it has no
    entry to recognise, which is the ordinary shape for an ungated action and for a
    real first run."""
    stored_window_id = document.get("ledger_window_id")
    if not _is_supplied_string(stored_window_id):
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_WINDOW_ID_ABSENT,
            "the blast-radius record is in the earlier format and does not say "
            "which run it belongs to, so nothing it holds can be tied to a run "
            "at all.", path)
    # THE ONLY IDENTITY EVIDENCE THE EARLIER FORMAT ADMITS. The reader derived a
    # window id from a verified run's own inputs; this compares that against what
    # the record stores. It is a real join — the two values come from different
    # places — and it is emphatically not the filename check, which compares two
    # values written by the same act and establishes only which file to open.
    if (expected_scope is not None
            and stored_window_id != expected_scope.window_id):
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_WINDOW_ID_DISAGREES_WITH_EXPECTED,
            "the blast-radius record is in the earlier format and belongs to a "
            "different run than the one being checked, so its numbers are not "
            "this run's numbers.", path)

    if "counts" not in document:
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_COUNTS_ABSENT,
            "the blast-radius record is in the earlier format but is missing the "
            "section that held its numbers, so how much was set aside cannot be "
            "read from it.", path)
    entries = document.get("counts")
    if not isinstance(entries, dict):
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_COUNTS_NOT_A_MAPPING,
            "the blast-radius record is in the earlier format and the section "
            "that should hold its numbers is not in the shape that format uses, "
            "so nothing can be read from it.", path)

    if AGGREGATE_LEDGER_KEY not in entries:
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_AGGREGATE_ABSENT,
            "the blast-radius record is in the earlier format and is missing the "
            "whole-run total that format keeps, so there is no total to read.",
            path)
    total = entries[AGGREGATE_LEDGER_KEY]
    # Same two traps as the current format's one count, for the same two reasons:
    # a fractional value reads as a smaller whole number once truncated, and a
    # boolean is an integer in this language.
    if isinstance(total, bool) or not isinstance(total, int):
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT,
            "the blast-radius record is in the earlier format and its whole-run "
            "total is not a whole number, so how much was set aside cannot be "
            "read.", path)
    if total < 0:
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_AGGREGATE_NEGATIVE,
            "the blast-radius record is in the earlier format and its whole-run "
            "total is negative, which would make a limit larger rather than "
            "smaller.", path)

    expected_suffix = ("::" + expected_scope.op_kind
                       if expected_scope is not None else None)
    entry_total = 0
    for key, value in entries.items():
        if key == AGGREGATE_LEDGER_KEY:
            continue
        if expected_suffix is None:
            # ★ DECLARED, AND UNREACHABLE FROM THE ENFORCED PATH — this is the one
            # condition of the twelve that a write can never produce. The gate
            # reaches this decoder only through the persistent ledger, whose
            # constructor takes a scope and rejects anything else, so a verified run
            # is always supplied there and this arm cannot fire on a write. It
            # exists for the readers that hold no run at all — the upgrade fence and
            # the capability's run-history report — and BOTH OF THOSE NOW EXIST AND
            # BOTH REACH IT: on a real operator estate it is the answer for 13 of
            # the 15 records once their run records are gone, and the run-history
            # report meets it on that estate today while walking every record
            # against every run. Reached in practice, not a hypothetical. Written
            # at the point of use, and counted honestly: the decoder's matrix
            # covers thirteen conditions and the gate's leak scan twelve, and the
            # difference is exactly this one.
            return LedgerRefusal(
                LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN,
                "the blast-radius record is in the earlier format and keeps "
                "separate numbers per action, but there is no verified run here "
                "to check them against, so what they cover cannot be "
                "established.", path)
        # WHOLE-SUFFIX, and a non-string key cannot satisfy it — which is the right
        # answer for one rather than a condition of its own, because an entry
        # nothing can recognise is exactly what this arm is for.
        if not isinstance(key, str) or not key.endswith(expected_suffix):
            return LedgerRefusal(
                LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED,
                "the blast-radius record is in the earlier format and holds a "
                "number for something other than the action being checked, so "
                "what its numbers cover cannot be established and none of them "
                "can be trusted.", path)
        if isinstance(value, bool) or not isinstance(value, int):
            return LedgerRefusal(
                LEDGER_REFUSAL_LEGACY_ENTRY_NOT_AN_INT,
                "the blast-radius record is in the earlier format and one of the "
                "numbers it keeps per action is not a whole number, so the "
                "record cannot be read as a whole.", path)
        if value < 0:
            return LedgerRefusal(
                LEDGER_REFUSAL_LEGACY_ENTRY_NEGATIVE,
                "the blast-radius record is in the earlier format and one of the "
                "numbers it keeps per action is negative, which would make a "
                "limit larger rather than smaller.", path)
        entry_total += value
    # THE ENTRIES ARE CHECKED AGAINST THE TOTAL AND THEN DISCARDED. A record whose
    # per-action numbers add up to more than the whole-run total that was set aside
    # first contradicts itself, and a self-contradicting record is not history.
    if entry_total > total:
        return LedgerRefusal(
            LEDGER_REFUSAL_LEGACY_ENTRIES_EXCEED_AGGREGATE,
            "the blast-radius record is in the earlier format and the numbers it "
            "keeps per action add up to more than the whole-run total it also "
            "holds, so the record disagrees with itself.", path)

    identity = (LEDGER_LEGACY_IDENTITY_RECOMPUTED if expected_scope is not None
                else LEDGER_LEGACY_IDENTITY_UNESTABLISHED)
    # THE SENTENCE THAT WAS FALSE, AND IS NOW TRUE. It used to say this format
    # "does not carry the identity of the run it belongs to". Measured across every
    # real record on a live operator estate: all of them store one. What the format
    # lacks is the DESCRIPTION of the run — the inputs the id is derived from — so
    # the record cannot re-derive its own id and cannot show, for itself, whose it
    # is. That is a different and narrower fact, and it is the one that makes the
    # record unspendable.
    return LedgerRefusal(
        LEDGER_REFUSAL_SCHEMA_LEGACY_V1,
        "the blast-radius record is in the earlier format. It does say how much "
        f"was set aside under it ({total}), but that format carries no "
        "description of the run it belongs to, so the record cannot show for "
        "itself whose it is — and a total that the record cannot tie to a run is "
        "not a total a limit may be checked against. It is left exactly as it is "
        "and nothing was changed.",
        path, LegacyLedgerHistory(reserved_units=total,
                                  identity_status=identity))


def decode_ledger_document(document: Any, *,
                           expected_scope: Optional[LedgerScope],
                           path: str = "") -> LedgerDecode:
    """THE strict decoder. Silence REFUSES: there is no arm that answers an
    unreadable, malformed, unknown, wrong-window or negative record with an empty
    count, because for a blast-radius CAP an empty count is not the safe
    direction — reading zero when the truth is twenty-five is inventing headroom.

    ``expected_scope`` is the scope the reader independently holds, when it holds
    one. Passing ``None`` is NOT a fallback arm and never substitutes the record's
    own scope for a missing one: it selects a strictly WEAKER outcome (the orphan
    status) that `ledger_state_may_authorize_write` refuses to authorize a write
    from. Two values from the same source would compare equal by construction and
    establish nothing, which is precisely why the corroborating scope has to come
    from somewhere the record did not.

    Ordering is deliberate. Self-validation (does the record's scope derive the
    window id the record stores?) is answered BEFORE corroboration (is this the
    window the reader asked about?), so a tampered record and another window's
    record are two different findings rather than one."""
    if not isinstance(document, dict):
        return _ledger_refuse(
            LEDGER_REFUSAL_NOT_A_MAPPING,
            "the blast-radius record is not a JSON object, so it holds no "
            "counts to read.", path)

    schema = document.get("schema")
    if not _is_supplied_string(schema):
        return _ledger_refuse(
            LEDGER_REFUSAL_SCHEMA_ABSENT,
            "the blast-radius record does not say which format it is in, so "
            "there is no way to know what its numbers mean.", path)
    if schema == LEDGER_SCHEMA_V1:
        # THE EARLIER-FORMAT ARM, AND IT IS A REFUSAL ON EVERY PATH THROUGH IT.
        # `_legacy_v1_refusal` returns a `LedgerRefusal`, never a state, so this
        # arm cannot produce a count the reserve could spend no matter what the
        # record contains. It IS on the enforced path: every earlier-format record
        # a project still holds reaches it, and what it returns decides which
        # condition and which repair that project's operator is handed.
        return LedgerDecode(False, None, _legacy_v1_refusal(
            document, expected_scope=expected_scope, path=path))
    if schema != LEDGER_SCHEMA_V2:
        return _ledger_refuse(
            LEDGER_REFUSAL_SCHEMA_UNKNOWN,
            f"the blast-radius record is in an unrecognised format ({schema!r}), "
            "so this version of the safety code cannot read it.", path)

    stored_window_id = document.get("ledger_window_id")
    if not _is_supplied_string(stored_window_id):
        return _ledger_refuse(
            LEDGER_REFUSAL_WINDOW_ID_ABSENT,
            "the blast-radius record does not say which run's limit it is "
            "counting.", path)

    if "scope" not in document:
        return _ledger_refuse(
            LEDGER_REFUSAL_SCOPE_ABSENT,
            "the blast-radius record carries no run identity, so it cannot show "
            "that it is the right record for this run.", path)
    try:
        record_scope = LedgerScope.from_payload_scope(document.get("scope"))
    except ValueError:
        # THE EXCEPTION IS NOT INTERPOLATED, and that is the point rather than an
        # omission. Its text names the internal schema field that was missing or
        # unusable, and every one of those field names is on the list of internal
        # identifiers that may never reach an operator — so interpolating it here
        # leaked one into an operator-facing sentence on EVERY instance of this
        # condition, and from here into both callers' sentences. Which field it
        # was is a developer's question; the operator's question is whether the
        # record can be trusted and what to do, and both are answered without it.
        return _ledger_refuse(
            LEDGER_REFUSAL_SCOPE_MALFORMED,
            "the blast-radius record's description of which run it belongs to "
            "is incomplete or not in the expected shape, so it cannot show that "
            "it is the right record for this run.", path)

    # SELF-VALIDATION: the record's own identity must produce the window id the
    # record files itself under. This is the check that makes the record answer
    # for itself with no envelope present.
    if record_scope.window_id != stored_window_id:
        return _ledger_refuse(
            LEDGER_REFUSAL_SCOPE_DOES_NOT_DERIVE_ITS_WINDOW_ID,
            "the blast-radius record's run identity does not match the run it "
            "says it is counting, so at least one of the two has been changed "
            "since it was written.", path)

    # CORROBORATION, and PRESENCE PLUS DISAGREEMENT REFUSES GLOBALLY: the whole
    # record is refused, never partly accepted and never reconciled.
    if expected_scope is not None and record_scope != expected_scope:
        return _ledger_refuse(
            LEDGER_REFUSAL_SCOPE_DISAGREES_WITH_EXPECTED,
            "the blast-radius record belongs to a different run than the one "
            "being checked, so its count is not this run's count.", path)

    # THE CONSUMPTION FIELD: one integer, read by name, never summed and never
    # partly accepted. A record carrying the earlier map shape does not reach here
    # — the schema arms above answer it — so an absent `reserved_units` under a v2
    # tag is a record that is wrong about its own format, and it refuses.
    if "reserved_units" not in document:
        return _ledger_refuse(
            LEDGER_REFUSAL_RESERVED_UNITS_ABSENT,
            "the blast-radius record does not say how much of the limit has "
            "been used, which is not the same as none of it.", path)
    reserved_units = document.get("reserved_units")
    # NEVER SILENTLY COERCED. A float reads as zero once truncated, which is the
    # same fail-open as a missing field arriving by a quieter route; and `True` is
    # an `int` in this language, so the bool test comes first.
    if isinstance(reserved_units, bool) or not isinstance(reserved_units, int):
        return _ledger_refuse(
            LEDGER_REFUSAL_RESERVED_UNITS_NOT_AN_INT,
            "the blast-radius record's used-amount is not a whole number, so "
            "how much of the limit has been used cannot be read.", path)
    # A NEGATIVE IS THE DANGEROUS ONE. The limit test is `used + wanted > limit`,
    # so a stored negative does not merely read as zero — it manufactures
    # headroom without bound.
    if reserved_units < 0:
        return _ledger_refuse(
            LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE,
            "the blast-radius record's used-amount is negative, which would "
            "make the limit larger rather than smaller.", path)

    status = (LEDGER_STATUS_ENVELOPE_CORROBORATED if expected_scope is not None
              else LEDGER_STATUS_SELF_CONSISTENT_ENVELOPE_ABSENT)
    return LedgerDecode(True, LedgerState(schema=schema,
                                          reserved_units=reserved_units,
                                          scope=record_scope,
                                          verification_status=status), None)


def decode_ledger_file(path: str, *,
                       expected_scope: Optional[LedgerScope]) -> LedgerDecode:
    """Read a ledger file and decode it strictly. The FILE-level half of the one
    decoder: it decides absent / inaccessible / unparseable and hands everything
    else to `decode_ledger_document`, which owns every payload-level condition.

    ABSENT IS DISTINGUISHED FROM INACCESSIBLE, with a stat rather than
    `os.path.exists`, and the distinction is the whole point. An absent file means
    nothing was ever consumed, which is sound. A file that exists and cannot be
    read means nothing at all — and answering it with zero is how spent budget
    reads as headroom.

    THE STAT DOES NOT FOLLOW A LINK, and that is the same distinction one step
    further out. `os.stat` follows symlinks, so a link whose target is gone raises
    FileNotFoundError and would take the sound-absence arm — but a link to nothing
    is not evidence that nothing was consumed: something created the link, and
    what it pointed at is no longer there. `os.lstat` answers about the path
    itself, so that case falls through to the read below and refuses. A link that
    RESOLVES is unaffected: lstat succeeds and the file is read as normal."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        # THE ONE SOUND ABSENCE: nothing was spent, because no reservation was
        # ever committed.
        return LedgerDecode(True, LedgerState(
            schema=None, reserved_units=0, scope=None,
            verification_status=LEDGER_STATUS_ABSENT_FILE), None)
    except OSError:
        return _ledger_refuse(
            LEDGER_REFUSAL_INACCESSIBLE,
            "the blast-radius record exists but could not be examined, so how "
            "much of the limit has been used is unknown.", path)
    try:
        with open(path, encoding="utf-8") as f:
            document = json.load(f)
    except OSError:
        return _ledger_refuse(
            LEDGER_REFUSAL_INACCESSIBLE,
            "the blast-radius record exists but could not be opened, so how "
            "much of the limit has been used is unknown.", path)
    except Exception:
        return _ledger_refuse(
            LEDGER_REFUSAL_UNPARSEABLE,
            "the blast-radius record is not readable as JSON, so no amount can "
            "be read from it.", path)
    return decode_ledger_document(document, expected_scope=expected_scope,
                                  path=path)


class LedgerUndecodable(RuntimeError):
    """Raised by the ledger's non-reserving mutators when the record on disk
    cannot be read as a trustworthy count. It carries the one condition, so a
    caller does not have to parse a sentence to find out which."""

    def __init__(self, refusal: LedgerRefusal) -> None:
        super().__init__(f"{refusal.condition}: {refusal.reason}")
        self.refusal = refusal


# The machine-readable reserve refusal for an undecodable record — a sibling of
# "cap" and "lock_unavailable", and deliberately NOT either of them: the limit was
# not reached and the lock was fine; the count could not be read at all, and the
# repair is different.
RESERVE_REFUSAL_LEDGER_UNDECODABLE = "ledger_undecodable"


# ---------------------------------------------------------------------------
# THE CEILINGS THE ONE TRANSITION CHECKS AGAINST
#
# There used to be two reservations for one operation — the run's approved budget,
# then the capability's per-operation limit — against two dictionary keys in the
# same window file. Two counters made the two limits independent, and the key that
# separated them was chosen by the caller. There is now ONE counter, so the limits
# arrive as data: a tuple of named ceilings, checked together, incremented once or
# not at all.
#
# NAMED, because a refusal has to say WHICH limit stopped it and `detail["gate"]`
# cannot: it is one literal shared by every refusal this module emits. The name
# travels into the refusal as a typed value.
#
# NOT `run_envelope.Ceiling`. That class is the persisted approval-budget record
# (granted / remaining / absolute / recovery tier) written into the envelope by the
# consent ceremony — four fields describing a grant, not a limit with a name. It
# also lives in a module that imports THIS one, so reusing it here would invert the
# dependency. Distinct name, distinct shape, stated so the next reader does not
# read this as a duplicate of it.
CEILING_RUN_APPROVAL = "run_approval"
CEILING_OPERATION = "operation"


@dataclass(frozen=True)
class ReserveCeiling:
    """One named limit the reserve is checked against. `limit` is in UNITS, the
    same unit the counter counts."""
    name: str
    limit: int


# The outcome of the one atomic reserve-under-ceilings transition (I-1).
# ``reserved`` is True iff the units were consumed; ``consumed_before`` is the
# authoritative count for the WINDOW before this reservation; ``refusal`` is None
# on success, or a machine-readable cause when refused ("cap" — would exceed a
# ceiling; "lock_unavailable" — no cross-process lock, so an atomic reserve cannot
# be guaranteed, fail-closed I-2; RESERVE_REFUSAL_LEDGER_UNDECODABLE — the record
# on disk could not be read as a trustworthy count, so there is no count to check
# a ceiling against). ``ledger_refusal`` carries WHICH decoder condition produced
# the last of those and is None for every other outcome. ``ceiling_exceeded``
# carries the NAME of the ceiling that refused and is None unless ``refusal`` is
# "cap" — appended LAST and defaulted, so an existing positional construction
# keeps working.
ReserveOutcome = namedtuple(
    "ReserveOutcome",
    ["reserved", "consumed_before", "refusal", "ledger_refusal",
     "ceiling_exceeded"])
ReserveOutcome.__new__.__defaults__ = (None, None)


def _first_exceeded(consumed: int, units: int,
                    ceilings: Sequence[ReserveCeiling]) -> Optional[ReserveCeiling]:
    """The ceiling that refuses this reservation, or None if every one of them
    admits it. SILENCE REFUSES: an empty ceiling tuple is not "no limit" — a
    caller with nothing to enforce must not reach a reserve at all, so this
    treats the empty case as a limit of zero and refuses, without looking at the
    request. (It refuses a request of zero units too. The sentence here said "any
    positive request", which read as though a zero-unit request came through the
    empty tuple; measured, it does not, and the stricter behaviour is the one this
    paragraph's own reason asks for.)

    WHICH one is named when several are exceeded is decided by the SMALLEST
    limit, not by the order the caller happened to pass them — the same
    smallest-limit-wins convention `_effective_cap` and `resolve_effective_cap`
    already establish in this module, so a refusal names the tightest bound
    rather than the first one written. Ties keep the declared order."""
    if not ceilings:
        return ReserveCeiling(CEILING_OPERATION, 0)
    exceeded = [c for c in ceilings if consumed + units > c.limit]
    if not exceeded:
        return None
    return min(exceeded, key=lambda c: c.limit)


class InvocationLedger:
    """A simple in-memory invocation counter — the deterministic blast-radius window.

    The window is this instance's lifetime: the caller owns it (a per-session or
    per-batch ledger gives a per-session / per-batch window). ONE monotone unit
    count for the whole window, NOT a map keyed by ``surface::op_kind`` — that key
    was built from a plain string on the operation, so the count a limit was
    enforced against was selected by whatever built the operation. Both
    implementations moved off it; only the persistent one has a disk schema to
    change. Deliberately below the LLM: no model text can move this count."""

    WINDOW_DURABILITY = WINDOW_DURABILITY_PROCESS_LOCAL

    def __init__(self) -> None:
        self._units: int = 0

    @property
    def reserved_units(self) -> int:
        """Units reserved in this window so far. RESERVED, not applied — a
        refusal after a reservation leaves the reservation standing, which
        over-counts in the safe direction for a limit."""
        return self._units

    def record(self, n: int = 1) -> None:
        """Consume `n` units in this window (the window is bounded in UNITS, not
        invocations). Defaults to 1 so every call site that predates unit-aware
        counting — one invocation, one unit — is unaffected. No ceiling check:
        `reserve` is the enforcing path and the only one on it."""
        self._units += n

    def reserve(self, units: int,
                ceilings: Sequence[ReserveCeiling]) -> ReserveOutcome:
        """Atomically check-and-consume ``units`` iff doing so would exceed NONE
        of ``ceilings`` (I-1). Single-process/in-memory, so the check and the
        increment are trivially one critical section. Returns a
        ``ReserveOutcome``: on success the units are consumed and ``reserved`` is
        True; if any ceiling would be exceeded, NOTHING is consumed, ``refusal``
        is "cap" and ``ceiling_exceeded`` names which."""
        consumed = self._units
        exceeded = _first_exceeded(consumed, units, ceilings)
        if exceeded is not None:
            return ReserveOutcome(False, consumed, "cap", None, exceeded.name)
        self._units = consumed + units
        return ReserveOutcome(True, consumed, None)


class PersistentInvocationLedger:
    """The blast-radius counter, PERSISTED TO DISK and keyed by the run's
    ``ledger_window_id`` — the Task 4 (v0.12.0 Slice 1, design §1) fix for F-39.

    F-39 (the defect): a bulk driver built a FRESH in-memory ``InvocationLedger``
    per chunk, so the accumulated blast-radius count reset to zero each chunk and
    the cap never accumulated across a session. This class makes the count
    DISK-AUTHORITATIVE: it lives in one JSON file per ``ledger_window_id``, so
    constructing a fresh ledger object per chunk (or after a restart / a
    regenerated loop) re-reads the SAME accumulated count — the window cannot be
    reset. The ``ledger_window_id`` is DERIVED by the caller from the verified
    RunEnvelope identity (never a mutable trusted field); this class only
    persists counts under it.

    Interface-compatible with ``InvocationLedger`` (``reserved_units`` /
    ``record`` / ``reserve``), so the gate consumes either with no change: the
    only difference is LIFETIME and persistence, which each class DECLARES in
    ``WINDOW_DURABILITY``. Neither is keyed by ``surface::op_kind`` any more —
    that key let the operation choose which count its limit was enforced against,
    and it is deleted rather than corrected, because the window id already names
    the window and a second name for it is a second thing to keep in agreement.

    I2 (atomic ledger): every mutation (``record`` and the atomic ``reserve``)
    is a read-modify-write performed under an EXCLUSIVE advisory file lock
    (``fcntl.flock`` on a per-window lock file) and committed with an atomic
    temp-file + ``os.replace``. Two concurrent runners therefore cannot lose an
    update. Cap enforcement goes through ``reserve``, which performs the cap
    CHECK and the increment inside the SAME critical section (I-1) — so the
    check-then-consume TOCTOU that let two runners double-spend the last slot is
    closed. If the advisory lock is unavailable (non-POSIX ``_fcntl is None``),
    both ``record`` and ``reserve`` FAIL CLOSED rather than proceed unlocked
    (I-2) — an unlocked consume is never the safe direction for a cap.

    Fail-safe: an absent ledger file means zero consumed (nothing spent yet) —
    NOT a permissive open gate. The gate's own fail-safe (an ABSENT ``cap_ledger``
    argument refuses a live gated op) is unchanged and orthogonal: this class is
    a ledger that exists, with a count of zero until something is recorded.
    That absence rule is sound for a missing FILE and is NOT extended to a
    missing or corrupt key inside a file that exists, nor to a file that exists
    and cannot be read — see the decoder above, which refuses both.

    IDENTITY: constructed from a ``LedgerScope``, never from a bare window id. A
    bare id is a locator with nothing binding it to the six inputs it came from,
    so a ledger holding only one could not write the scope into its own record and
    could not check that the record on disk belongs to the window it was asked
    about. The scope is where both of those come from, and it is the only thing
    this constructor accepts."""

    SCHEMA = LEDGER_SCHEMA_V2
    # DECLARED, so a caller that must know whether the count survives the
    # invocation joins on a value this class states rather than on its type.
    WINDOW_DURABILITY = WINDOW_DURABILITY_DISK_AUTHORITATIVE

    def __init__(self, ledger_scope: "LedgerScope", *,
                 ledger_dir: Optional[str] = None) -> None:
        if not isinstance(ledger_scope, LedgerScope):
            raise TypeError(
                "PersistentInvocationLedger takes a LedgerScope, not an "
                "independently assembled window identity: the record it writes "
                "has to carry the six inputs the window id is derived from, and "
                "a bare id cannot supply them "
                f"(got {type(ledger_scope).__name__})")
        self._scope = ledger_scope
        self._window_id = ledger_scope.window_id
        self._dir = ledger_dir if ledger_dir else DEFAULT_LEDGER_DIR
        # Filenames are derived from the window id (already a hex digest in
        # normal use); sanitize defensively so an unexpected value can never
        # escape the ledger directory.
        safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_"
                       for ch in self._window_id)
        self._path = os.path.join(self._dir, safe + LEDGER_FILE_SUFFIX)
        self._lock_path = self._path + ".lock"

    @property
    def path(self) -> str:
        return self._path

    @property
    def ledger_window_id(self) -> str:
        return self._window_id

    @property
    def ledger_scope(self) -> "LedgerScope":
        """The window's immutable identity. Read-only and frozen — the scope this
        ledger was constructed with, never a copy something could edit."""
        return self._scope

    def _decode(self) -> LedgerDecode:
        """THE ONE read path. Every count this class reports, and every count the
        cap is enforced against, comes through here — so there is nowhere else a
        permissive interpretation of a broken record could be written.

        The record's own scope is corroborated against THIS ledger's scope, which
        came from the verified envelope through one constructor. Those are two
        independent sources: one is on disk and may have been written by another
        run, another epoch, or a partially-completed upgrade."""
        return decode_ledger_file(self._path, expected_scope=self._scope)

    def _decoded_units_or_raise(self) -> int:
        decode = self._decode()
        if not decode.decoded:
            raise LedgerUndecodable(decode.refusal)
        if not ledger_state_may_authorize_write(decode.state):
            # Unreachable from here, because `_decode` always supplies a scope to
            # corroborate against — kept so the consumption bound is enforced at
            # the point of use rather than assumed from the call site.
            raise LedgerUndecodable(LedgerRefusal(
                LEDGER_REFUSAL_SCOPE_DISAGREES_WITH_EXPECTED,
                "the blast-radius record could not be tied to this run.",
                self._path))
        return decode.state.reserved_units

    def _atomic_write_units(self, reserved_units: int) -> None:
        os.makedirs(self._dir, exist_ok=True)
        # The window id and the scope block both come from ONE scope, via the one
        # constructor — never assembled here.
        payload = encode_ledger_document(self._scope, reserved_units)
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=".invocation_ledger.", suffix=".tmp",
                                   dir=self._dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise

    @property
    def reserved_units(self) -> int:
        """The authoritative consumed-unit count for this window, read fresh from
        disk every call (the disk is the single source of truth — no cached
        in-process count that a fresh instance could miss).

        RAISES on a record that cannot be read as a trustworthy count, rather
        than returning 0. Returning 0 would be indistinguishable from "nothing
        has been consumed", which is the fail-open this class used to have: for a
        limit, an unknown count must never be reported as an empty one."""
        return self._decoded_units_or_raise()

    def record(self, n: int = 1) -> None:
        """Consume ``n`` units in this window atomically: acquire the exclusive
        per-window lock, read the current disk count, add ``n``, and commit via
        an atomic replace, then release. Serializes concurrent runners so no
        update is lost and the cap cannot be double-spent (I2).

        I-2 (fail-closed): if the POSIX advisory lock is unavailable
        (``_fcntl is None``), this REFUSES rather than proceeding through an
        unlocked read-modify-write — an unlocked consume can lose an update /
        double-spend, which is never the safe direction for a blast-radius cap."""
        if _fcntl is None:
            raise RuntimeError(
                "blast-radius ledger refuses to record without a cross-process "
                "lock: POSIX fcntl.flock is unavailable on this platform, so an "
                "atomic update cannot be guaranteed (fail-closed, I-2)")
        os.makedirs(self._dir, exist_ok=True)
        with open(self._lock_path, "w", encoding="utf-8") as lock_file:
            _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_EX)
            try:
                self._atomic_write_units(self._decoded_units_or_raise() + n)
            finally:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)

    def reserve(self, units: int,
                ceilings: Sequence[ReserveCeiling]) -> ReserveOutcome:
        """Atomically reserve ``units`` under EVERY ceiling in ``ceilings`` — the
        I-1 fix for the check-then-consume TOCTOU. The read of the current count,
        the ceiling checks, and the increment all happen INSIDE ONE exclusive-lock
        critical section, so two concurrent runners can never both observe the
        same headroom and both consume it (the double-spend the old lockless
        count + separate ``record`` allowed). If the reservation would exceed any
        ceiling, NOTHING is written, ``refusal`` is "cap" and
        ``ceiling_exceeded`` names which one.

        ONE COUNTER, ONE INCREMENT. The two limits this window is subject to — the
        run's approved budget and the capability's per-operation limit — are
        checked together here, so one operation moves the counter once. They used
        to be two reservations under two caller-selected keys, which is why the
        key had to go before a single counter could exist: a single counter
        incremented twice for one operation charges twice the units against
        ceilings sized for one.

        I-2 (fail-closed): if the advisory lock is unavailable (``_fcntl is
        None``), REFUSE with ``refusal`` == "lock_unavailable" — never fall back
        to an unlocked reserve, which could double-spend the cap.

        AND IT REFUSES ON A RECORD IT CANNOT READ. The decode happens INSIDE the
        critical section and its refusal is returned as an outcome, not swallowed:
        there is no path from a broken record to a zero count, so nothing is
        written and the broken record is left byte-for-byte as it was. That last
        part matters on its own — the reserve is a read-modify-write, so a read
        that answered "empty" used to be committed back over the file, replacing
        the evidence of prior consumption with a well-formed empty ledger."""
        if _fcntl is None:
            # No count is read here on purpose: the refusal does not depend on
            # one, and reading through the decoder would either raise inside a
            # refusal path or require a permissive second read.
            #
            # SO THE 0 BELOW MEANS "NOT READ", NOT "NONE CONSUMED", and a caller
            # must not present it as a count. An earlier version of this comment
            # asserted that neither caller consults it on this arm; the run path
            # did, unconditionally, so a safety refusal about a window really
            # holding seven units told the operator zero had been used. Both
            # callers now emit a consumed figure only on the arm that read one.
            return ReserveOutcome(False, 0, "lock_unavailable")
        # A REFUSAL, NOT A TRACEBACK. The lock is acquired BEFORE the decode, and
        # it has to be: the read, the limit check and the increment all happen
        # inside one critical section, which is the whole I-1 fix. But that
        # ordering means an unreadable or unwritable ledger FOLDER is met here
        # first, and it used to escape as an operating-system error — reaching an
        # operator this project defines as unable to interpret one, from the
        # enforced path, while the decoder one step later would have refused in
        # plain language. Same condition token the decoder uses for a record it
        # cannot examine, so both routes to "the count is unavailable" answer with
        # one condition and one repair.
        try:
            os.makedirs(self._dir, exist_ok=True)
            lock_file = open(self._lock_path, "w", encoding="utf-8")
        except OSError:
            return ReserveOutcome(
                False, 0, RESERVE_REFUSAL_LEDGER_UNDECODABLE,
                LedgerRefusal(
                    LEDGER_REFUSAL_INACCESSIBLE,
                    "the folder holding the blast-radius record could not be "
                    "opened, so how much of the limit has been used cannot be "
                    "read and no reservation can be committed.",
                    self._path))
        with lock_file:
            _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_EX)
            try:
                decode = self._decode()
                if not decode.decoded:
                    return ReserveOutcome(
                        False, 0, RESERVE_REFUSAL_LEDGER_UNDECODABLE,
                        decode.refusal)
                if not ledger_state_may_authorize_write(decode.state):
                    # THE CONSUMPTION BOUND at the one place a write is
                    # authorized: a record that could not be tied to this run may
                    # inform a monotone safety decision, never a reservation.
                    # UNREACHABLE FROM HERE: `_decode` always passes this ledger's
                    # own scope, so the status this refuses cannot be produced on
                    # this path. The reader that was expected to consume the
                    # predicate elsewhere was built and measured itself out (see the
                    # predicate's own docstring), so this is a declared bound with no
                    # assigned consumer rather than one awaiting a known arrival.
                    # Written at the point
                    # of use so the bound is not a convention a later caller has to
                    # rediscover — but it enforces nothing today, and the thing
                    # that does is the decoder's global refusal above.
                    return ReserveOutcome(
                        False, 0, RESERVE_REFUSAL_LEDGER_UNDECODABLE,
                        LedgerRefusal(
                            LEDGER_REFUSAL_SCOPE_DISAGREES_WITH_EXPECTED,
                            "the blast-radius record could not be tied to this "
                            "run, so it cannot authorize a further reservation.",
                            self._path))
                consumed = decode.state.reserved_units
                exceeded = _first_exceeded(consumed, units, ceilings)
                if exceeded is not None:
                    return ReserveOutcome(False, consumed, "cap", None,
                                          exceeded.name)
                self._atomic_write_units(consumed + units)
                return ReserveOutcome(True, consumed, None)
            finally:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# WHAT THIS OPERATION REQUIRES, as three named policies rather than one word
#
# There used to be a single `gated` boolean, and it conflated three independent
# questions. Conflating them is what let a whole class of operation escape
# accounting: "is this risky enough to need an approved capability behind it?"
# was being used to answer "does anything have to count this write?", and those
# are not the same question. Reversibility affects what RECOVERY is possible
# after a mistake; it says nothing about whether a limit applies.
#
# ONE derivation, in `_write_policies` below, read from the decision by whoever
# needs it. Two places deriving this independently would be two things that must
# agree, which is the shape of most of the defects this module has shipped.
#
# Each policy is a property of (contract, effective target) TOGETHER, never of
# the contract alone: the same operation needs a bound capability for a live
# write and needs nothing for an isolated copy.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WritePolicies:
    """The three separately-decidable requirements a permitted op carries.

    requires_live_authority: a capability descriptor must be selected by the
               trusted caller's identity, its declared outside system must match
               the operation's, and the non-graduating recovery floor applies.
    requires_durable_accounting: this operation's units must be counted against
               some ceiling, in a store that outlives the process. TRUE FOR ANY
               LIVE OR LIVE-BOUNDED WRITE, whatever its risk class — this is the
               one that used to be missing. An operation with no ceiling of any
               kind is refused rather than permitted uncounted: an absent limit
               is not an unlimited one.
    requires_accepted_capability: a COVERING, ACCEPTED descriptor entry must
               exist — the standing-authority requirement.

               ★ THE CLAUSE THAT STOOD HERE IS STRUCK RATHER THAN DELETED: it read
               "which a declared test target deliberately does not need", and that
               stopped being true of every declared test target when a PERSISTING
               one started needing approval. It is still true of the trial's own
               target, which is the only live-bounded target a declaration alone
               still reaches. `target_requires_acceptance` is the one answer.

    Invariants:
      requires_accepted_capability => requires_live_authority
      requires_live_authority      => requires_durable_accounting

    ★ THESE SAID "pinned by test in both directions" AND THEY WERE NOT PINNED AT ALL.
    Measured over every test file in this repo: the two field names appeared twice in
    total, once in an unrelated single assertion and once in a test about something
    else. A comment claiming a discipline the code does not have is worse than no
    comment, because the next reader stops looking. They ARE pinned now, over the
    whole (contract x target) cross-product, by the test that carries this sentence.
    """
    requires_live_authority: bool = False
    requires_durable_accounting: bool = False
    requires_accepted_capability: bool = False


NO_WRITE_POLICIES = WritePolicies()


def _is_high_risk(contract: Optional[OperationContract], risk_class: str) -> bool:
    """THE one answer to "is this operation in the high-risk vocabulary?" — an
    uncovered writer (no contract at all), a member of the high-risk classes, or
    a contract that explicitly demands an accepted phase.

    This is the boolean that used to be spelled inline as `gated`, and it is
    deliberately still ONE thing: it is the ROUTING question (does this operation
    need a descriptor selected, a bound outside system and a target it must
    declare?) and it must NOT be made conditional on the target. A high-risk
    operation that names no target has to REFUSE, not fall through — it never
    reaches live by omission — so the routing cannot depend on a value the
    refusal exists to demand.
    """
    return (
        contract is None
        or risk_class in GATED_RISK_CLASSES
        or bool(getattr(contract, "requires_accepted_phase", False))
    )


def _write_policies(contract: Optional[OperationContract], risk_class: str,
                    effective_target: Optional[str]) -> WritePolicies:
    """THE one derivation of the three policies. Do not write a second.

    A pure local read requires none of them — it is not a write, so an explicit
    live target on one buys it no obligations. Everything else keys on whether
    the EFFECTIVE target (the caller's, overridden by the copy-surface
    convention) reaches the outside system's real resource.
    """
    if risk_class == READ_ONLY_LOCAL:
        return NO_WRITE_POLICIES
    high_risk = _is_high_risk(contract, risk_class)
    touches_live = effective_target in _LIVE_OR_LIVE_BOUNDED_TARGETS
    return WritePolicies(
        requires_live_authority=high_risk and touches_live,
        requires_durable_accounting=touches_live,
        requires_accepted_capability=high_risk and target_requires_acceptance(
            effective_target),
    )


# ---------------------------------------------------------------------------
# MAY A PAUSE MARKER BE RELEASED, ON THE STRENGTH OF THE AUTHORIZATION POSTURE?
#
# A pause marker is the only UNIVERSAL barrier on a capability whose approval has
# lapsed. "Unpaused but unaccepted" sounds non-authorizing and is not: the ordinary
# live path consults acceptance for some operation kinds and not others. So removing
# a marker is safe only where the enforced policy positively requires acceptance for
# every route by which the operation could reach the real outside resource.
#
# THE ANSWER IS A PROPERTY OF THE CONTRACT AND THE DECLARED TEST SURFACE, NEVER OF
# WHICH CAPABILITY IS ASKING -- which is why this function takes no capability id and
# a test asserts that over its signature. Keying it on identity would make a security
# boundary out of which features an operator happens to use today.
#
# IT LIVES HERE because this module owns the routing policy the answer depends on, and
# a second derivation in lifecycle code would be two authorities over one fact. The
# import direction was measured before placing it: this module's transitive
# module-scope imports are {contracts, operations, verification_modes} and
# `lifecycle_state` is NOT among them, while `lifecycle_state` already reaches this
# module via `operator_acceptance` -- so a module-scope import from there adds no cycle.
# ---------------------------------------------------------------------------

CONDITION_POSTURE_NO_OP_KINDS = "posture_no_op_kinds"
CONDITION_POSTURE_CONTRACT_UNKNOWN = "posture_contract_unknown"
CONDITION_POSTURE_ORDINARY_LIVE_UNGOVERNED = "posture_ordinary_live_ungoverned"
CONDITION_POSTURE_LIVE_BOUNDED_DECLARED = "posture_live_bounded_declared"
CONDITION_POSTURE_DESCRIPTOR_UNREADABLE = "posture_descriptor_unreadable"

#: The live-bounded targets that are NOT the supervised trial's. `native_undo` reverts
#: what it writes and is the trial's own target, so treating it as a blocker would refuse
#: the exact route a release exists to open. `bounded_sample` PERSISTS, and the codebase
#: already draws that line elsewhere.
NON_TRIAL_LIVE_BOUNDED_TARGETS = LIVE_BOUNDED_TEST_TARGETS - {TRIAL_TARGET}


def target_requires_acceptance(target: Optional[str]) -> bool:
    """THE one answer to "does writing at this target require an ACCEPTED capability?"

    Two consumers -- the policy derivation and the gate's live-bounded branch -- and they must
    never spell this set twice. A second copy of an authorization decision is the shape four of
    the last five defects in this family had.

    `bounded_sample` is here because it PERSISTS: it writes to the operator's real resource and
    LEAVES THE CHANGE THERE, so authorizing it on a DECLARATION alone let a capability vouch for
    itself on real data. `native_undo` is deliberately NOT here -- it is the supervised trial's
    own target and the trial is what produces acceptance, so requiring acceptance for it would
    deadlock every gated capability permanently.

    An absent target returns False, and that is not a fallback: the absent-target case is
    refused earlier by the branch that exists to demand one, so a high-risk operation never
    reaches live by omission.

    BOUND, STATED HERE BECAUSE THE NAME IS WIDER THAN THE REACH: a contract that is not
    high-risk returns permitted before any descriptor is selected, so this answer never reaches
    it. Covering that route needs acceptance to mean something for a risk class the acceptance
    ceremony refuses outright, which is a decision nobody has made.
    """
    return target == LIVE_TARGET or target in NON_TRIAL_LIVE_BOUNDED_TARGETS


class PostureVerdict(NamedTuple):
    """Whether the posture permits release, and -- when it does not -- WHICH condition said so.

    `condition` is a typed token, never parsed prose; `reason` is for an operator and must
    never be read back to re-derive the decision.
    """
    permitted: bool
    condition: Optional[str]
    reason: str


def posture_permits_marker_release(op_kinds: Iterable[str], *,
                                   descriptor_set: Any) -> PostureVerdict:
    """May the pause marker covering ``op_kinds`` be released without an acceptance?

    TRUE only when, for EVERY operation kind the marker covers, the enforced policy
    positively requires a covering ACCEPTED descriptor before any ordinary write can reach
    the real outside resource -- AND no descriptor declares a non-trial live-bounded test
    surface, which is a persisting live write that needs only a DECLARED entry.

    SILENCE REFUSES, and the empty case is the one worth naming: a universal quantifier
    over nothing is vacuously true, which would make "this marker records no op_kinds" the
    cheapest possible release. An empty set REFUSES.

    TARGET-LESS EXECUTION IS COVERED TRANSITIVELY, and that is reasoned rather than
    assumed. An operation carrying no target signal is refused outright for any op_kind in
    the high-risk vocabulary (it never reaches live by omission), and for every other kind
    this function has already refused on ``ORDINARY_LIVE_UNGOVERNED`` -- because a kind
    whose ordinary live path does not consult acceptance is exactly a kind whose
    target-less path does not either. So there is no third case to check, and adding a
    separate probe for it would be a second answer to one question.

    NOT A RUNTIME GUARANTEE. Enforcement ceiling is build-time + operator-as-approver.
    This function withholds a sanctioned route; it stops nothing at runtime.
    """
    if not isinstance(descriptor_set, (list, tuple)):
        return PostureVerdict(
            False, CONDITION_POSTURE_DESCRIPTOR_UNREADABLE,
            "the capability descriptor list could not be read, so this check cannot "
            "establish that switching this back on is safe. Repair or restore it, then "
            "try again.")

    kinds = list(op_kinds or ())
    if not kinds:
        return PostureVerdict(
            False, CONDITION_POSTURE_NO_OP_KINDS,
            "the pause record names no operations, so there is nothing this check can "
            "prove is safe. Nothing was changed.")

    for op_kind in kinds:
        contract = get_contract(op_kind)
        if contract is None:
            return PostureVerdict(
                False, CONDITION_POSTURE_CONTRACT_UNKNOWN,
                f"operation {op_kind!r} has no registered contract, so what it is allowed "
                "to do cannot be established. Nothing was changed.")
        policies = _write_policies(contract, _effective_risk_class(contract), LIVE_TARGET)
        if not policies.requires_accepted_capability:
            return PostureVerdict(
                False, CONDITION_POSTURE_ORDINARY_LIVE_UNGOVERNED,
                f"operation {op_kind!r} can make ordinary live changes without this "
                "capability being approved, so the pause is the only thing currently "
                "stopping it. It stays in place.")

    for entry in descriptor_set:
        if not isinstance(entry, dict):
            return PostureVerdict(
                False, CONDITION_POSTURE_DESCRIPTOR_UNREADABLE,
                "a capability descriptor entry is not readable, so this check cannot "
                "establish that switching this back on is safe.")
        if entry.get("declared_test_target") in NON_TRIAL_LIVE_BOUNDED_TARGETS:
            return PostureVerdict(
                False, CONDITION_POSTURE_LIVE_BOUNDED_DECLARED,
                "this capability declares a test surface that writes to the real outside "
                "system and leaves the change in place. Releasing the pause would open it, so "
                "the pause stays.")

    return PostureVerdict(
        True, None,
        "every operation this pause covers requires approval before it can change the "
        "real outside system, and no test surface bypasses that.")


# ---------------------------------------------------------------------------
# Gate decision
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GateDecision:
    """Outcome of the pre-write gate.

    permitted: True iff the op may proceed to receipt validation + write.
    refusal:   the Result to return immediately when not permitted (never None if not permitted).
    audit:     a dict to merge into the final 'written' Result.detail on success (e.g. the
               irreversibility acknowledgement); None for ops that write no audit record.

    operation_ceiling: the per-operation blast-radius limit the live funnel
               RESOLVED for this op, in units — carried up to the one reserve
               transition rather than enforced where it was resolved, so that the
               run's approved budget and this limit are checked together and the
               window's counter moves once. None on every branch that resolves no
               per-operation limit (an ungated op_kind, an isolated copy, a dry
               run) — which is NOT "no limit": those branches simply have no
               limit of their own, and any ceiling the caller supplies still
               applies.
    irreversible: True iff this op's effective risk class is the fail-safe one, so
               the one reserve transition knows to attach the clock-stamped
               irreversibility acknowledgement. Carried rather than recomputed:
               two resolutions of one classification are two things that must
               agree.
    policies: the three separately-decidable requirements this op carries (see
               WritePolicies above). Carried rather than recomputed, for the same
               reason `irreversible` is: the reserve transition needs to know
               whether this write must be accounted for, and deriving that a
               second time down there would be two authorities over one fact.
               Defaults to none-required, which is correct for every branch that
               reaches no live resource — a pure local read, an isolated copy, a
               dry-run preview.

               ★ ON A REFUSAL THIS FIELD IS THE DEFAULT AND MEANS NOTHING. Only a
               PERMITTED decision carries derived policies; `_refuse` builds its
               GateDecision without them, so reading `policies` off a refusal
               reports all-False — i.e. "nothing was owed", which is the
               false-absence direction. Read it only on a permitted decision.
               Threading policies through every refusal site was considered and
               rejected: the refusal already names its own condition, and a second
               representation of why an op was refused is the duplication this
               package treats as the defect.
    """
    permitted: bool
    refusal: Optional[Result] = None
    audit: Optional[Dict[str, Any]] = None
    operation_ceiling: Optional[int] = None
    irreversible: bool = False
    policies: WritePolicies = NO_WRITE_POLICIES


_PERMIT = GateDecision(permitted=True)


# ---------------------------------------------------------------------------
# WHICH CONDITION REFUSED, as a typed value rather than a sentence
#
# Every refusal this gate emits carries `detail[REFUSAL_CONDITION_KEY]`: a stable token
# naming the ONE condition that produced it. It exists because `detail["gate"]` is a
# single hardcoded literal shared by every refusal here, so it has cardinality 1 over the
# whole refusal population and tells two refusals apart no better than prose does.
#
# WHO READS IT. A caller that has to act differently on different refusals — and a test
# that means to pin ONE of them — reads this key instead of matching a substring of the
# reason. That is the difference between an assertion satisfied by one outcome and one
# satisfied by most of them, and it is why the tokens below are one-per-site rather than
# one-per-family: a token that covered several sites would reintroduce exactly the
# cardinality problem it exists to remove.
#
# WHAT IT IS NOT. It is not an authorization input and nothing branches on it to decide
# whether a write may proceed — it is emitted only on a decision already made. The
# enforcement ceiling is unchanged: build-time plus operator-as-approver, never a runtime
# sandbox.
REFUSAL_CONDITION_KEY = "condition"

CONDITION_PAUSED_MARKER_UNREADABLE = "paused_marker_unreadable"
CONDITION_OP_KIND_PAUSED = "op_kind_paused"
#: A hold exists that is scoped to a specific capability, and this operation did not say
#: which capability it belongs to -- so whether the hold applies cannot be established.
#: A DIFFERENT FACT from "your capability is held", and it gets its own sentence: under
#: the old global union every op was caught regardless of identity, so without this an
#: operation could walk through a pause simply by omitting who it is.
# ``CONDITION_HOLD_IDENTITY_ABSENT`` is RETIRED (2026-08-21): it was the
# capability-scoped form's keystone and has no caller under the restored
# coarse union. A zero-caller refusal token is a mechanism nothing reaches.
CONDITION_TARGET_ABSENT = "target_absent"
CONDITION_TARGET_UNRECOGNIZED = "target_unrecognized"
CONDITION_COPY_TARGET_ON_LIVE_SURFACE = "copy_target_on_live_surface"
CONDITION_CAPABILITY_IDENTITY_ABSENT = "capability_identity_absent"
CONDITION_CONTRACT_OWNER_MISMATCH = "contract_owner_mismatch"
CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET = "capability_not_in_descriptor_set"
CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH = "descriptor_risk_class_mismatch"
CONDITION_DESCRIPTOR_AMBIGUOUS = "descriptor_ambiguous"
CONDITION_CAPABILITY_NOT_ACCEPTED = "capability_not_accepted"
CONDITION_TEST_TARGET_NOT_DECLARED = "test_target_not_declared"
CONDITION_LIVE_BOUNDED_NOT_ACCEPTED = "live_bounded_not_accepted"
CONDITION_BOUND_SURFACE_ABSENT = "bound_surface_absent"
CONDITION_BOUND_SURFACE_MISMATCH = "bound_surface_mismatch"
CONDITION_RECOVERY_PROFILE_ABSENT = "recovery_profile_absent"
CONDITION_BLAST_RADIUS_CAP_UNKNOWN = "blast_radius_cap_unknown"
CONDITION_ACCOUNTING_CEILING_ABSENT = "accounting_ceiling_absent"
CONDITION_LEDGER_ABSENT = "ledger_absent"
CONDITION_LEDGER_LOCK_UNAVAILABLE = "ledger_lock_unavailable"
CONDITION_LEDGER_UNDECODABLE = "ledger_undecodable"
CONDITION_BLAST_RADIUS_CAP_REACHED = "blast_radius_cap_reached"
CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE = "ledger_not_disk_authoritative"


def _refuse(reason: str, *, condition: str, **extra: Any) -> GateDecision:
    """Build the refusal. `condition` is KEYWORD-REQUIRED on purpose: a refusal added
    without one would be a refusal no caller and no test can identify, and making it
    optional is how that happens quietly. There is no default."""
    detail: Dict[str, Any] = {"reason": reason, "gate": "write_gate_v1",
                              REFUSAL_CONDITION_KEY: condition}
    detail.update(extra)
    return GateDecision(permitted=False, refusal=Result(status="refused", detail=detail))


def _effective_risk_class(contract: Optional[OperationContract]) -> str:
    """An op with no contract, or a contract whose risk_class is not in the known
    vocabulary, resolves to the MOST-protected class — never read_only_local by omission."""
    if contract is None:
        return FAIL_SAFE_RISK_CLASS
    rc = contract.risk_class
    known = GATED_RISK_CLASSES | {READ_ONLY_LOCAL, "reversible_external"}
    if isinstance(rc, str) and rc in known:
        return rc
    return FAIL_SAFE_RISK_CLASS


def _resolve_target(op: Operation, target: Optional[str]) -> Optional[str]:
    """Resolve the machine-readable target signal. Reuses copy_run_proof's copy-surface
    convention (surface==COPY_SURFACE => implicit 'copy'). Returns None when the signal is
    ABSENT (no explicit arg and not a copy surface) — the caller fails that safe to refuse."""
    if op.surface == COPY_SURFACE:
        return "copy"
    return target


def resolve_effective_target(op: Operation, target: Optional[str]) -> Optional[str]:
    """Public accessor: the target signal this gate will ACTUALLY act on for `op`
    — the caller's `target`, overridden by the copy-surface convention
    (surface==COPY_SURFACE resolves to 'copy' whatever was requested). Returns
    None when the signal is ABSENT, exactly as the gate itself resolves it.

    Mirrors `resolve_effective_cap`'s role above: a public reader for a decision
    this module owns, so a caller that must reason about the same value uses THIS
    resolution rather than writing a second one. That matters at one place in
    particular — a caller deciding whether an operation will traverse the
    LIVE_BOUNDED funnel cannot read the REQUESTED target string to find out. An
    operation on the copy-surface convention resolves to 'copy' however it was
    asked for, and takes the isolated branch (no cap, no ledger); a caller
    checking the request string would believe a live-bounded funnel had run when
    none did.

    Read-only and side-effect-free: it consults `op.surface` and the argument,
    nothing else, and authorizes nothing on its own.
    """
    return _resolve_target(op, target)


def _is_supplied_string(value: Any) -> bool:
    """True only for a usable supplied value: a non-empty, non-blank string.

    The ONE spelling of "did the trusted caller supply this?", shared by every place in
    this module that must tell a supplied value from an absent one — so no two of them can
    disagree about what counts as supplied. `None`, a blank/whitespace-only string and any
    non-string are all ABSENT, and absent always refuses at the point of use; there is no
    arm in which one of them means anything else.

    A VALIDITY test, never a normalisation: nothing here rewrites, trims or coerces the
    value, and every comparison in this module uses it exactly as it was given."""
    return isinstance(value, str) and bool(value.strip())


def _is_capability_identity(value: Any) -> bool:
    """True only for a usable capability identity: a non-empty, non-blank string.

    Both the join below and the gate's absent-identity refusal ask it here, so the two can
    never disagree about what counts as supplied. Note this is a VALIDITY test, not a
    normalisation: the join compares the value exactly as given."""
    return _is_supplied_string(value)


def _contract_disputes_owner(contract: Optional[OperationContract],
                             capability_id: Optional[str]) -> Optional[str]:
    """ONE decision, on its own: does this operation's own contract name a DIFFERENT
    capability than the one the trusted caller says is running? Returns the disputing claim
    when it does, and ``None`` when there is nothing to dispute.

    CORROBORATION, never selection. It is deliberately separate from the identity -> descriptor
    join next door, because they are two different questions and one function that answered
    both would make "which decision is this?" unanswerable from the call site. Nothing here
    looks anything up: the caller has already selected the principal by identity, and this only
    reports a disagreement.

    QUANTIFIED OVER THE CONTRACTS THAT DECLARE AN OWNER, never over every registered contract.
    Claiming no owner is the ordinary state of a baseline contract that belongs to no
    operator-built capability, so a rule that demanded a claim would refuse on every freshly
    built system, including this gate's own fixtures. A blank claim reads as no claim, by
    `_is_supplied_string` — the one spelling of "supplied" this module uses everywhere — so
    there is no second, differently-worded notion of "malformed" to drift away from it.

    RETURNING THE DISPUTING CLAIM RATHER THAN A BOOL IS LOAD-BEARING, not a convenience for
    the refusal's wording — it is what makes the dangerous widening of the rule above
    self-neutralising. A widened form ("refuse unless the contract names an owner") returns
    `contract_owner`, and for the unowned baseline contract that widening would wrongly catch,
    `contract_owner` is `None`, which the call site already reads as *no dispute*. Change this
    to a bool or to a sentinel and that property is gone: the widened predicate then returns
    True on every freshly built system and refuses 10 of 10 shipped contracts. Nothing in this
    repo type-checks the return, so this sentence is where a later refactor is warned.

    It lives OUTSIDE `evaluate_write_gate` on purpose, and that is load-bearing rather than
    tidy: the structural guard that keeps the identity comparison spelled once reads the
    FUNCTION a comparison sits in, so a decision written inline in the gate body forces that
    guard's list to be widened to accommodate it, and a widened list no longer catches the next
    one."""
    contract_owner = contract.capability_id if contract is not None else None
    if _is_supplied_string(contract_owner) and contract_owner != capability_id:
        return contract_owner
    return None


def _matching_entries(descriptor_set: Sequence[Dict[str, Any]], capability_id: Optional[str],
                      risk_class: str) -> List[Dict[str, Any]]:
    """THE capability -> descriptor join, in ONE place, shared by all three lookups below.

    An entry matches when BOTH legs hold:

      * ``entry["id"] == capability_id`` — the capability's own declared identity, supplied
        by the trusted caller. It is deliberately NOT the operation's ``surface``: a surface
        names the external PLACE a write lands, several capabilities can legitimately write
        to one place, and ``Operation.surface`` is a plain caller-supplied string. Selecting
        a capability's descriptor by surface therefore lets one capability's acceptance cover
        another capability's operation. The entry's human ``name`` is NOT an identity alias
        either — it is a free-form operator-facing label and nothing keeps it unique.
      * ``entry["risk_class"] == risk_class`` — the op's EFFECTIVE risk class. An acceptance
        or declaration recorded at a different risk level does not carry over.

    BOTH legs are required, and ambiguity is judged on the pair. A rule keyed on
    ``risk_class`` alone would fire on the ordinary shape of a descriptor set — distinct
    capabilities sharing one risk class is normal and expected — and would refuse every
    deployment that has more than one capability at the same risk level.

    An absent, blank or non-string identity matches NOTHING: there is no fallback arm and
    no derivation from the operation. Callers refuse on the empty result."""
    return [e for e in _entries_claiming_identity(descriptor_set, capability_id)
            if e.get("risk_class") == risk_class]


def _entries_claiming_identity(descriptor_set: Sequence[Dict[str, Any]],
                               capability_id: Optional[str]) -> List[Dict[str, Any]]:
    """The IDENTITY leg of the join above, on its own and spelled exactly once.

    It is a leg, never a selection: nothing authorizes on this list, and the only caller
    that reads it without the risk_class leg is the DIAGNOSIS in
    `_select_capability_entry`, which uses it to say which risk classes an id is recorded
    at. It is factored out precisely so the id comparison keeps living in one function --
    a second spelling of an authorization join's own comparison is the defect shape this
    package pays for most often, and writing the diagnosis inline would have created one.

    An absent, blank or non-string identity claims NOTHING."""
    if not _is_capability_identity(capability_id):
        return []
    return [e for e in descriptor_set or ()
            if isinstance(e, dict) and e.get("id") == capability_id]


@dataclass(frozen=True)
class _EntrySelection:
    """A descriptor lookup's answer: the entry, or WHICH condition refused it.

    The lookups below used to return `Optional[dict]`, so four different situations — no
    descriptor for this capability at all, one recorded at a different risk class, two
    claiming the same identity, and one that matched but declares something else — all
    arrived at the caller as the same `None` and were rendered as one sentence. An
    operator who made the single change that sentence named re-ran and read the same
    sentence back, with nothing in it to say the change had had any effect. This carries
    the answer instead of discarding it, so the caller re-derives no predicate of its own.

    entry:     the selected entry, or None. `entry is None` is the refuse condition and it
               is decided in exactly the same place, on exactly the same rule, as before.
    condition: the token naming which condition refused (None when `entry` is set).
    diagnosis: the operator-facing sentence saying what was found INSTEAD.
    repair:    the operator-facing sentence saying what to do about it — and it must be a
               step that, performed as written, actually clears this refusal.
    facts:     typed values for the refusal's `detail`, so a caller reads them rather than
               parsing them back out of the prose.
    """
    entry: Optional[Dict[str, Any]] = None
    condition: Optional[str] = None
    diagnosis: str = ""
    repair: str = ""
    facts: Optional[Dict[str, Any]] = None

    def detail_facts(self) -> Dict[str, Any]:
        return dict(self.facts or {})


def _select_capability_entry(descriptor_set: Sequence[Dict[str, Any]],
                             capability_id: Optional[str],
                             risk_class: str) -> _EntrySelection:
    """The ONE descriptor entry a capability is authorized against, or which condition
    stopped one being selected.

    Zero matches select nothing. TWO OR MORE select nothing — never a first-wins pick: if
    two entries claim one identity at one risk class the descriptor set cannot say which is
    authoritative, so nothing is selected and the caller refuses. Silence refuses; it never
    resolves to whichever entry happens to be listed first.

    The SELECTION RULE is unchanged and still lives only in `_matching_entries`: exactly
    one match selects, anything else does not. What is new is that the not-selected cases
    say which one they are. Zero matches is split in two — the id appears nowhere in the
    descriptor set, versus it appears but only at other risk classes — because those two
    have different repairs and telling an operator the wrong one strands them."""
    matches = _matching_entries(descriptor_set, capability_id, risk_class)
    if len(matches) == 1:
        return _EntrySelection(entry=matches[0])
    if len(matches) > 1:
        return _EntrySelection(
            condition=CONDITION_DESCRIPTOR_AMBIGUOUS,
            diagnosis=(
                f"{len(matches)} descriptor entries claim the id {capability_id!r} at "
                f"risk_class {risk_class!r}, so the descriptor set cannot say which one "
                "authorizes this write, and nothing is selected rather than the first "
                "one being picked."),
            repair=(
                "Repair: remove entries from the descriptor set until exactly one carries "
                f"this id at risk_class {risk_class!r}."),
            facts={"matching_entry_count": len(matches),
                   "capability_id": capability_id})
    # Zero matched on the id+risk_class pair. Look at the id leg ALONE to tell the two
    # zero-match situations apart. This is a DIAGNOSIS, never a second selection rule:
    # nothing below can select an entry, and the id-only list is used only to say what
    # risk classes this id is recorded at.
    if not _is_capability_identity(capability_id):
        # The identity itself was absent/blank/non-string. The gate refuses on that before
        # any lookup runs, so this arm is only reachable by a direct caller of the lookup.
        return _EntrySelection(
            condition=CONDITION_CAPABILITY_IDENTITY_ABSENT,
            diagnosis=("no capability identity was supplied, so no descriptor entry can "
                       "be selected."),
            repair=("Repair: the trusted caller must pass the running capability's "
                    "identity; it is never derived from the operation."))
    by_id = _entries_claiming_identity(descriptor_set, capability_id)
    if not by_id:
        return _EntrySelection(
            condition=CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            diagnosis=(
                f"no capability descriptor in this project carries the id "
                f"{capability_id!r} at all, so there is nothing recording what this "
                "capability is allowed to do."),
            repair=(
                "Repair: this capability has to be registered before it can write "
                "anything. Registration lands its descriptor through the capability-"
                "registration step, which is the only thing that writes that file — it "
                "is never hand-edited."),
            facts={"capability_id": capability_id})
    recorded = sorted({str(e.get("risk_class")) for e in by_id})
    return _EntrySelection(
        condition=CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
        diagnosis=(
            f"this project's descriptor for {capability_id!r} is recorded at risk_class "
            f"{', '.join(repr(r) for r in recorded)}, and this operation is classified "
            f"{risk_class!r}. A descriptor authorizes only the risk class it was recorded "
            "at; one recorded at a different level does not carry over."),
        repair=(
            f"Repair: either re-declare this capability at {risk_class!r} — the class the "
            "operation's own contract gives it — or, if the recorded class is the right "
            "one, correct that contract. The two have to name the same class."),
        facts={"capability_id": capability_id,
               "required_risk_class": risk_class,
               "recorded_risk_classes": recorded})


def _entry_is_accepted(entry: Dict[str, Any]) -> bool:
    """THE one answer to "is this ALREADY-SELECTED descriptor entry accepted?"

    Deliberately takes an entry and not a descriptor set, so asking it cannot re-run a
    selection. Both live lookups below select ONCE and then ask this; neither infers
    acceptance from the other's selection, and neither selects twice.
    """
    return entry.get("accepted") is True


def _covering_entry(descriptor_set: Sequence[Dict[str, Any]], capability_id: Optional[str],
                    risk_class: str) -> _EntrySelection:
    """Return the accepted descriptor entry that COVERS this capability, or which
    condition stopped one being selected.

    Covering requires all of: the shared identity+risk_class join selects exactly one entry
    (`_select_capability_entry`); and that entry's `accepted` is exactly True (an entry that
    is merely declared does not cover a live write). Anything short of a full match => not
    covered => refuse live. The rule is unchanged; only the not-covered answer now says
    WHICH of the four conditions produced it.

    Takes the capability identity, never the Operation: this lookup answers a question about
    a CAPABILITY, and the operation carries no capability identity of its own."""
    selection = _select_capability_entry(descriptor_set, capability_id, risk_class)
    if selection.entry is None:
        return selection
    if not _entry_is_accepted(selection.entry):
        return _EntrySelection(
            condition=CONDITION_CAPABILITY_NOT_ACCEPTED,
            diagnosis=(
                f"this project's descriptor for {capability_id!r} at risk_class "
                f"{risk_class!r} is DECLARED but has not been accepted, and only an "
                "accepted phase authorizes a live write."),
            repair=(
                "Repair: keep running against the declared test target until a covering "
                "phase is accepted through the acceptance ceremony. An accepted phase "
                "authorizes only the declared bounded-test actions, never blanket live "
                "mutation."),
            facts={"capability_id": capability_id})
    return selection


def _declared_entry(descriptor_set: Sequence[Dict[str, Any]], capability_id: Optional[str],
                    risk_class: str, target: str,
                    *, require_accepted: bool = False) -> _EntrySelection:
    """Return the DECLARED descriptor entry covering this capability for a LIVE_BOUNDED test
    `target`, or which condition stopped one being selected. Distinct from `_covering_entry`:
    a separate lookup, not a conditional weakening of it — leaking the accepted-live path
    would be a drift risk.

    Same shared identity+risk_class join as `_covering_entry` (`_select_capability_entry`),
    but:
      (a) does NOT require `accepted` — a LIVE_BOUNDED write is exactly the PRE-acceptance
          mechanism (a declared capability, not an accepted one).
      (b) additionally requires that the entry DECLARE this exact `target`, through one of two
          independent, positive declarations. Both are exact string equality against a single
          validated string; neither is a collection, and neither is a fallback for the other:

            * `declared_test_target == target` — the capability's ordinary declaration. An
              entry declared for 'copy' does not cover a 'bounded_sample' request, and vice
              versa.
            * TRIAL_DECLARATION_KEY == TRIAL_TARGET, when `target` IS TRIAL_TARGET — the
              ADDITIVE trial declaration. A capability may declare more than one intent: it
              may be trialled AND keep whatever ordinary test target its operator already
              chose. The second declaration never overwrites or reinterprets the first.

          The trial key is honoured ONLY for TRIAL_TARGET and only when it holds exactly that
          value, so it can never cover a different live-bounded target: a descriptor carrying
          TRIAL_DECLARATION_KEY = 'bounded_sample' declares nothing at all.

      ABSENCE REFUSES on both legs. A descriptor written before the trial declaration existed
      carries neither key, matches on `declared_test_target` alone exactly as it always did,
      and CANNOT thereby acquire a trial intent it never declared.

    Returns an `_EntrySelection`: the entry, or which of the four conditions refused it.
    The declaration leg is the one this task exists for — an operator told only that the
    capability "is not declared for this target" cannot tell whether the entry is missing,
    recorded at another risk class, duplicated, or simply declaring something else, and the
    repair is different in every case."""
    selection = _select_capability_entry(descriptor_set, capability_id, risk_class)
    if selection.entry is None:
        return selection
    entry = selection.entry
    declared_for_target = (
        entry.get("declared_test_target") == target
        or (target == TRIAL_TARGET and entry.get(TRIAL_DECLARATION_KEY) == TRIAL_TARGET))
    if declared_for_target:
        if not require_accepted:
            return selection
        # ONE SELECTION, and this comment replaces one that was wrong. It read: "`_covering_entry`
        # owns 'is this entry accepted?' and is asked ... the ONLY thing that call can add is the
        # acceptance check." Calling `_covering_entry` here ran `_select_capability_entry` a
        # SECOND time, so on a mutable Sequence the declaration and the acceptance could be
        # satisfied by DIFFERENT snapshots -- an accepted entry that declares something else
        # authorizing a target an unaccepted entry declared. Reproduced by a reviewer against a
        # stateful sequence; the disk loader returns a plain list, so the shipped path was
        # stable, but the gate's signature accepts any Sequence and the claim was unsound.
        #
        # The decision is still not re-implemented: `_entry_is_accepted` is the one answer, and
        # it takes an ENTRY, so asking it cannot re-select. `_covering_entry` asks the same
        # function about its own selection.
        if _entry_is_accepted(entry):
            return selection
        return _EntrySelection(
            condition=CONDITION_LIVE_BOUNDED_NOT_ACCEPTED,
            diagnosis=(
                f"this project's descriptor for {capability_id!r} declares {target!r}, but "
                "this capability has not been approved for live use. A run at this target "
                "writes to the real outside system and LEAVES THE CHANGE THERE, so it is "
                "not something a capability can authorize for itself by declaring it."),
            repair=(
                "Repair: every step of it already exists. 1) Record that this capability may "
                "be TRIALLED, in the operator's own words: 'python3 "
                "agents/lib/external_write/capability_registration.py "
                "--record-trial-declaration' with the capability's id and "
                "'--operator-approval' followed by those words. This is ADDITIVE -- it does "
                f"not replace the {target!r} target already chosen. 2) Run the trial, which "
                "makes the change and puts it back and is the only thing that produces the "
                "evidence approval needs. 3) Take the operator's approval through the "
                f"acceptance ceremony. 4) Ask for the {target!r} run again. Approval is what "
                "this refusal is about, and it is the only thing these steps remove; a run "
                "still has to satisfy every other requirement it always had -- a limit on how "
                "much it may change, and a durable record of how much it has used. If one of "
                "those is missing the next refusal will name it. If this capability cannot "
                "undo its own writes one at a time, the trial will say so, and there is no "
                "approved route for it to change real data until it can."),
            facts={"capability_id": capability_id, "requested_test_target": target})
    declared = entry.get("declared_test_target")
    if isinstance(declared, str) and declared:
        found = f"declares its test target as {declared!r}"
    else:
        found = "declares no test target at all"
    return _EntrySelection(
        condition=CONDITION_TEST_TARGET_NOT_DECLARED,
        diagnosis=(
            f"this project's descriptor for {capability_id!r} at risk_class "
            f"{risk_class!r} {found}, and this operation asks for {target!r}. A "
            "live-bounded write runs only against a target the capability itself "
            "declares."),
        repair=(
            f"Repair: declare {target!r} for this capability, or run it against the "
            "target it already declares."),
        facts={"capability_id": capability_id,
               "declared_test_target": declared,
               "requested_test_target": target})


def _recorder_can_repair(condition: Optional[str]) -> bool:
    """True when the trial-declaration recorder would actually clear this condition.

    The recorder joins on the descriptor entry's `id` alone, so it can add a declaration
    to any entry that exists — whatever risk class it is recorded at, and however many
    there are. It has nothing to add to when NO entry carries the id, and refuses. Naming
    a command that will turn the operator away is a worse dead end than the one this whole
    change exists to close, so the sentence is withheld in exactly that case and rendered
    in every other."""
    return condition != CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET


def _effective_cap(contract: Optional[OperationContract],
                   covering: Optional[Dict[str, Any]]) -> Optional[int]:
    """Effective blast-radius cap = the SMALLEST of the caps present (the per-capability
    descriptor cap may override the contract default DOWNWARD, never upward). Returns
    None only when neither a contract cap nor a descriptor cap is set."""
    caps: List[int] = []
    if contract is not None and isinstance(contract.blast_radius_cap, int) \
            and not isinstance(contract.blast_radius_cap, bool):
        caps.append(contract.blast_radius_cap)
    if covering is not None:
        dc = covering.get("blast_radius_cap")
        if isinstance(dc, int) and not isinstance(dc, bool):
            caps.append(dc)
    return min(caps) if caps else None


def resolve_effective_cap(op: Operation,
                          descriptor_set: Optional[Sequence[Dict[str, Any]]] = None,
                          *, capability_id: Optional[str] = None) -> Optional[int]:
    """Public accessor: the effective blast-radius cap for `op` — the contract's
    default `blast_radius_cap`, overridden DOWNWARD by matching descriptor entries'
    caps if any are present (same "smallest of the caps present" rule as
    `_effective_cap`, used internally by the live-enforcement funnel below).

    Adapter dispatch (adapters.py) reuses this to count a registered adapter's
    planned `len(effect_units)` against the SAME cap value the invocation-level gate
    would use — independently of, and BEFORE, that per-invocation ledger enforcement,
    which counts one Operation as one slot regardless of how many effect units it
    fans out to (the fan-out gap this exists to close).

    `capability_id` is the running capability's own identity, supplied by the
    trusted caller — the SAME join the gate's two authorization lookups use
    (`_matching_entries`), so a cap and an authorization can never be resolved
    against different capabilities. Matching is lenient on purpose in one respect
    only: it considers EVERY entry the join returns, WITHOUT requiring `accepted`
    or a declared_test_target match — a cap value is not an authorization
    decision, so it is not gated the way `_covering_entry`/`_declared_entry` are.
    Fail-safe: if more than one entry matches, the SMALLEST cap across ALL of them
    wins (never the first match) — the same "smallest cap wins" convention
    `_effective_cap` establishes for the contract-vs-single-entry case, applied
    here across every matching entry so a too-permissive cap can never be silently
    selected. With no identity supplied the join returns nothing, so no
    per-capability override can be selected and the contract's own default stands
    — an override is never applied to a capability that was not identified.
    Returns None only when neither a contract cap nor any matching descriptor cap
    is configured."""
    contract = get_contract(op.op_kind)
    risk_class = _effective_risk_class(contract)
    ds = load_descriptor_set() if descriptor_set is None else descriptor_set
    matches = _matching_entries(ds, capability_id, risk_class)
    if not matches:
        return _effective_cap(contract, None)
    caps = [c for c in (_effective_cap(contract, e) for e in matches) if c is not None]
    return min(caps) if caps else None


def _enforce_live_funnel(op: Operation, risk_class: str, contract: Optional[OperationContract],
                         entry: Dict[str, Any], n_units: int = 1, *,
                         bound_surface: Optional[str],
                         policies: WritePolicies) -> GateDecision:
    """The SHARED live-enforcement funnel: the recovery floor, the mandatory
    blast-radius cap + ledger, and the irreversibility audit. Called by BOTH the LIVE path
    (`entry` from `_covering_entry`, accepted required) and the LIVE_BOUNDED path (`entry` from
    `_declared_entry`, accepted NOT required) — the only difference between the two callers is
    which lookup produced `entry`; every live bound past that point is identical (constraint:
    the LIVE_BOUNDED relaxation vs. LIVE drops ONLY `accepted:true`). Duplicating this logic
    across two branches was rejected as a drift risk.

    n_units: the number of discrete effect units THIS operation plans to apply — 1 for
    the legacy field-write path and every existing caller (default, backward-compatible), or
    `len(adapter.plan(op.params))` for a registered adapter (adapters.py hoists that pure
    plan() call above the gate to compute it). The window this function enforces is bounded in
    UNITS across the ledger's lifetime, not in invocation count: a single multi-unit operation
    consumes `n_units` slots, so a session of many multi-unit invocations cannot slip past the
    cap by counting each invocation as one slot regardless of its fan-out (the per-op cap
    stays independent and unchanged — this is the separate AGGREGATE bound).

    bound_surface: the surface the RUNNING capability itself DECLARES, supplied by the
    trusted caller that read it off that capability's own module. Required here and
    nowhere else, because this is the branch that authorizes a live write against
    that capability's own descriptor — see the surface-binding check that opens the
    body."""
    # SURFACE BINDING, and it comes first because everything below it authorizes a
    # live write against the descriptor selected for this capability.
    #
    # ★ WHY THE STATED REASON CHANGED. This check arrived to protect the ledger KEY:
    # the count a limit was enforced against used to be filed under
    # f"{op.surface}::{op.op_kind}", so an operation naming a different surface
    # reserved against a fresh key whose consumed count was zero and the limit
    # restarted. THAT KEY NO LONGER EXISTS — the window holds one counter named by
    # the window id alone — so the key-integrity reason is spent and is not left
    # standing as a rationale that no longer holds.
    #
    # THE CHECK IS KEPT, AND ON ITS OWN MERITS. Removing the defect it was written
    # for would otherwise remove a guard that is load-bearing for a second reason:
    # the descriptor this branch authorizes against, and the per-operation limit it
    # carries, were granted to a capability for the outside system that capability
    # DECLARES it works on. An operation naming some other system would be
    # authorized by, and counted against, a grant that was never about that system.
    # So the operation's surface is required to be the one the running capability
    # declares, and `bound_surface` is that declared value: obtained from the
    # capability module the trusted identity selected, NEVER from the operation. Two
    # values supplied by the same code would compare equal by construction and
    # establish nothing.
    #
    # Until the descriptor join became identity-selected, the join itself held the
    # surface — both lookups required it to equal a descriptor entry's id or name, so
    # an arbitrary surface selected no entry and was refused. Nothing holds it now
    # except this.
    #
    # ABSENCE REFUSES. There is no fallback arm and specifically no `bound_surface or
    # op.surface`, which would compare the operation against itself. Optional in the
    # SIGNATURE only, so that the branches deciding BEFORE the ledger is reached — an
    # isolated copy, a dry-run preview, any ungated op_kind — are untouched by a value
    # they never consult.
    #
    # VALIDATED, NEVER NORMALISED: nothing here trims, folds or rewrites either side.
    # `op.surface` is a field of the operation's canonical representation, i.e. it is
    # inside the digest an approval receipt is bound to, so rewriting it would invalidate
    # receipts already minted and break replay of an already-released system.
    if not _is_supplied_string(bound_surface):
        return _refuse(
            "live gated op refused: nothing said which outside system the capability "
            "that is running writes to. Permission for this kind of change, and the "
            "limit that comes with it, were granted to this capability for the "
            "outside system it says it works on — so without that, this write cannot "
            "be checked against the right permission and is refused rather than "
            "checked against the wrong one. Fix step: the trusted "
            "caller must pass the running capability's own declared surface; it is "
            "never taken from the operation, because the code that builds an operation "
            "would then be checking its own answer.",
            condition=CONDITION_BOUND_SURFACE_ABSENT,
            op_kind=op.op_kind, risk_class=risk_class)
    if op.surface != bound_surface:
        return _refuse(
            f"live gated op refused: this operation writes to {op.surface!r}, but the "
            f"capability that is running declares it works on {bound_surface!r}. "
            "Permission for this kind of change, and the limit that comes with it, "
            "were granted to this capability for the outside system it declares, so "
            "an operation naming a different one would be allowed by a permission "
            "that was never about that system. Fix step: this capability needs to be "
            "rebuilt so that what it "
            "proposes names the outside system it declares — or, if it genuinely works "
            "on that other system, so that it declares that one. Nothing was changed.",
            condition=CONDITION_BOUND_SURFACE_MISMATCH,
            op_kind=op.op_kind, risk_class=risk_class, surface=op.surface,
            bound_surface=bound_surface)

    # Recovery floor — NON-GRADUATING for standing_automation: a live standing_automation
    # op requires a recovery profile on its entry, and NO autonomy/maturity signal can waive it
    # (there is no such parameter on this gate — the floor is structural, not narrated).
    if risk_class == "standing_automation":
        ref = entry.get("recovery_profile_ref")
        if not (isinstance(ref, str) and ref.strip()):
            return _refuse(
                "live standing_automation refused: the non-graduating recovery floor is not "
                "satisfied — the entry declares no recovery_profile_ref (a backup/recover "
                "path). Maturity graduates supervision, never this safety net.",
                condition=CONDITION_RECOVERY_PROFILE_ABSENT,
                op_kind=op.op_kind, risk_class=risk_class)

    # Blast-radius cap — deterministic, outside the LLM. MANDATORY for every
    # gated risk class on a live OR live-bounded write, not only irreversible_external — an
    # unbounded gated live write (live or live-bounded) is never permitted.
    effective_cap = _effective_cap(contract, entry)
    if effective_cap is None:
        return _refuse(
            "live gated op refused: no blast-radius cap could be determined (neither a "
            "contract default nor a per-capability descriptor cap). An unbounded gated live "
            "write is never permitted.",
            condition=CONDITION_BLAST_RADIUS_CAP_UNKNOWN,
            op_kind=op.op_kind, risk_class=risk_class)
    # THE RESERVATION IS NOT MADE HERE, and that is the collapse. This function
    # resolves the per-operation limit and hands it UP; the ONE transition that
    # checks it — together with the run's approved budget, against ONE counter,
    # incrementing once or not at all — runs in `evaluate_write_gate`'s tail.
    #
    # WHY UP RATHER THAN DOWN. This funnel is reached only by a GATED live or
    # live-bounded op. Five of the ten shipped op_kinds are `reversible_external`,
    # which the gate permits before target resolution, so it never reaches here at
    # all — and for those the run's approved budget is the only blast-radius bound
    # there is. A reservation placed in this function would silently stop bounding
    # them. The tail is the one place every permitted op passes through.
    #
    # The ledger's own absence is checked there too, for the same reason: a run
    # ceiling with no counter store to count against is as unenforceable as this
    # limit with none, and one refusal covers both.
    return GateDecision(permitted=True, operation_ceiling=effective_cap,
                        irreversible=(risk_class == FAIL_SAFE_RISK_CLASS),
                        policies=policies)


def _decide_write_gate(op: Operation, *, target: Optional[str] = None,
                       descriptor_set: Optional[Sequence[Dict[str, Any]]] = None,
                       n_units: int = 1,
                       paused_root: Optional[str] = None,
                       capability_id: Optional[str] = None,
                       bound_surface: Optional[str] = None,
                       project_root: Optional[str] = None) -> GateDecision:
    """THE AUTHORIZATION DECISION half of the pre-write gate: everything except the
    reservation. Returns a GateDecision whose permit carries the per-operation
    ceiling the live funnel resolved, for `evaluate_write_gate` below to check in
    ONE transition together with the run's approved budget. It consumes no ledger
    and takes none: a function that decided authorization AND reserved would be two
    decisions at one site, and the reservation has to happen where every permitted
    op passes — which is the wrapper, not here.

    n_units (default 1): the number of discrete effect units the calling operation plans
    to apply — threaded straight into `_enforce_live_funnel`'s unit-aware window. Defaults to 1
    so every existing direct caller (field-write ops, and every test/caller that predates this
    unit-aware window) is unaffected: 1 unit consumes exactly 1 window slot, byte-identical to
    the prior per-invocation behavior.

    capability_id (default None): the identity of the capability that is RUNNING, supplied
    by the trusted caller. It is what selects the capability's descriptor — the operation's
    `surface` no longer does, and never could: a surface names the external place a write
    lands, several capabilities may legitimately share one, and `Operation.surface` is a
    plain caller-supplied string. Optional in the SIGNATURE only, so callers that reach the
    isolated targets are unaffected; absence REFUSES at the point a descriptor would be
    selected (the live and live-bounded branches, step 4 below). There is no fallback arm:
    an absent, blank or non-string identity matches no entry and is never derived from the
    operation.

    bound_surface (default None): the surface the RUNNING capability itself DECLARES,
    supplied by the trusted caller that read it off that capability's own module. It is
    what the operation's `surface` must equal for an operation that reaches the shared
    live-enforcement funnel — the branch that authorizes a live write against this
    capability's own descriptor. Permission for the change, and the limit that comes
    with it, were granted to this capability for the outside system it declares, so an
    operation naming another one would be authorized by a grant that was never about
    that system. It is deliberately not obtainable from the operation: `op.surface` is a
    plain caller-supplied string, so comparing the operation against a value the same
    code supplied would establish nothing. Optional in the SIGNATURE only — absence
    REFUSES at the funnel, with no fallback arm — so the branches that decide BEFORE the
    ledger is reached (an isolated `copy`, a `dry_run` preview, any ungated op_kind) are
    unaffected by a value they never consult. Validated, never normalised: `op.surface`
    is inside the operation's approval digest.

    paused_root (F-55 B2, default None => PAUSED_MECHANISMS_DIR): the directory of
    per-mechanism pause-state JSON markers the emitted upgrade-reconcile step writes. Checked
    immediately after the read_only_local short-circuit (step 2 below) and before every other
    branch, so it covers every WRITE path — gated (copy/dry_run/bounded_sample/native_undo/live)
    AND the ungated reversible_external path — while a pure local read (step 2) can never be
    blocked by a write-pause or by a corrupt marker. SCOPE (disclosed, do not overclaim): this is
    a runtime check on the SANCTIONED external-write route only
    (run_enveloped_operation -> run_operation -> evaluate_write_gate). A caller reaching the
    adapter layer directly (_run_adapter_operation / an Adapter's own apply_one) bypasses this
    marker entirely — closing THAT bypass is a BUILD-TIME job (scan.py's CAPABILITY-zone bans),
    never this runtime check; see test_external_write_write_gate.py's boundary-documenting test.

    Order (each step fails safe):
      1. Resolve the contract + effective risk class (fail-safe classification).
      2. read_only_local => never trips (design §4.5): permit untouched.
      2.5. Paused op_kind deny-branch (F-55 B2): any op_kind named in the union of every
           readable paused-mechanisms marker's `paused_op_kinds` => refuse ("... is paused
           pending migration ..."). Any marker present but unreadable/malformed/wrong-shape =>
           refuse fail-closed (the true paused set cannot be computed). No markers / absent dir
           => fall through unchanged (byte-identical to pre-F-55-B2 behavior).
      3. Not gated (reversible_external, ungated) => permit untouched (byte-identical to the ungated path).
      4. Gated => resolve target: absent => refuse. Otherwise the resolved target falls into
         exactly one of three classes:
           - ISOLATED_TEST_TARGETS ('copy', 'dry_run') — no live blast radius. 'copy' permits
             only on a recognized test/copy surface (I1), else refuses; 'dry_run' permits
             unconditionally (no surface/cap/ledger/acceptance requirement — safe only because
             the adapter guarantees no client.write under dry_run).
         Both live classes below select a capability descriptor, so both first require
         the running capability's identity: absent => refuse (no descriptor can be
         selected, and it is never derived from the operation). Both then reach the
         shared live-enforcement funnel, which additionally requires `bound_surface`
         and refuses unless `op.surface` equals it — a free surface would be a write
         authorized by a grant made about a different outside system.
           - LIVE_BOUNDED_TEST_TARGETS ('bounded_sample', 'native_undo') — a real live write to
             a bounded subset of the live resource. Requires a DECLARED (not necessarily
             accepted) descriptor entry whose declared_test_target exactly matches, then runs
             the SAME live-enforcement funnel as an accepted live write (recovery floor +
             mandatory blast-radius cap + ledger).
           - LIVE_TARGET ('live') — requires a covering ACCEPTED descriptor entry, then the
             same live-enforcement funnel.
         Any other resolved value => refuse (unrecognized target).
    """
    # NO CLOCK HERE. This half decides and refuses; nothing it emits is
    # timestamped. The one clock-stamped artifact the gate produces -- the
    # irreversibility acknowledgement -- is written by the reserve transition,
    # after the reservation whose count it reports, so the clock belongs there.
    contract = get_contract(op.op_kind)
    risk_class = _effective_risk_class(contract)

    # (2) read_only_local NEVER trips — but ONLY when explicitly classified so (an absent
    # risk_class resolved to FAIL_SAFE_RISK_CLASS above, so it can never reach this branch).
    if risk_class == READ_ONLY_LOCAL:
        return _PERMIT

    # (2.5) F-55 B2 — paused op_kind deny-branch. Deliberately placed HERE: after the
    # read_only_local short-circuit (a write-pause, and a fail-closed refusal on a corrupt
    # marker, must NEVER block a pure local read) and BEFORE the `gated` computation below, so
    # every WRITE path — every gated class (copy/dry_run/bounded_sample/native_undo/live) AND
    # the ungated reversible_external path — still passes through this check (they all fall
    # through to here). SCOPE: this is enforced only on the SANCTIONED route
    # (run_enveloped_operation -> run_operation -> evaluate_write_gate); a caller reaching the
    # adapter layer directly bypasses it — that bypass is closed at BUILD time by scan.py, not
    # here (see this module's docstring for the full disclosure).
    resolved_paused_root = paused_root if paused_root is not None else PAUSED_MECHANISMS_DIR
    holds = _load_capability_holds(resolved_paused_root)
    if holds is None:
        return _refuse(
            "gated operation refused: a paused-mechanisms marker exists but could not be read "
            "(unreadable, malformed JSON, or the wrong shape) — the true set of paused op_kinds "
            "cannot be computed, so this write is refused rather than risk missing an active "
            "pause",
            condition=CONDITION_PAUSED_MARKER_UNREADABLE,
            op_kind=op.op_kind)
    # A HOLD IS THE HELD CAPABILITY'S, NOT THE OPERATION KIND'S. The decision -- including
    # the absent-identity keystone -- lives in `_hold_refusal_condition`, one narrow
    # function, for the reason that function's own docstring gives.
    _hold_condition = _hold_refusal_condition(
        holds, op.op_kind, _ledger_held_op_kinds(project_root))
    if _hold_condition is not None:
        # THE CONDITION ONLY, AND NO REPAIR -- because this branch cannot know which
        # repair is true, and it used to name one that was false.
        #
        # THE DECISION IS A MEMBERSHIP TEST AND NOTHING MORE: `op.op_kind` against
        # `paused_op_kinds`, the UNION of every marker's op_kind strings. (`op` is of
        # course in scope -- the message interpolates its op_kind one line down -- but no
        # capability id, no marker and no pause CLASS reaches this decision, and the
        # union is deliberately coarse: a disclosed bound, ruled correct twice.) So the
        # sentence this emits is byte-identical for a consent-class pause -- an approval
        # withdrawn or gone stale, which has NO route back to running by design -- and
        # for a contract-class one, where repair-then-re-accept is the way back WHEN the
        # marker records the build-time causes to re-derive the repair from. That
        # precondition is not a formality: neither of the two markers on the one real
        # operator estate records any, so even the half of the old sentence that was
        # true in principle was false there in practice. It used to end
        # "(run the rebuild-paused-capability flow to repair and
        # re-accept it before it runs live again)", which is a universal that is true for
        # the second and false for the first, and false for every paused capability on
        # the one real operator estate measured.
        #
        # Naming the repair needs the class, and the class is not here: it is on the
        # migration-queue entry. `capability_health.overall_status` reads that entry and
        # renders the exit per capability (`paused_capability_exit`), which is the field
        # to relay. Do not restore a repair clause here -- a second, class-blind opinion
        # about the way out is exactly what was removed.
        #
        # Note what did NOT change: the condition token, the detail keys, the branch
        # position (still ahead of target resolution, so a trial write is refused exactly
        # as a live one is), and the refusal itself.
        return _refuse(
            f"gated operation refused: op_kind {op.op_kind!r} is paused pending migration",
            condition=CONDITION_OP_KIND_PAUSED,
            op_kind=op.op_kind, paused=True)

    # (3) WHAT DOES THIS OP REQUIRE?  Three policies, derived in ONE place, from
    # the contract AND the effective target together. This used to be a single
    # `gated` boolean, and collapsing three questions into one word is what let a
    # reversible live write escape accounting: the boolean answered "does this
    # need an approved capability behind it?" and was then used to answer "does
    # anything have to count this write?", which is a different question.
    #
    # The target is resolved HERE, once, and reused by step 4 below — the policies
    # must be derived from the same resolution the branches act on, not from a
    # second call that could disagree with it.
    resolved = _resolve_target(op, target)
    policies = _write_policies(contract, risk_class, resolved)

    # ROUTING IS ON THE RISK VOCABULARY, NEVER ON THE POLICIES — and the reason is
    # a fail-open this very change nearly introduced. `requires_live_authority` is
    # target-conditional, so a high-risk op carrying NO target signal computes it
    # False; routing on that would have let exactly the operation the
    # absent-target refusal exists to catch fall through to a permit. The
    # policies DESCRIBE what a permitted op owes; `_is_high_risk` DECIDES which
    # path it takes.
    if not _is_high_risk(contract, risk_class):
        if not policies.requires_durable_accounting:
            # Reaches no live resource. Byte-identical to the previous behaviour.
            return _PERMIT
        # A live or live-bounded write in the reversible class. It resolves no
        # DESCRIPTOR cap because it selects no descriptor — but a cap declared on
        # its own contract is a real limit that was previously resolved nowhere at
        # all, because the only resolver ran inside the funnel this branch returns
        # before reaching. Resolve it from the contract alone (there is no entry to
        # override it downward) and hand it to the one reserve transition, which
        # refuses when neither this nor a run's approved budget exists.
        return GateDecision(permitted=True,
                            operation_ceiling=_effective_cap(contract, None),
                            irreversible=risk_class == FAIL_SAFE_RISK_CLASS,
                            policies=policies)

    # (4) Live-authority path — target resolution already done above.
    if resolved is None:
        return _refuse(
            "gated operation refused: no target signal — a high-risk op must declare its "
            "target (a declared test target, or an affirmative live target); it never "
            "defaults to live",
            condition=CONDITION_TARGET_ABSENT,
            op_kind=op.op_kind, risk_class=risk_class)

    if resolved in ISOLATED_TEST_TARGETS:
        if resolved == "copy":
            # I1 (unchanged/byte-identical): a declared 'copy' target is a caller ASSERTION;
            # it is honored ONLY when the op's surface is a recognized test/copy surface. A
            # copy claimed on a live (non-test) surface must NOT permit — client.write would
            # otherwise hit the live record. Fail-safe: bind the target claim to where the
            # write physically lands.
            if not is_test_surface(op.surface):
                return _refuse(
                    f"gated operation refused: target {resolved!r} is a declared test target "
                    f"but the surface {op.surface!r} is not a recognized test/copy surface — a "
                    "test-target claim on a live surface is never honored (the write would hit "
                    "the live record). Route the operation to a copy/bounded test surface, or "
                    "declare the affirmative live target and satisfy the accepted-phase gate.",
                    condition=CONDITION_COPY_TARGET_ON_LIVE_SURFACE,
                    op_kind=op.op_kind, risk_class=risk_class, surface=op.surface)
            # Copy against a recognized test/copy surface — always allowed, acceptance-
            # independent, no live blast radius, so no cap and no ledger required.
            return _PERMIT

        # resolved == "dry_run": permit UNCONDITIONALLY — no surface, cap, ledger, or
        # acceptance requirement. This permit is SAFE ONLY because a separate task's adapter
        # (run_operation) guarantees a dry_run op never reaches client.write: THIS gate
        # authorizes the intent, the ADAPTER enforces no-mutation. If that adapter guarantee
        # were ever removed, this unconditional permit would become a live-write hole.
        return _PERMIT

    # Both remaining classes (LIVE_BOUNDED and LIVE) select a capability descriptor, and a
    # descriptor can only be selected by the identity of the capability that is RUNNING.
    # Refuse HERE — at the point the decision exists — rather than at the entrypoint: the
    # isolated targets above permit before any descriptor is looked at, so refusing them for
    # a missing identity would block a preview that selects no descriptor at all. Absence
    # refuses; there is no fallback arm and nothing is derived from the operation.
    if resolved in LIVE_BOUNDED_TEST_TARGETS or resolved == LIVE_TARGET:
        if not _is_capability_identity(capability_id):
            return _refuse(
                "gated operation refused: the running capability's identity was not supplied "
                "to the gate, so no capability descriptor can be selected. A live or "
                "live-bounded write is authorized against the descriptor of the CAPABILITY "
                "that is running — never against the operation's surface, which is a plain "
                "caller-supplied string that several capabilities may legitimately share. "
                "Repair: the trusted caller must pass the running capability's identity; it "
                "is never derived from the operation.",
                condition=CONDITION_CAPABILITY_IDENTITY_ABSENT,
                op_kind=op.op_kind, risk_class=risk_class)

        # CORROBORATION. The identity above is what SELECTS; the call below only
        # cross-checks it, and it is a NAMED HELPER rather than an inline comparison so
        # that "which decision is this?" is answerable from this call site — and so that
        # the structural guard keeping the identity->descriptor join spelled once, which
        # reads the FUNCTION a comparison sits in, never has to be widened to accommodate
        # a second decision written in this body.
        #
        # The contract can never be the selector: it is declared by the very code being
        # authorized, and the registry is keyed by op_kind with last registration winning,
        # so two capabilities sharing an op_kind would leave whichever registered later
        # silently owning both. Scope, the blank-claim rule and their reasons live in
        # `_contract_disputes_owner`'s own docstring, in one place.
        #
        # WHAT KEEPS A BLANKED CLAIM FROM BEING FREE, named precisely, because the
        # mechanism that carries it is not the one a reader would assume. Blanking a claim
        # moves the contract canon, and that is picked up at RECONCILE time, not at write
        # time. NAME THE COMPARED FIELD EXACTLY, because the obvious guess is wrong and
        # sends whoever repairs this next looking for a comparator that does not exist:
        # `lifecycle_state.acceptance_hash_is_stale` reads no contract hash at all. It
        # recomputes the `implementation_hash` — the digest that
        # `proof_hash.compute_implementation_hash` folds the contract canon into, under
        # its own `contract` separator — and finds it no longer matches the
        # `implementation_hash` recorded in the capability's own acceptance record;
        # `revoke_stale_acceptance` then sets `accepted` back to False and queues a
        # re-trial. The acceptance ceremony is the one that does compare a contract hash
        # proper, recomputing the canon and refusing a proof minted under the old value.
        # So the cost is a revoked acceptance on the next reconcile or
        # completion check — NOT a per-write detection. Nothing on this enveloped path
        # notices the edit as it happens, and this comment does not claim otherwise.
        #
        # Placed here, before either descriptor lookup, so no entry is ever selected for
        # a principal the operation's own contract disputes, and before anything is
        # reserved against the blast-radius ledger. This is one site covering both live
        # branches — the accepted-live lookup and the live-bounded one — because a
        # second copy of one authorization decision is how the two drift apart.
        contract_owner = _contract_disputes_owner(contract, capability_id)
        if contract_owner is not None:
            return _refuse(
                f"gated operation refused: the capability that is running is "
                f"{capability_id!r}, but this operation's own contract says it belongs "
                f"to {contract_owner!r}. Authorization is granted to a capability, so "
                "one capability's approval and one capability's limits must not cover "
                "another's work. Fix step: this capability needs to be rebuilt so that "
                "the operation it proposes is one of its own — or, if this work really "
                "does belong to it, so that the operation's contract names it. Rebuild it "
                "by re-running the wizard's capability code scaffold against this "
                "capability's own spec — 'python3 "
                '"${WIZARD_HOME:-$HOME/agent-wizard}/scripts/lib/capability_code_scaffold.py" '
                "--spec <this capability's spec> --project-root .' — the same command the "
                "add-capability and rebuild-paused-capability flows both run; it lives in "
                "the wizard's own home directory, not in this project. Changing "
                "which capability a contract names changes that operation's identity, "
                "so it has to be approved again afterwards. Nothing was changed.",
                condition=CONDITION_CONTRACT_OWNER_MISMATCH,
                op_kind=op.op_kind, risk_class=risk_class,
                capability_id=capability_id, contract_capability_id=contract_owner)

    if resolved in LIVE_BOUNDED_TEST_TARGETS:
        # A REAL live write to a bounded subset of the live resource (perform-then-revert for
        # native_undo; a bounded live sample for bounded_sample) — NOT surface-isolated, so it
        # runs the SAME live-enforcement funnel as an accepted live write. The only relaxation
        # vs. the accepted live path is dropping `accepted: true`: a DECLARED capability whose
        # declared_test_target exactly matches `resolved` suffices (accepted not required).
        ds = load_descriptor_set() if descriptor_set is None else descriptor_set
        declared = _declared_entry(ds, capability_id, risk_class, resolved,
                                   require_accepted=target_requires_acceptance(resolved))
        if declared.entry is None:
            trial_repair = ""
            if resolved == TRIAL_TARGET and _recorder_can_repair(declared.condition):
                # A refusal that names no repair is a state the operator cannot leave. The
                # trial declaration is ADDITIVE, so the repair never asks anyone to give up
                # the test target they already chose. It runs only on the operator's own
                # words: nothing here, and nothing in that command, decides for them.
                #
                # Deliberately renders NO fill-in blank for the operator's words. A blank
                # printed here is a blank that can be pasted back unedited, which would carry
                # this module's own text into a declaration as if an operator had written it.
                # The command's own usage text is where a blank belongs, next to the parser
                # that refuses it.
                # "And to declare the trial itself:" rather than a second "Repair:" --
                # the condition's own repair is already labelled that, and two clauses
                # under one label read as alternatives when they are in fact both needed.
                trial_repair = (
                    " And to declare the trial itself: a capability may declare that it "
                    "may be trialled IN ADDITION to "
                    "the test target it already declares — the existing declaration is kept, "
                    "not replaced. Record that declaration by running "
                    "'python3 agents/lib/external_write/capability_registration.py "
                    "--record-trial-declaration' with the capability's id, and "
                    "'--operator-approval' followed by the operator's own words approving it.")
            return _refuse(
                f"gated operation refused: capability not DECLARED for test target {resolved!r} "
                "— a LIVE_BOUNDED write requires a descriptor entry whose declared_test_target "
                f"exactly matches {resolved!r} at risk_class {risk_class!r}. A DECLARATION is "
                "always required; approval is required too for a target that leaves its change "
                "in place, and is deliberately NOT required for the supervised trial's own "
                f"target, which is what produces approval. What is on disk instead: "
                f"{declared.diagnosis} {declared.repair}{trial_repair}",
                condition=declared.condition,
                op_kind=op.op_kind, risk_class=risk_class, **declared.detail_facts())
        return _enforce_live_funnel(op, risk_class, contract, declared.entry,
                                    n_units=n_units, bound_surface=bound_surface,
                                    policies=policies)

    if resolved != LIVE_TARGET:
        return _refuse(
            f"gated operation refused: unrecognized target {resolved!r}; must be {LIVE_TARGET!r} "
            f"or a declared test target ({sorted(TEST_TARGETS)})",
            condition=CONDITION_TARGET_UNRECOGNIZED,
            op_kind=op.op_kind)

    # resolved == LIVE_TARGET — require a covering ACCEPTED descriptor phase.
    ds = load_descriptor_set() if descriptor_set is None else descriptor_set
    covering = _covering_entry(ds, capability_id, risk_class)
    if covering.entry is None:
        return _refuse(
            "live target refused: no covering ACCEPTED descriptor phase for this capability at "
            f"risk_class {risk_class!r}. What is on disk instead: {covering.diagnosis} "
            f"{covering.repair}",
            condition=covering.condition,
            op_kind=op.op_kind, risk_class=risk_class, **covering.detail_facts())

    return _enforce_live_funnel(op, risk_class, contract, covering.entry,
                                n_units=n_units, bound_surface=bound_surface,
                                policies=policies)


# ---------------------------------------------------------------------------
# THE ONE RESERVE TRANSITION
#
# One counter, both ceilings named, incremented once or not at all.
#
# WHY IT LIVES HERE AND NOT AT EITHER PLACE IT USED TO. There were two
# reservations for one operation, against the same window file, under two
# caller-selected keys: the run's approved budget, reserved by the enveloped run
# path before the gate; and the capability's per-operation limit, reserved inside
# the live funnel. Deleting the key leaves ONE counter, and one counter
# incremented twice for one operation charges 2n against ceilings sized for n —
# so the two sites had to become one. Neither of them could BE that one:
#
#   * the enveloped run path is above the gate, so a reservation there is the only
#     bound on an ungated op_kind (good) but leaves the trial path, which runs
#     under no envelope, with no per-operation limit at all — and leaves the gate
#     still accepting a `cap_ledger` it no longer enforces anything with, which is
#     a parameter that looks like a limit and is not one;
#   * the live funnel is below the ungated permit, so a reservation there enforces
#     the trial path (good) but silently stops bounding the five of ten shipped
#     op_kinds whose contract is `reversible_external` — for which the run's
#     approved budget is the ONLY blast-radius bound there is — and stops bounding
#     an isolated copy or a dry run under an envelope, which widens the standing
#     copy-target finding rather than leaving it alone.
#
# This tail is the one place EVERY permitted operation passes through, gated or
# not, and the one place both ceilings are known: the per-operation limit arrives
# on the decision from the funnel that resolved it, and the run's approved budget
# arrives from the envelope as `run_ceiling`.
# ---------------------------------------------------------------------------

def evaluate_write_gate(op: Operation, *, target: Optional[str] = None,
                        descriptor_set: Optional[Sequence[Dict[str, Any]]] = None,
                        cap_ledger: Optional[Any] = None,
                        clock: Optional[Any] = None,
                        n_units: int = 1,
                        paused_root: Optional[str] = None,
                        capability_id: Optional[str] = None,
                        bound_surface: Optional[str] = None,
                        run_ceiling: Optional[int] = None,
                        project_root: Optional[str] = None) -> GateDecision:
    """The deterministic pre-write gate: the authorization decision, then — for a
    permitted op — the ONE reserve transition. Returns a GateDecision; the caller
    returns the refusal immediately when not permitted, and merges `audit` into
    the success Result otherwise.

    `run_ceiling` (default None): the units this run's operator approval granted,
    read off the ceremony-minted envelope by the sanctioned run path and threaded
    down. None means no run is bounding this operation — a trial, a standing
    dry-run preview, a direct caller — NOT an unlimited one: the per-operation
    limit still applies wherever the funnel resolved one, and an operation with
    neither ceiling is one this gate does not cap, exactly as before.

    `cap_ledger`: the counter store the window's units are held in. Its ANNOTATION
    was `Optional[PersistentInvocationLedger]` and that was inaccurate rather than
    merely loose — the trial path passes a plain `InvocationLedger`, which is
    duck-compatible and not an instance of it. Widened to `Any` and described
    here instead, because the requirement this gate actually places on it is a
    DECLARED one (`WINDOW_DURABILITY`) and not a type: see the durability check
    below.

    Every other parameter is `_decide_write_gate`'s, unchanged; that function
    holds their documentation and the step order.
    """
    decision = _decide_write_gate(
        op, target=target, descriptor_set=descriptor_set, n_units=n_units,
        paused_root=paused_root, capability_id=capability_id,
        bound_surface=bound_surface, project_root=project_root)
    if not decision.permitted:
        return decision

    # A PREVIEW SPENDS NOTHING, and this is the one place that has to say so now
    # that there is one counter. A dry run is a preview of whether the real write
    # WOULD be permitted: the gate and the receipt check run in full, and the
    # adapter then returns before anything reaches the outside system. Nothing is
    # changed, so nothing is counted — otherwise previewing an operation can
    # refuse the operation being previewed, which is what happened when the two
    # reservations first became one.
    #
    # IT KEYS ON THE EFFECTIVE TARGET, so an operation on the copy-surface
    # convention resolves to `copy` however it was asked for and is NOT treated as
    # a preview here: a copy still consumes, exactly as it did when the run path
    # held the reservation. This narrows what is counted; it widens nothing.
    if resolve_effective_target(op, target) == DRY_RUN_TARGET:
        return decision

    ceilings: List[ReserveCeiling] = []
    if run_ceiling is not None:
        ceilings.append(ReserveCeiling(CEILING_RUN_APPROVAL, run_ceiling))
    if decision.operation_ceiling is not None:
        ceilings.append(ReserveCeiling(CEILING_OPERATION,
                                       decision.operation_ceiling))
    if not ceilings:
        # ★ NO CEILING AT ALL IS A REFUSAL WHEN THIS WRITE OWES ACCOUNTING, and
        # this branch is where an absent limit used to become an unlimited one.
        #
        # It previously returned permitted here unconditionally, defended as
        # preserving what the gate "did before for an ungated op_kind outside a
        # run". That is what was wrong with it: a live external change ran with no
        # limit of any kind and nothing counting it, and the only thing that made
        # the operation exempt was that its own contract called it reversible.
        # Reversibility describes what RECOVERY is possible after a mistake; it
        # does not decide whether a limit applies. An absent cap is not an
        # unlimited cap, and silence has to refuse.
        #
        # SCOPE, deliberately narrow so this cannot brick a working system: only
        # an operation whose EFFECTIVE target reaches the outside system's real
        # resource owes accounting. An isolated copy, a dry-run preview, a pure
        # local read, and an operation carrying no target signal at all all keep
        # the old behaviour exactly — they fall through to the return below.
        if decision.policies.requires_durable_accounting:
            return _refuse(
                "live change refused: nothing limits how much this operation "
                "could change. A change to the real outside system has to have a "
                "ceiling, and there is neither a limit declared for this kind of "
                "operation nor an approved budget for this run to count it "
                "against. Nothing was changed. Fix step: either run this through "
                "an approved run, which carries its own budget, or give this kind "
                "of operation a declared limit and approve the capability that "
                "performs it.",
                condition=CONDITION_ACCOUNTING_CEILING_ABSENT,
                op_kind=op.op_kind)
        # NOTHING TO ENFORCE, and that is a positive statement rather than a
        # default: this operation reaches no live resource, so it owes no count.
        # The reservation is skipped rather than made against an absent limit,
        # because reserving against no ceiling would write a count nothing ever
        # checks.
        return decision

    # NO COUNTER STORE AT ALL IS ITS OWN FINDING, and it is answered FIRST. "There
    # is no record" and "the record will not survive this program" are different
    # things, with different sentences and different repairs: telling a caller that
    # supplied nothing that its record "is being kept only for as long as this one
    # run" describes a record that does not exist, and hands it a repair — stop
    # supplying your own — addressed to something it never did.
    if cap_ledger is None:
        return _refuse(
            "live gated op refused: no invocation ledger supplied, so the "
            f"blast-radius limit ({min(c.limit for c in ceilings)}) cannot be "
            "enforced. Refusing rather than running an untracked gated action.",
            condition=CONDITION_LEDGER_ABSENT,
            op_kind=op.op_kind,
            blast_radius_cap=min(c.limit for c in ceilings))

    # THE COUNTER STORE MUST OUTLIVE THE INVOCATION ON A LIVE WRITE, and this is
    # the check for it. `run_enveloped_operation` accepts a caller-supplied
    # `cap_ledger` and uses whatever it is handed, so an agent-authored caller can
    # supply a process-local counter on a live target and the limit restarts on
    # every invocation. That is the reset defect one layer out from the one the
    # persistent window exists to close: not a caller-controlled KEY but a
    # caller-controlled counter STORE.
    #
    # IT KEYS ON THE EFFECTIVE TARGET, NOT ON THE STORE'S TYPE. A process-local
    # window is the DOCUMENTED and correct choice on the trial path — one trial
    # invocation is one window, because each invocation carries its own freshly
    # typed operator approval, so a second window costs a second approval and a
    # lifetime cap would eventually leave a capability that can never be trialled
    # again — and on a dry run, which never reaches the outside system at all. A
    # refusal keyed on "is this the persistent class" would break both. What makes
    # a standing live writer different is that its approval is standing, not
    # freshly typed per invocation, so nothing buys the new window.
    #
    # AND IT JOINS ON A DECLARED VALUE, never on the class. `isinstance` would be
    # identity inferred from a position in an inheritance chain; each
    # implementation states its own `WINDOW_DURABILITY`, and a store that declares
    # nothing is not disk-authoritative by omission.
    #
    # ★ SCOPE, STATED RATHER THAN IMPLIED: EVERY live write this gate reserves
    # against, whether or not a run's approved budget is one of the limits. It
    # briefly required a run budget to be present, on the reasoning that a durable
    # counter is needed where the count must survive more than one invocation by
    # design because a run is chunked, resumed and restarted. THAT REASON DOES NOT
    # HOLD: a live write bounded only by a per-operation cap needs a durable
    # counter identically — with a process-local store that cap restarts on every
    # invocation, and a limit that restarts is not a limit. The narrower form was
    # also defended as unreachable by any production caller today, and that
    # argument has been falsified three times in this family: freshly built
    # projects turned out to share a read gap they were assumed to be outside of;
    # a provisioner hook was absent in every deployment with its consuming branch
    # never once executed; and an operator's adapter filename diverged from the
    # convention every consumer of it assumed. "No production caller today" is not
    # a durable safety argument, so the state is refused rather than reasoned
    # about.
    #
    # WHAT IT STILL DOES NOT REACH, said plainly so this does not read as closed:
    # a LIVE_BOUNDED test target is a REAL write to a bounded subset of the live
    # resource and its effective target is not LIVE_TARGET, so this check does not
    # fire for one. That is deliberate for the trial target — the per-invocation
    # window there is argued and disclosed where the trial path builds it — and
    # this gate cannot tell a journaled trial from a direct call naming the same
    # target, because the execution intent is not a parameter here. Carried as a
    # residual with a named owner rather than closed by a check that would break
    # the trial path it cannot distinguish.
    if resolve_effective_target(op, target) == LIVE_TARGET:
        durability = getattr(cap_ledger, "WINDOW_DURABILITY", None)
        if durability != WINDOW_DURABILITY_DISK_AUTHORITATIVE:
            return _refuse(
                "live gated op refused: the record of how much of this "
                "capability's limit has been used is being kept only for as long "
                "as this one run of the program, so the limit would start again "
                "from nothing the next time it runs — which is the same as having "
                "no limit. A live change has to be counted somewhere that "
                "survives, and nothing was changed. Fix step: this capability "
                "needs to be rebuilt so that it lets the sanctioned run path keep "
                "the count for it, rather than supplying its own.",
                condition=CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE,
                op_kind=op.op_kind)

    # I-1: the ceiling CHECKS and the consume are ONE atomic reserve — never a
    # lockless read followed by a separate record. Two concurrent runners can no
    # longer both observe the same headroom and both consume it (the double-spend
    # TOCTOU). The reserve refuses WITHOUT incrementing when any ceiling would be
    # exceeded, and fails closed if the lock is unavailable (I-2).
    outcome = cap_ledger.reserve(n_units, tuple(ceilings))
    if not outcome.reserved:
        return _reserve_refusal(op, outcome, ceilings, n_units)

    if not decision.irreversible:
        return decision
    # Per design §4.7: a live irreversible action writes an explicit,
    # clock-stamped "this cannot be reversed" acknowledgement. The timestamp comes
    # from the clock, NEVER a passed-in string.
    return GateDecision(
        permitted=True,
        operation_ceiling=decision.operation_ceiling,
        irreversible=True,
        audit={
            "irreversibility_acknowledgement": {
                "reversible": False,
                "note": "This action cannot be reversed.",
                "op_kind": op.op_kind,
                "blast_radius_cap": decision.operation_ceiling,
                # units_consumed_in_window: the CUMULATIVE unit count consumed in
                # this window so far, post-reserve. Taken from the atomic
                # reserve's own before-count + n_units (not a fresh read, which a
                # concurrent runner could have moved).
                "units_consumed_in_window": outcome.consumed_before + n_units,
                "recorded_at": _iso_z((clock or system_clock)()),
            }
        })


def ceiling_repair_instruction(ceiling_name: Optional[str]) -> str:
    """What actually clears a ceiling refusal, chosen by WHICH ceiling refused —
    because the two do not clear the same way and a blocking condition whose named
    repair does not clear it is a state the operator cannot leave.

    ONE implementation, so the two ceilings cannot drift into disagreeing about
    their own repairs, and so a third ceiling added later has to make a decision
    here rather than inherit a sentence written about someone else's limit. THAT
    LAST PART IS NOW TRUE: the two declared names are matched EXPLICITLY and the
    fall-through says only what is true of any limit, so an unrecognised name — or
    a counter store that refused on a ceiling without saying which — no longer
    silently receives the per-operation limit's sentence."""
    if ceiling_name == CEILING_RUN_APPROVAL:
        return ("Re-confirm a further batch with the person who approved this "
                "before continuing: this run has used everything it was approved "
                "for, and a fresh approval is what grants more.")
    if ceiling_name == CEILING_OPERATION:
        return ("This capability has used its whole allowance for this run. A "
                "fresh approval starts a new run with its own allowance; raising "
                "the allowance itself is a change to what this capability is "
                "permitted to do, which has to be approved separately.")
    # NEITHER DECLARED NAME. Say what clears any limit here and nothing that is
    # specific to one of them: a fresh approval starts a new run with a new
    # allowance either way, and raising an allowance is a separate approval either
    # way. Naming the wrong limit sends the operator to a repair that does not
    # clear the one that stopped them.
    return ("Re-confirm with the person who approved this before continuing: a "
            "fresh approval starts a new run, with a new allowance. If it is this "
            "capability's own allowance that has run out, raising that allowance "
            "is a change to what this capability is permitted to do, which has to "
            "be approved separately.")


def _reserve_refusal(op: Operation, outcome: ReserveOutcome,
                     ceilings: Sequence[ReserveCeiling],
                     n_units: int) -> GateDecision:
    """The refusal for a reservation that did not happen — ONE implementation for
    all three of its answers, and for both ceilings.

    THE THREE ANSWERS ARE NOT THE SAME FINDING and the sentence may not blur them.
    A ceiling was reached (there IS a count, and arithmetic to report). The lock
    was unavailable (no count was read, and none is claimed). The record yielded no
    count a limit may be checked against — whether it could not be read at all, or
    was read and holds nothing this run may be measured by — so reporting how much
    is left would be arithmetic over a number nobody has. Only the first has
    arithmetic, and only the first may carry a consumed figure — a structured
    `units_consumed_before: 0` on either of the others reads as "nothing has been
    spent yet" about a window that may hold any amount at all.

    IT REPLACES TWO COPIES OF ITSELF. The run path and the funnel each had their
    own version of these three sentences, mirroring each other by hand; two paths
    that must agree is the shape this codebase's repeat defects take."""
    detail: Dict[str, Any] = {"n_units": n_units,
                             "ceilings": {c.name: c.limit for c in ceilings}}
    if outcome.refusal == RESERVE_REFUSAL_LEDGER_UNDECODABLE:
        # NO TRUSTWORTHY COUNT CAME BACK, WHICH IS NOT THE SAME AS ZERO, and not
        # the same as a ceiling either: the limit was not reached, because there is
        # no count to compare it to. Answering with zero is how already-used budget
        # reads as available.
        #
        # THE QUALIFIER IS LOAD-BEARING AND IS CARRIED THROUGH THE WHOLE
        # PARAGRAPH. This arm is shared by every ledger refusal, and its closing
        # clause used to drop the qualifier and say "a record that cannot be read".
        # Measured through this gate over the 25 conditions that reach here: only
        # TWO are ones where the record could not be read — the file would not open,
        # or was not JSON. For the other 23 the record was read and the refusal is
        # about what it CONTAINS. On one of those 23 the paragraph even quotes a
        # figure taken out of the record, so the unqualified clause contradicted a
        # number three sentences above it. What is true of all 25 is that no count
        # came back that a limit may be checked against, and that is what it says.
        #
        # THE FIX STEP HAS TO ACTUALLY CLEAR THIS, and which one does depends on
        # the condition — a fresh approval mints a new run, a new window and a new
        # file, but the new file lands in the SAME folder (so a folder that cannot
        # be opened is not cleared that way) and a restored copy of an
        # earlier-format record is in the same earlier format.
        # `ledger_repair_instruction` owns that choice in one place.
        ref = outcome.ledger_refusal
        condition = ref.condition if ref is not None else ""
        # THE FILE IS NAMED. A repair the operator is told to perform on "that
        # file" is not a repair they can perform.
        path = ref.path if ref is not None else ""
        detail["ledger_condition"] = condition
        detail["ledger_path"] = path
        named = f" The file is {path}." if path else ""
        return _refuse(
            "refused: the record of how much of the limit for this run has "
            "already been used could not be read as a trustworthy count, so the "
            f"limit cannot be enforced. {ref.reason if ref is not None else ''}"
            f"{named} Not having a count that can be trusted is not the same as "
            "knowing nothing was used, so this is refused rather than counted "
            "from zero. "
            "Nothing was changed and the record was left exactly as it was. "
            f"{ledger_repair_instruction(condition)}",
            condition=CONDITION_LEDGER_UNDECODABLE,
            op_kind=op.op_kind, **detail)
    if outcome.refusal == "lock_unavailable":
        return _refuse(
            "refused: the blast-radius record's cross-process lock is unavailable "
            "on this platform, so the limit cannot be checked and increased in one "
            "step. Refusing rather than risking two runs both spending the last of "
            "the allowance through an unlocked update.",
            condition=CONDITION_LEDGER_LOCK_UNAVAILABLE,
            op_kind=op.op_kind, **detail)
    # A CEILING WAS REACHED, AND THE REFUSAL NAMES WHICH ONE AS A TYPED VALUE.
    # `detail["gate"]` is one literal shared by every refusal this module emits, so
    # it has cardinality 1 over the whole population and cannot tell the run's
    # budget from the capability's own limit. `ceiling_exceeded` can, and the
    # repair differs between them.
    consumed = outcome.consumed_before
    detail["units_consumed_before"] = consumed
    name = outcome.ceiling_exceeded
    limit = next((c.limit for c in ceilings if c.name == name), None)
    if name is None or limit is None:
        # AN UNNAMED CEILING NAMES NOTHING, rather than defaulting to one of them.
        # Both implementations of `reserve` in this module always name the ceiling
        # they refused on, so this arm is not reachable through either — but
        # `ReserveOutcome` deliberately keeps a three-argument construction
        # working and the counter store is now joined on a DECLARED property
        # rather than a type, so a third implementation is an invited shape. The
        # arms this replaces defaulted the name to the per-operation limit and the
        # limit to ZERO, which handed an operator "would exceed this capability's
        # allowance for this run (0 item(s))" against a real allowance of 25, and
        # selected the wrong one of the two repair sentences. A number an operator
        # cannot act on is worse than an absent one, so neither the name nor the
        # limit is invented here, and the two fields that would carry an invented
        # one are OMITTED rather than filled: the limits in force are already
        # carried in `detail["ceilings"]`.
        reason = (
            "refused: this operation would exceed a limit on how much this "
            "capability may change in this run. Which limit was not reported by "
            "the record that keeps the count, so it is not named here rather "
            f"than named wrongly: {consumed} item(s) have already been reserved "
            f"in this run and this operation plans {n_units} more. Nothing was "
            f"changed. {ceiling_repair_instruction(name)}")
    else:
        detail["ceiling_exceeded"] = name
        detail["ceiling_limit"] = limit
        detail["blast_radius_cap"] = limit
        subject = ("the amount approved for this run"
                   if name == CEILING_RUN_APPROVAL
                   else "this capability's allowance for this run")
        reason = (
            f"refused: this operation would exceed {subject} ({limit} item(s)). "
            "The allowance is counted in the items this run has set out to "
            "change, not in the number of times the capability runs: "
            f"{consumed} item(s) have already been reserved against it, this "
            f"operation plans {n_units} more, which would bring the total to "
            f"{consumed + n_units}. Nothing was changed. "
            f"{ceiling_repair_instruction(name)}")
    # ONE `_refuse` SITE FOR THIS TOKEN. A condition token emitted from two sites
    # has cardinality 2 over the refusal population and discriminates no better
    # than the shared gate literal does, which is a property this module pins with
    # a test — so the two arms above build the sentence and the arm's own fields,
    # and the refusal itself is constructed once.
    return _refuse(reason, condition=CONDITION_BLAST_RADIUS_CAP_REACHED,
                   op_kind=op.op_kind, **detail)
