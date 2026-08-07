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

  * Blast-radius counter — an injected in-memory InvocationLedger keyed on `surface::op_kind`
    (`_ledger_key`). That key is NOT the capability's identity: a capability is identified by
    the trusted caller's `capability_id`, joined to a descriptor entry's own `id`
    (`_matching_entries`), while a surface names only the external place a write lands and
    several capabilities can legitimately write to one place. To keep an operation from
    splitting that count, every op reaching the live-enforcement funnel must carry the surface
    the RUNNING capability itself declares; one naming a different surface is refused there
    rather than counted. The "window" is the ledger instance's lifetime, owned by the caller
    (per-session / per-batch). For a live irreversible op an ABSENT ledger fails safe to
    refuse (the cap cannot be enforced without a counter). Recording happens at gate-permit
    time; over-counting on a later refusal is the SAFE direction for a blast-radius cap.

Vocabulary constants below are duplicated from wizard/scripts/lib/dependency_projection.py
(external_write cannot import the build-side tree, a deliberate boundary) and pinned equal by cross-tree
tests in test_external_write_write_gate.py, exactly as contracts.RISK_CLASSES is.

Stdlib only — no third-party dependencies.
"""

import json
import os
import stat as _stat
import tempfile
from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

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


def _load_paused_op_kinds(paused_root: str) -> Optional[frozenset]:
    """(F-55 B2; corrected by the xvendor Fix A stat-based check) Load the
    UNION of ``paused_op_kinds`` across every ``*.json`` marker file directly
    under ``paused_root``.

    Returns:
      * ``frozenset()`` (empty) when ``paused_root`` is genuinely ABSENT
        (``os.stat`` raises ``FileNotFoundError``), or exists as a directory
        but contains no ``*.json`` files at all. No new denial: byte-identical
        to the prior (pre-F-55-B2) behavior.
      * the UNION frozenset of every marker's ``paused_op_kinds`` list when
        every marker present parses cleanly.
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
    try:
        st = os.stat(paused_root)
    except FileNotFoundError:
        return frozenset()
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

    union: set = set()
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
        union.update(kinds)
    return frozenset(union)


# ---------------------------------------------------------------------------
# Blast-radius invocation ledger (deterministic counter, outside the LLM)
# ---------------------------------------------------------------------------

# The outcome of an atomic reserve-under-cap (I-1). ``reserved`` is True iff the
# slots were consumed; ``consumed_before`` is the authoritative count for the key
# BEFORE this reservation; ``refusal`` is None on success, or a machine-readable
# cause when refused ("cap" — would exceed the cap; "lock_unavailable" — no
# cross-process lock, so an atomic reserve cannot be guaranteed, fail-closed I-2).
ReserveOutcome = namedtuple("ReserveOutcome", ["reserved", "consumed_before", "refusal"])


class InvocationLedger:
    """A simple in-memory invocation counter — the deterministic blast-radius window.

    The window is this instance's lifetime: the caller owns it (a per-session or per-batch
    ledger gives a per-session / per-batch window). Keyed on ``surface::op_kind`` (the gate's
    ``_ledger_key``) — a surface-and-op_kind pair, NOT the capability's identity, which is the
    trusted caller's ``capability_id`` joined to a descriptor entry's own ``id``.
    Deliberately below the LLM: no model text can move these counts."""

    def __init__(self) -> None:
        self._counts: Dict[str, int] = {}

    def count(self, key: str) -> int:
        return self._counts.get(key, 0)

    def record(self, key: str, n: int = 1) -> None:
        """Consume `n` slots for `key` (the window is bounded in UNITS, not
        invocations). Defaults to 1 so every call site that predates unit-aware
        counting — one invocation, one slot — is unaffected."""
        self._counts[key] = self.count(key) + n

    def reserve(self, key: str, n: int, cap: int) -> ReserveOutcome:
        """Atomically check-and-consume ``n`` slots for ``key`` iff doing so would
        NOT exceed ``cap`` (I-1). Single-process/in-memory, so the check and the
        increment are trivially one critical section. Returns a ``ReserveOutcome``:
        on success the slots are consumed and ``reserved`` is True; if it would
        exceed the cap, NOTHING is consumed and ``refusal`` is "cap"."""
        consumed = self.count(key)
        if consumed + n > cap:
            return ReserveOutcome(False, consumed, "cap")
        self._counts[key] = consumed + n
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

    Interface-compatible with ``InvocationLedger`` (``count`` / ``record``), so
    ``evaluate_write_gate`` consumes it with no change: the only difference is
    LIFETIME + persistence + key, exactly as the design specifies. Within one
    window the counts are still keyed by ``surface::op_kind`` (the gate's
    ``_ledger_key``), unchanged.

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
    a ledger that exists, with a count of zero until something is recorded."""

    SCHEMA = "invocation_ledger-v1"

    def __init__(self, ledger_window_id: str, *, ledger_dir: Optional[str] = None) -> None:
        if not (isinstance(ledger_window_id, str) and ledger_window_id):
            raise ValueError("ledger_window_id must be a non-empty string")
        self._window_id = ledger_window_id
        self._dir = ledger_dir if ledger_dir else DEFAULT_LEDGER_DIR
        # Filenames are derived from the window id (already a hex digest in
        # normal use); sanitize defensively so an unexpected value can never
        # escape the ledger directory.
        safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_"
                       for ch in ledger_window_id)
        self._path = os.path.join(self._dir, f"{safe}.ledger.json")
        self._lock_path = self._path + ".lock"

    @property
    def path(self) -> str:
        return self._path

    @property
    def ledger_window_id(self) -> str:
        return self._window_id

    def _read_counts(self) -> Dict[str, int]:
        """Read the authoritative counts from disk. Fail-safe: a missing /
        unreadable / malformed file reads as an empty (all-zero) ledger — never
        raises, never invents a non-zero count."""
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        counts = data.get("counts")
        if not isinstance(counts, dict):
            return {}
        out: Dict[str, int] = {}
        for k, v in counts.items():
            if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool):
                out[k] = v
        return out

    def _atomic_write_counts(self, counts: Dict[str, int]) -> None:
        os.makedirs(self._dir, exist_ok=True)
        payload = {"schema": self.SCHEMA, "ledger_window_id": self._window_id,
                   "counts": counts}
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

    def count(self, key: str) -> int:
        """The authoritative consumed-unit count for ``key`` in this window,
        read fresh from disk every call (the disk is the single source of
        truth — no cached in-process count that a fresh instance could miss)."""
        return self._read_counts().get(key, 0)

    def record(self, key: str, n: int = 1) -> None:
        """Consume ``n`` slots for ``key`` atomically: acquire the exclusive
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
                counts = self._read_counts()
                counts[key] = counts.get(key, 0) + n
                self._atomic_write_counts(counts)
            finally:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)

    def reserve(self, key: str, n: int, cap: int) -> ReserveOutcome:
        """Atomically reserve ``n`` slots for ``key`` under ``cap`` — the I-1 fix
        for the check-then-consume TOCTOU. The read of the current count, the
        cap check, and the increment all happen INSIDE ONE exclusive-lock
        critical section, so two concurrent runners can never both observe the
        same headroom and both consume it (the double-spend the old lockless
        ``count`` + separate ``record`` allowed). If the reservation would exceed
        the cap, NOTHING is written and ``refusal`` is "cap".

        I-2 (fail-closed): if the advisory lock is unavailable (``_fcntl is
        None``), REFUSE with ``refusal`` == "lock_unavailable" — never fall back
        to an unlocked reserve, which could double-spend the cap."""
        if _fcntl is None:
            return ReserveOutcome(False, self.count(key), "lock_unavailable")
        os.makedirs(self._dir, exist_ok=True)
        with open(self._lock_path, "w", encoding="utf-8") as lock_file:
            _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_EX)
            try:
                counts = self._read_counts()
                consumed = counts.get(key, 0)
                if consumed + n > cap:
                    return ReserveOutcome(False, consumed, "cap")
                counts[key] = consumed + n
                self._atomic_write_counts(counts)
                return ReserveOutcome(True, consumed, None)
            finally:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)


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
    """
    permitted: bool
    refusal: Optional[Result] = None
    audit: Optional[Dict[str, Any]] = None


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
CONDITION_BOUND_SURFACE_ABSENT = "bound_surface_absent"
CONDITION_BOUND_SURFACE_MISMATCH = "bound_surface_mismatch"
CONDITION_RECOVERY_PROFILE_ABSENT = "recovery_profile_absent"
CONDITION_BLAST_RADIUS_CAP_UNKNOWN = "blast_radius_cap_unknown"
CONDITION_LEDGER_ABSENT = "ledger_absent"
CONDITION_LEDGER_LOCK_UNAVAILABLE = "ledger_lock_unavailable"
CONDITION_BLAST_RADIUS_CAP_REACHED = "blast_radius_cap_reached"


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
    if selection.entry.get("accepted") is not True:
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
                    risk_class: str, target: str) -> _EntrySelection:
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
    if entry.get("declared_test_target") == target:
        return selection
    if target == TRIAL_TARGET and entry.get(TRIAL_DECLARATION_KEY) == TRIAL_TARGET:
        return selection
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


def _ledger_key(op: Operation) -> str:
    return f"{op.surface}::{op.op_kind}"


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
                         entry: Dict[str, Any], cap_ledger: Optional[InvocationLedger],
                         clock: Any, n_units: int = 1, *,
                         bound_surface: Optional[str]) -> GateDecision:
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
    nowhere else, because this is the one place `_ledger_key` is consumed — see the
    ledger-key integrity check that opens the body."""
    # LEDGER-KEY INTEGRITY, and it comes first because everything below it either reads
    # or consumes the ledger. `_ledger_key(op)` is f"{op.surface}::{op.op_kind}", so the
    # count the cap is enforced against is selected BY `op.surface` — and `op.surface` is
    # a plain string on the operation, chosen by whatever built it (unlike `op_kind`,
    # which the kernel derives). An operation carrying a different surface therefore
    # reserves against a DIFFERENT key, whose consumed count is zero: the cap restarts,
    # which is the cap not existing.
    #
    # Until the descriptor join became identity-selected, the join itself held the
    # surface — both lookups required it to equal a descriptor entry's id or name, so an
    # arbitrary surface selected no entry and was refused. Nothing holds it now except
    # this. So the operation's surface is required to be the one the running capability
    # declares, and `bound_surface` is that declared value: obtained from the capability
    # module the trusted identity selected, NEVER from the operation. Two values supplied
    # by the same code would compare equal by construction and establish nothing.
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
            "that is running writes to, and the blast-radius count is kept per outside "
            "system — so this write cannot be counted against the right limit and is "
            "refused rather than counted against the wrong one. Fix step: the trusted "
            "caller must pass the running capability's own declared surface; it is "
            "never taken from the operation, because the code that builds an operation "
            "would then be checking its own answer.",
            condition=CONDITION_BOUND_SURFACE_ABSENT,
            op_kind=op.op_kind, risk_class=risk_class)
    if op.surface != bound_surface:
        return _refuse(
            f"live gated op refused: this operation writes to {op.surface!r}, but the "
            f"capability that is running declares it works on {bound_surface!r}. The "
            "blast-radius limit is counted per outside system, so an operation naming a "
            "different one would start a fresh count and the limit would never be "
            "reached. Fix step: this capability needs to be rebuilt so that what it "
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
    if cap_ledger is None:
        return _refuse(
            "live gated op refused: no invocation ledger supplied, so the blast-radius cap "
            f"({effective_cap}) cannot be enforced. Refusing rather than running an untracked "
            "gated action.",
            condition=CONDITION_LEDGER_ABSENT,
            op_kind=op.op_kind, risk_class=risk_class, blast_radius_cap=effective_cap)
    key = _ledger_key(op)
    # I-1: the cap CHECK and the consume are ONE atomic reserve-under-cap — never
    # a lockless ``count`` read followed by a separate ``record``. Two concurrent
    # runners can no longer both observe the same headroom and both consume it
    # (the double-spend TOCTOU). The reserve refuses WITHOUT incrementing when it
    # would exceed the cap, and fails closed if the lock is unavailable (I-2).
    outcome = cap_ledger.reserve(key, n_units, effective_cap)
    if not outcome.reserved:
        if outcome.refusal == "lock_unavailable":
            return _refuse(
                "live gated op refused: the blast-radius ledger's cross-process lock is "
                "unavailable on this platform, so an atomic reserve-under-cap cannot be "
                "guaranteed. Refusing rather than risking a double-spend of the cap "
                f"({effective_cap}) through an unlocked consume.",
                condition=CONDITION_LEDGER_LOCK_UNAVAILABLE,
                op_kind=op.op_kind, risk_class=risk_class, blast_radius_cap=effective_cap)
        consumed = outcome.consumed_before
        return _refuse(
            f"live gated op refused: blast-radius cap of {effective_cap} reached for this "
            "capability in the current window — the window is bounded in UNITS, not "
            f"invocations: {consumed} unit(s) already consumed in this window, this operation "
            f"plans {n_units} more, which would bring the total to {consumed + n_units}, "
            f"exceeding the cap of {effective_cap}.",
            condition=CONDITION_BLAST_RADIUS_CAP_REACHED,
            op_kind=op.op_kind, risk_class=risk_class, blast_radius_cap=effective_cap,
            n_units=n_units, units_consumed_before=consumed)
    units_consumed_after = outcome.consumed_before + n_units

    # Per design §4.7: a live irreversible action writes an explicit, clock-stamped
    # "this cannot be reversed" acknowledgement. The timestamp comes from the clock, NEVER
    # a passed-in string.
    audit: Optional[Dict[str, Any]] = None
    if risk_class == FAIL_SAFE_RISK_CLASS:
        audit = {
            "irreversibility_acknowledgement": {
                "reversible": False,
                "note": "This action cannot be reversed.",
                "op_kind": op.op_kind,
                "blast_radius_cap": effective_cap,
                # units_consumed_in_window (renamed from invocation_index): the
                # CUMULATIVE unit count consumed in this window so far, post-reserve — no
                # longer an invocation index, since one operation can consume many units.
                # Taken from the atomic reserve's own before-count + n_units (not a
                # fresh disk read, which a concurrent runner could have moved).
                "units_consumed_in_window": units_consumed_after,
                "recorded_at": _iso_z(clock()),
            }
        }

    return GateDecision(permitted=True, audit=audit)


def evaluate_write_gate(op: Operation, *, target: Optional[str] = None,
                        descriptor_set: Optional[Sequence[Dict[str, Any]]] = None,
                        cap_ledger: Optional[InvocationLedger] = None,
                        clock: Optional[Any] = None,
                        n_units: int = 1,
                        paused_root: Optional[str] = None,
                        capability_id: Optional[str] = None,
                        bound_surface: Optional[str] = None) -> GateDecision:
    """The deterministic pre-write gate. Returns a GateDecision; the caller returns the refusal
    immediately when not permitted, and merges `audit` into the success Result otherwise.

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
    live-enforcement funnel — the one place the blast-radius ledger key, which is built
    FROM `op.surface`, is consumed. Without it an operation could name a different
    surface, reserve against a different key whose consumed count is zero, and restart
    the cap. It is deliberately not obtainable from the operation: `op.surface` is a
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
         and refuses unless `op.surface` equals it — the ledger key is built from
         `op.surface`, so a free surface is a free blast-radius count.
           - LIVE_BOUNDED_TEST_TARGETS ('bounded_sample', 'native_undo') — a real live write to
             a bounded subset of the live resource. Requires a DECLARED (not necessarily
             accepted) descriptor entry whose declared_test_target exactly matches, then runs
             the SAME live-enforcement funnel as an accepted live write (recovery floor +
             mandatory blast-radius cap + ledger).
           - LIVE_TARGET ('live') — requires a covering ACCEPTED descriptor entry, then the
             same live-enforcement funnel.
         Any other resolved value => refuse (unrecognized target).
    """
    if clock is None:
        clock = system_clock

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
    paused_op_kinds = _load_paused_op_kinds(resolved_paused_root)
    if paused_op_kinds is None:
        return _refuse(
            "gated operation refused: a paused-mechanisms marker exists but could not be read "
            "(unreadable, malformed JSON, or the wrong shape) — the true set of paused op_kinds "
            "cannot be computed, so this write is refused rather than risk missing an active "
            "pause",
            condition=CONDITION_PAUSED_MARKER_UNREADABLE,
            op_kind=op.op_kind)
    if op.op_kind in paused_op_kinds:
        return _refuse(
            f"gated operation refused: op_kind {op.op_kind!r} is paused pending migration "
            "(run the rebuild-paused-capability flow to repair and re-accept it before it "
            "runs live again)",
            condition=CONDITION_OP_KIND_PAUSED,
            op_kind=op.op_kind, paused=True)

    # (3) Is this op gated at all?  Unknown/uncovered writer (no contract) is gated;
    # any GATED_RISK_CLASSES member is gated; an explicit requires_accepted_phase is gated.
    gated = (
        contract is None
        or risk_class in GATED_RISK_CLASSES
        or bool(getattr(contract, "requires_accepted_phase", False))
    )
    if not gated:
        return _PERMIT

    # (4) Gated path — target resolution first.
    resolved = _resolve_target(op, target)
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
        declared = _declared_entry(ds, capability_id, risk_class, resolved)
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
                f"exactly matches {resolved!r} at risk_class {risk_class!r} (acceptance is NOT "
                f"required pre-acceptance, but a DECLARATION is). What is on disk instead: "
                f"{declared.diagnosis} {declared.repair}{trial_repair}",
                condition=declared.condition,
                op_kind=op.op_kind, risk_class=risk_class, **declared.detail_facts())
        return _enforce_live_funnel(op, risk_class, contract, declared.entry, cap_ledger,
                                    clock, n_units=n_units, bound_surface=bound_surface)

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

    return _enforce_live_funnel(op, risk_class, contract, covering.entry, cap_ledger, clock,
                                n_units=n_units, bound_surface=bound_surface)
