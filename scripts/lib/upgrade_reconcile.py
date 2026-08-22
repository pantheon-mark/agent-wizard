"""Upgrade impact-review + reconcile engine (task 9 of the
external-write-gate-generalization slice).

Why this exists
----------------
The external-write build-time enforcement mechanism ships a fail-closed
external-write gate: any script that mutates an external surface OUTSIDE the
emitted named-operation adapters fails the
build (Task 5's ``external_write.scan``). That gate is correct going FORWARD, but a
system built before the gate existed can carry operator-authored capability code
that already does this — confirmed live in the estate dogfood:
``agents/cron/estate_upkeep.py`` writes to a Google Sheet directly. Shipping the
amended gate to an EXISTING emitted project with no reconcile step would hand every
such project a build that newly fails, with no operator-doable fix (a non-technical
operator cannot "route the write through run_operation" themselves).

So an upgrade must not just deliver new files — it must **reconcile existing
functionality against the changed contract**. This module is that reconcile step,
run by the emitted upgrade-apply flow (``wizard_upgrade.py``'s ``cmd_apply`` /
``run_self_upgrade``'s ``apply_fn``) immediately after a successful
``upgrade_apply.apply_upgrade`` call, before control returns to the operator:

  1. DETECT   — run the Task-5 scanner across the OPERATOR's OWN code (never the
               emitted ``agents/lib/external_write`` gate machinery itself — that
               is trusted infrastructure, not operator-authored capability code).
  2. NOTICE   — write a plain-language impact notice: what changed, which
               capability is affected, what happens next. No jargon.
  3. SAFE-PAUSE — at the ENTRYPOINT level: gate the affected mechanism's
               mutating entrypoint/schedule. Credentials are preserved. This
               module NEVER edits the flagged operator Python file itself (no
               surgical AST rewrite) — it only gates the wrapper script that
               schedules/invokes it. **WHETHER ANY READ-ONLY BEHAVIOUR SURVIVES
               THAT IS A PER-MECHANISM QUESTION AND IS NOT ASSUMED HERE.** This
               step used to describe itself as "leaving read-only behavior
               (summaries/scans/reports) running … only the write entrypoint is
               blocked", which is false wherever one entrypoint carries both: the
               guard exits before the payload, so everything that entrypoint did
               stops. See ``_classify_read_output_entanglement`` for the
               determination and ``_pause_notice_lines`` for what the operator is
               told, either way.
  4. GUIDE MIGRATION — hand the fix to the dedicated ``rebuild-paused-capability``
               flow (Task B4, F-77): an approval-gated migration, never an
               automatic silent rewrite. This module records a durable,
               disk-first migration request
               (``agents/handoffs/pending_migrations.json``) that
               ``wizard/skills/rebuild-paused-capability.md`` reads and drives
               through reconcile -> stub-repair (if needed) -> proof -> accept
               -> live-readiness. ``add-capability`` is for a genuinely NEW
               capability only and no longer absorbs this queue (it used to;
               see F-77 for why that dead-ended a naive operator).

Safe-pause mechanics (the disclosed bound)
-------------------------------------------
Safe-pause depends on a mechanism's read path and write path being separable at
the ENTRYPOINT level. The convention this reuses is the one the wizard's own cron
scaffolding already follows (see a real emitted project's
``agents/cron/run_<name>.sh`` wrapping ``agents/cron/<name>.py``): a flagged
Python file at ``<dir>/<stem>.py`` has its scheduling/invocation wrapper at
``<dir>/run_<stem>.sh``. When that wrapper exists, this module inserts an
idempotent guard block (after the shebang, so the script stays runnable) that
checks a per-mechanism marker file and, if present, prints
``paused pending migration`` and exits 0 WITHOUT invoking anything — the flagged
Python file is never touched, never re-imported, never re-run.

A wrapper this module holds no pause record for is never written to at all. A
wrapper that IS recorded paused can be written to once more, by
``upgrade_paused_entrypoint_guards``, which adds record-keeping lines inside the
guard it already carries and nothing else. WHAT NEITHER OF THOSE ESTABLISHES is
that some other entrypoint of the operator's keeps producing what it used to: that
depends on whether reading and writing share one entrypoint, which is decided
per-mechanism (see ``_classify_read_output_entanglement``) and stated per-mechanism
in the notice (``_pause_notice_lines``). This module makes no continuity claim
anywhere else, and the two already-delivered spellings of one are named in
``_WITHDRAWN_CONTINUITY_CLAIMS``.

Where a mechanism entangles read and write behavior in the SAME file/entrypoint
(the real ``estate_upkeep.py`` does this — a single script that both writes a
Status-tidy fix and produces the read-only digest), a clean read/write split is
not available and pausing the one shared entrypoint necessarily pauses the whole
mechanism. This is a disclosed limit: "capabilities that entangle [read and
write] require operator-approved refactor before pause is clean." Paused-and-
safe beats running-ungated, so this module still pauses in
that case rather than leaving the write path live.

Un-pausing is a side effect of migration, not of this module: deleting the marker
file (done once the operator approves a migrated, gate-routed replacement) lets
the wrapper run normally again — the guard block itself never needs to be
reverted or edited.

Reuse discipline (DRY)
-----------------------
This module never reimplements bypass detection. It imports Task 5's
``external_write.scan`` from its single canonical home
(``<toolkit>/agents/lib/external_write/``), the same way
``test_external_write_scan.py`` does, resolved via ``bundle_templates.wizard_subroot``
so it works whether ``build_repo_root`` is an AWB checkout (``<repo>/wizard/...``)
or an operator's installed toolkit clone (``<toolkit>/...`` — the public-clone
layout the ``git subtree --prefix=wizard`` split produces, which is what actually
runs an operator's ``wizard upgrade --apply``).

Stdlib only — no third-party dependencies (operator/runtime path).
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from bundle_templates import wizard_subroot  # type: ignore  # noqa: E402
from capability_code_scaffold import (  # type: ignore  # noqa: E402
    DEFAULT_CAPABILITIES_REL,
    DEFAULT_EXTERNAL_WRITE_REL,
    canonical_id_from_module_stem,
    resolve_registered_adapter_classes,
)
# THIS ONE LOOKS UNUSED IN THIS MODULE AND IS NOT. Nothing here loads it; it is a
# RE-EXPORT, and the sibling test module imports it FROM HERE and calls it at four
# sites. A dead-import sweep that reads only this file will report it, which is how
# the two names removed from the import above were first miscounted as four --
# alongside `from __future__ import annotations`, which is a compiler directive and
# not an import at all. Check for a consumer by any route before removing a name.
from capability_code_scaffold import (
    _missing_evidence_predicates_for_adapter_source as _missing_evidence_predicates_for_adapter,
)
from capability_code_scaffold import (
    _update_adapter_profile_registry,
)
from adapter_migrations import ADAPTER_MIGRATIONS, MigrationContext
from provisioner_migration import PROVISIONER_NAME
from undo_declaration_migration import (
    UNDO_DECLARATION_DECLARED,
    UNDO_DECLARATION_MISSING,
    UNDO_DECLARATION_SUPERSEDED_STATUS,
    resolve_undo_declaration_site,
)
import topology


# ===== Reused T5 scanner (single-home import; canonical location) ===========

def _external_write_agents_lib_dir(build_repo_root: Path) -> Path:
    """The toolkit's ``agents/lib`` directory — the single canonical home of the
    Task-5 AST bypass scanner (``external_write.scan``). Layout-agnostic via
    ``wizard_subroot`` (AWB build-repo checkout vs installed public-toolkit-clone —
    the two shapes an operator's ``wizard upgrade`` can actually run from)."""
    return wizard_subroot(Path(build_repo_root)) / "agents" / "lib"


def _scan_module(build_repo_root: Path):
    """Import the canonical scan module. DRY reuse of the Task-5 scanner — this
    module never reimplements bypass detection."""
    lib_dir = str(_external_write_agents_lib_dir(build_repo_root))
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    from external_write import scan as _scan  # type: ignore
    return _scan


def _external_write_module(build_repo_root: Path, module_name: str):
    """(Task B2) Import one of the toolkit's OWN operate-time
    ``agents/lib/external_write/<module_name>.py`` modules from its single canonical
    home — the exact same layout-agnostic resolution ``_scan_module`` already uses
    for the Task-5 scanner, extended to the two other trusted, stdlib-only
    lifecycle primitives this task needs: ``capability_identity`` (the A1 canonical-
    id resolver) and ``lifecycle_state`` (B1's marker/migration reconciler). This is
    NEVER a channel for executing operator-authored capability code — only this
    package's own trusted infrastructure, the same class of import the module
    docstring's "Reuse discipline" section already sanctions for the scanner."""
    lib_dir = str(_external_write_agents_lib_dir(build_repo_root))
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    return importlib.import_module(f"external_write.{module_name}")


# ===== Where operator-authored mechanism code lives ==========================
# The emitted GATE MACHINERY (agents/lib/external_write/) is deliberately never a
# scan target here — it is the trusted infrastructure the gate exists to enforce,
# not operator-authored capability code, and rescanning it would just reproduce
# the build-time gate battery inside the operator's own upgrade for no benefit.
# Scheduled-mechanism dirs + the capability emitter's real output dir (derive,
# don't drift -- this is the fix for F-55: the set used to be hardcoded and
# went blind to agents/capabilities/ once add-capability started emitting
# there).
OPERATOR_CODE_DIRS: Tuple[str, ...] = (
    "agents/cron", "agents/scripts", DEFAULT_CAPABILITIES_REL.as_posix(),
)

_EXTERNAL_WRITE_IMPORT_RE = re.compile(r'\bexternal_write\b')
_DISCOVERY_EXCLUDE_DIR_NAMES = frozenset(
    {".venv", "venv", "__pycache__", ".git", ".wizard", "node_modules"})


def discover_external_write_importers(
    operator_project_dir: Path,
    *,
    exclude_dir_names: "frozenset[str]" = _DISCOVERY_EXCLUDE_DIR_NAMES,
) -> List[Path]:
    """B-opt2 (V15-3a): every .py file under the operator project that
    references the ``external_write`` package, EXCEPT the sealed lib itself
    (``agents/lib/external_write``) and excluded dirs. Deriving the reconcile's
    scan target from the real import graph -- not a fixed directory list -- is
    what makes a hand-rolled bulk runner visible wherever it lives (the estate's
    ``agents/inbox/runner.py`` was outside the old fixed OPERATOR_CODE_DIRS).

    Over-inclusion is SAFE (an extra clean file yields no violation);
    under-inclusion re-opens V15-3, so the match is deliberately broad: a
    token-anywhere text search for ``external_write`` (word-boundary-scoped,
    so ``external_write_helper`` does not match), not just an import-line
    parse. This is what makes a hand-authored runner visible even when it
    never puts ``external_write`` on an import line at all -- e.g. one that
    ``sys.path``-hacks straight into ``agents/lib/external_write`` and then
    bare-imports ``from run_envelope import mint_run_envelope`` -- because the
    ``external_write`` path literal still has to appear somewhere in the file
    (the ``sys.path.insert`` line) for that hack to work. It also still
    catches a comma-list import (``import os, external_write`` / ``import
    json, external_write as ew``) regardless of ordering, since token-anywhere
    is a superset of the import-line match. Static/textual scan only;
    dynamic or string-obfuscated references (e.g. building the
    ``external_write`` path from concatenated pieces so the literal token
    never appears) are the sole disclosed residual (near-zero for emitted,
    non-technical-operator code)."""
    root = Path(operator_project_dir).resolve()
    sealed = (root / "agents" / "lib" / "external_write").resolve()
    hits: List[Path] = []
    for p in root.rglob("*.py"):
        rp = p.resolve()
        try:
            rel_parts = rp.relative_to(root).parts
        except ValueError:  # pragma: no cover - defensive
            continue
        if any(part in exclude_dir_names for part in rel_parts):
            continue
        if str(rp) == str(sealed) or str(rp).startswith(str(sealed) + os.sep):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:  # pragma: no cover - unreadable file
            continue
        if _EXTERNAL_WRITE_IMPORT_RE.search(text):
            hits.append(p)
    return hits


PAUSED_MECHANISMS_DIR_REL = ".wizard/paused-mechanisms"

# (F-55 B2) Project-root-relative path to the operator project's descriptor
# set -- the SAME value as write_gate.DESCRIPTOR_SET_PATH ("security/
# capability_descriptors.json"). Duplicated as a plain string rather than
# imported: this module deliberately does not import the operator-emitted
# external_write package as production code (only the AST scanner, via
# _scan_module, and only for DETECTION -- see the module docstring's "Reuse
# discipline" note). Used only by resolve_paused_op_kinds below.
CAPABILITY_DESCRIPTOR_SET_REL = "security/capability_descriptors.json"

MIGRATION_QUEUE_REL = "agents/handoffs/pending_migrations.json"
UPGRADE_REVIEW_DIR_REL = ".wizard/upgrade-review"
IMPACT_NOTICE_BASENAME = "impact-notice.md"
CRON_CONFIG_REL = "agents/cron/cron_config.md"

# Read/report-shaped keyword indicators (F-43): a heuristic, deliberately broad,
# textual signal that a file's OWN source surfaces read-only output (a digest, an
# alert, a backup, ...). Broad on purpose -- a false positive here only makes the
# notice say "paused too" about something that was actually fine (the safe
# failure direction); it never causes a false continuity promise, which requires
# POSITIVE verification of a separate entrypoint (see
# ``_classify_read_output_entanglement``).
_READ_OUTPUT_INDICATORS: Tuple[str, ...] = (
    "digest", "alert", "backup", "summary", "notify", "report", "email",
)

# Naming convention this module checks for a genuinely SEPARATE read-only
# companion file living alongside a flagged writer (e.g. "estate_upkeep.py" +
# "estate_upkeep_digest.py"). Finding a candidate is necessary but not
# sufficient -- it must also have zero scan violations of its own AND an
# unpaused, ungated wrapper before it counts as verified (see
# ``_classify_read_output_entanglement``).
_READONLY_COMPANION_SUFFIXES: Tuple[str, ...] = (
    "_read", "_readonly", "_digest", "_report", "_summary",
)

_GUARD_BEGIN = "# --- BEGIN upgrade-reconcile safe-pause (managed; do not edit by hand) ---"
_GUARD_END = "# --- END upgrade-reconcile safe-pause ---"

# The two executable lines of the guard body that other code has to be able to
# find, named once here rather than re-spelled at each site. The echo line is the
# ANCHOR the tripwire is inserted after (see ``_insert_tripwire_into_existing_
# guard``) and the exit line is the statement that must stay unconditional.
#
# Both have been byte-identical in every guard this toolkit has ever generated:
# the shell body was introduced once and only its comment wording has changed
# since (verified against this file's own history). That is what makes the
# tripwire insertion below reach EVERY already-paused wrapper rather than only
# the ones paused from now on.
_GUARD_PAUSED_ECHO_LINE = '  echo "paused pending migration"'
_GUARD_EXIT_LINE = "  exit 0"

#: The shell variable the guard resolves its own directory into, and against which every
#: path it references is written. Named once because a THIRD site now needs it (the
#: marker test below anchors on it), and a re-spelled shell variable is the same defect
#: class as a re-spelled path. Byte-identity of the generated guard across this
#: extraction is pinned by ``test_the_generated_marker_test_matches_the_HISTORICAL_form``.
_GUARD_HERE_VAR = "$_RECONCILE_HERE"

# Project-relative path of the emitted module the guard calls when it fires.
# Duplicated-by-value from ``agent_emitter._EXTERNAL_WRITE_LIB_REL`` +
# ``suppressed_invocation.py`` and pinned equal to it by
# ``test_suppressed_invocation_tripwire.TestStructuralDiscipline`` -- the same
# anti-drift discipline every other value crossing the build/emitted boundary in
# this module carries (see ``PAUSED_MECHANISMS_DIR_REL`` and the note at the Task
# E section header). Never imported: this module is build-side toolkit and that
# module is emitted runtime code copied into the operator's own project.
SUPPRESSED_INVOCATION_RECORDER_REL = (
    "agents/lib/external_write/suppressed_invocation.py")


@dataclass
class MechanismReport:
    """One operator-authored mechanism the reconcile found affected by the
    changed contract.

    mechanism_id:       derived from the flagged file's stem (e.g. "estate_upkeep"),
                        via ``_capability_mechanism_id`` (see xvendor round-2 R2-1).
                        For a writer under the operator-capability directory
                        (``agents/capabilities/``), exactly ONE trailing
                        ``_capability`` suffix is stripped from the stem first, so
                        mechanism_id equals the SAME capability_id the emitted
                        scaffold's descriptor entry declares as its ``id`` — the
                        join ``resolve_paused_op_kinds`` needs. Every other writer's
                        mechanism_id is its plain, unmodified file stem.
                        NOTE: this field is a REPORTING/join identity only (also
                        used for the Orchestrator cron-route match and the
                        descriptor-id join in ``resolve_paused_op_kinds`` — both
                        need the legacy stem/capability_id convention). It is
                        deliberately stem-only and CAN collide across directories
                        for a bespoke writer (see the disclosed bound this used to
                        carry here). That collision no longer reaches the
                        pending-migrations queue or the pause-marker filename,
                        though: those are keyed on ``_migration_identity``
                        instead (F-3A fix), which relpath-derives (and, where the
                        stem still collides after normalization, hash-suffixes) an
                        id ONLY for a bespoke writer whose stem actually collides
                        with another bespoke writer in the SAME discovered set —
                        see that function's own docstring for the exact guarantee
                        and why keeping THIS field on the legacy value is still
                        safe (bespoke writers have no descriptor to join back
                        against, so nothing here depends on mechanism_id being
                        collision-free).
    writer_relpath:     the flagged file, project-relative (never edited).
    entrypoint_relpath: the wrapper script safe-paused, or None if no conventional
                        wrapper was found (nothing was paused automatically).
    paused:             True iff an entrypoint was found and safe-paused.
    pause_note:         operator/agent-facing note on what happened (or why not).

    Read-output/entanglement fields (F-43 fix — the honest safe-pause notice).
    A paused entrypoint may ALSO be the thing that produces read-only outputs the
    operator relies on (a digest, phone alerts, a backup) — the real estate-tracker
    dogfood incident this fixes was exactly that: one entrypoint did digest + alert
    + backup + the gated write, so pausing it paused all of them, and the emitted
    notice said the opposite. These fields are DENY-BY-DEFAULT: they default to
    "unknown", and the notice renderer (``render_impact_notice``) treats unknown
    exactly like entangled — a continuity promise is only ever emitted when
    ``carries_read_outputs is False`` AND ``separate_readonly_entrypoint`` names a
    positively-verified companion (see ``_classify_read_output_entanglement``).
    carries_read_outputs:        True  -> the paused entrypoint's own file also
                                  surfaces read/report-shaped output (entangled).
                                  False -> a separate read-only entrypoint was
                                  positively verified to survive the pause.
                                  None  -> unverified/not applicable (e.g. nothing
                                  was paused, or verification could not be done) —
                                  treated as entangled by the notice.
    separate_readonly_entrypoint: relpath of the verified-separate read-only
                                  companion entrypoint, or None.
    entangled_read_outputs:       human-readable labels (e.g. ["digest", "backup"])
                                  the entangled file's own source surfaced, used to
                                  name which awareness function is now dark. Empty
                                  when not entangled or unknown.
    orchestrator_routed:          True iff this mechanism was discovered scheduled
                                  through the Orchestrator (see
                                  ``_orchestrator_routed_entrypoint``) rather than
                                  via a dedicated ``run_<stem>.sh`` wrapper. Always
                                  paired with ``paused=False`` -- there is no
                                  per-mechanism file this module can gate in that
                                  shape (see that function's docstring).
    state:                        (F-55 B1) the honest, operator-facing state
                                  discriminator for this mechanism. One of:
                                    "entrypoint_paused"       -- a conventional
                                        ``run_<stem>.sh`` wrapper was found and
                                        safe-paused (existing cron path).
                                    "orchestrator_routed"     -- scheduled through
                                        the Orchestrator; no per-mechanism file to
                                        gate (existing path).
                                    "manual_review"           -- no wrapper, not
                                        orchestrator-routed, and (fail-safe
                                        scaffolding only, V15-3) no violation was
                                        present for the writer either -- the
                                        pre-existing "no schedule found" fallback.
                                        Unreachable through the real scanner-driven
                                        flow today (see "broken_requires_migration",
                                        below): this module's only detection
                                        channel is the AST scanner, which returns
                                        ONLY scanner-red files, so every relpath
                                        that reaches this classification already
                                        has a non-empty `violations` list and takes
                                        that branch instead. Retained so a
                                        hypothetical future zero-violation writer
                                        still has a real, tested primitive to land
                                        on rather than this module inventing one.
                                    "broken_requires_migration" -- (B1, this task;
                                        generalized V15-3) no wrapper, not
                                        orchestrator-routed, and the writer IS
                                        scanner-red (any violation present, of any
                                        kind -- NOT gated on the writer's directory:
                                        the estate's hand-rolled bulk runner at
                                        agents/inbox/runner.py, outside the
                                        operator-capability directory, is exactly
                                        this shape). Every mechanism this module
                                        ever sees is scanner-red (the AST scanner
                                        only returns violating files), and a writer
                                        in this shape has no structural entrypoint
                                        to safe-pause. This covers TWO distinct
                                        runtime shapes, not just one: the writer may
                                        be import-broken (cannot run at all), OR it
                                        may be scanner-red but perfectly IMPORTABLE
                                        and RUNNABLE (e.g. a hand-rolled runner that
                                        imports the real, existing
                                        ``mint_run_envelope`` -- the file runs fine;
                                        that it bypasses the sanctioned surface is
                                        exactly the danger this state exists to
                                        surface). Honest state, not a continuity
                                        claim: it means "physically must migrate,"
                                        never "necessarily runtime-blocked" -- do
                                        not read "nothing was paused" as "nothing
                                        could run."
                                    "paused_live_write"       -- (F-55 B2, this
                                        task) a still-RUNNABLE capability (import
                                        clean AND scan clean) under the
                                        operator-capability directory: it is not
                                        gated at the entrypoint level (there is
                                        none to gate at this shape -- see
                                        _is_under_capability_dir), so instead its
                                        live writes are denied at RUNTIME by the
                                        emitted write_gate's deny-branch, keyed on
                                        this mechanism's `paused_op_kinds` (written
                                        into its pause-state marker; see
                                        resolve_paused_op_kinds /
                                        _write_paused_live_write_state).
                                        GENERAL PRIMITIVE, HONEST SCAFFOLDING: this
                                        module's ONLY detection channel is the AST
                                        scanner (see scan_operator_mechanisms
                                        above), which returns ONLY scanner-red
                                        files -- so every relpath that reaches this
                                        classification already has a non-empty
                                        `violations` list, and "scan clean" is
                                        therefore always False in the REAL
                                        reconcile_upgrade path today. This state is
                                        unreachable through the real scanner-driven
                                        flow as a result -- it exists so a FUTURE
                                        non-scanner detection signal (one that can
                                        supply a genuinely scan-clean mechanism_id)
                                        has a real, tested primitive to land on,
                                        without this module inventing a fake path
                                        to reach it today.
                                  Defaults to "manual_review" to preserve existing
                                  behavior for any caller that does not set it
                                  explicitly.
    paused_op_kinds:               (F-55 B2) the resolved op_kind(s) this
                                  mechanism's live writes are denied for, when
                                  state == "paused_live_write". Empty for every
                                  other state.
    writer_state:                 the emitted classifier's separate answer to
                                  "what would it TAKE to clear this file" --
                                  one of the ``_ext_write_state.WriterState``
                                  values, mirrored here as
                                  ``_WRITER_STATE_*`` (see those constants).
                                  Stamped by ``reconcile_upgrade`` from the ONE
                                  canonical classifier the operator's health
                                  surface uses, so the impact notice and the
                                  health surface can never disagree about the
                                  same file. Empty string means "not
                                  determined" (the classifier could not be
                                  consulted); the notice then renders the
                                  ``blocking_live_enable`` wording, which is
                                  what it said before this field existed.
                                  STATED PRECISELY, because this used to claim
                                  "its most cautious wording -- never a
                                  reassurance" and that is not true as
                                  written: that wording says the fix is queued
                                  AND that the file will be rebuilt through
                                  the reviewed process before it runs live
                                  again. The queued half is verified (the
                                  entry was written in this same pass); the
                                  rebuild ROUTE is not -- an undetermined file
                                  could be one only a person can clear. Nor is
                                  it the head of
                                  ``_WRITER_STATE_NOTICE_PRECEDENCE``. That is
                                  deliberate, not an oversight: the head
                                  (``needs_person``) asserts the file cannot
                                  be fixed automatically and sends someone
                                  into a manual review, which is equally
                                  unverified here -- it would swap one
                                  unverified claim for another rather than
                                  remove one. See ``_writer_state_of``.

                                  DO NOT CONFLATE THIS WITH ``state`` ABOVE.
                                  They are two DIFFERENT vocabularies over two
                                  DIFFERENT questions, and they are not
                                  interchangeable:
                                    ``state``        -- what this upgrade DID
                                        to the file ("entrypoint_paused",
                                        "broken_requires_migration",
                                        "paused_live_write", ...).
                                    ``writer_state`` -- what it would TAKE to
                                        clear the file ("blocking_live_enable",
                                        "needs_person", "non_live", ...).
                                  A test module and a live capability can share
                                  the SAME ``state`` and need opposite
                                  sentences; that is exactly the defect this
                                  field exists to fix (four test modules were
                                  each told their external writes had been
                                  switched off and would be rebuilt).
    """
    mechanism_id: str
    writer_relpath: str
    violation_summaries: List[str]
    entrypoint_relpath: Optional[str]
    paused: bool
    pause_note: str = ""
    carries_read_outputs: Optional[bool] = None
    separate_readonly_entrypoint: Optional[str] = None
    entangled_read_outputs: List[str] = field(default_factory=list)
    orchestrator_routed: bool = False
    state: str = "manual_review"
    paused_op_kinds: List[str] = field(default_factory=list)
    writer_state: str = ""


@dataclass
class ReconcileResult:
    """Outcome of one ``reconcile_upgrade`` call.

    stale_acceptance_reset: (Task B2b) canonical ids of capability-dir capabilities that were
        SCANNER-CLEAN the whole time (never appeared in ``mechanisms`` above -- the AST scanner
        found nothing wrong with them) but whose acceptance was revoked anyway because their
        recomputed ``implementation_hash`` no longer matched their acceptance audit record's
        stored hash -- the "conformant rebuild" half of the F-62 trust gap B2's scanner-red reset
        does not cover. See ``_reconcile_conformant_rebuild_staleness``.

    predicate_stubs_scaffolded: (Task B2, F-75) one entry per capability whose adapter was
        auto-scaffolded with a FAILING evidence-predicate stub this pass -- ALSO scanner-status-
        independent (a fully gate-conformant capability can still be missing a newly-required
        predicate). See ``reconcile_missing_evidence_predicates``.

    same_id_twins_healed: (Task 4, F-2) capability_ids for which the descriptor set carried MORE
        THAN ONE entry sharing the exact same ``id`` with more than one unaccepted -- a
        data-integrity defect (the registry never enforces ``id`` as a primary key), NOT normal
        ambiguity. ALSO scanner-status-independent. See ``_heal_same_id_descriptor_twins``.

    adapter_enrolment_blocking_reason: non-None when the adapter-enrolment manifest
        (``operator_adapters.json``) is PRESENT but unusable this run -- set-reconciled every
        call (see ``record_adapter_enrolment_state``), so it clears to None on the next
        reconcile once the manifest is repaired. Must be surfaced by
        ``render_reconcile_result``: it names a durable, blocking queue entry, and a field that
        writes blocking state but renders nothing is a silent switch-off.

    undo_declaration_violations: (Cut 1.9 Task 1b) one entry per capability-declared op_kind
        whose adapter does not carry the trial-eligibility declaration where the runtime reads
        it, checked against the END STATE after the migrations have run. Same durable-blocking
        contract as ``read_provisioner_violations``. See
        ``check_undo_declaration_conformance``.

    adapter_source_edits: relpaths of operator adapter modules whose SOURCE this pass rewrote
        (any declared migration reporting ``changed``). Load-bearing for the impact notice, not
        cosmetic: ``adapters_*.py`` is unioned into its op_kind's hashed dependency set
        (``effects_manifest.resolve_dependency_files``), so an edit here moves that capability's
        ``implementation_hash`` and stales any prior acceptance -- correct for a contract change,
        and something the operator must be TOLD rather than left to discover.

    withdrawn_continuity_claim_files: project-relative paths of the operator's OWN files
        that still carry one of the two already-delivered spellings of a continuity promise
        this product withdrew (see ``_WITHDRAWN_CONTINUITY_CLAIMS``). READ-ONLY -- nothing
        edits them; the correction is emitted into this pass's own notice instead. EVERY
        notice this pass writes names all of them, because the notice is overwritable and
        "already said once" is not "still on disk".

    withdrawn_continuity_claims_newly_named: the subset of the above not already named in
        an emitted correction. This is the TRIGGER half -- the only one that may cause a
        notice to be written, or the terminal line to print, on its own. Split from the
        field above after the single-field form erased the correction from the one notice
        path the standalone ``reconcile`` route overwrites every run.

    kernel_call_shape_drift: one entry per operator-authored stand-in for a sealed-kernel
        function that cannot accept the shape the delivered kernel now declares -- the
        CONTRACT question, asked of the same files every other pass here asks a ZONE
        question of. Re-derived from source on every pass and written to no durable
        queue, deliberately: see ``check_kernel_call_shape_conformance``'s section header
        for why this is reported rather than made blocking. Must be surfaced by
        ``render_reconcile_result`` AND by the notice: on a project whose only finding is
        this one, they are the only places it exists.

    capability_compatibility_not_recorded: the recorder's own sentence when this pass did
        NOT write the structural-compatibility record, and None when it did. Not an
        error channel -- nothing raises on any of the three ways it can happen, which is
        exactly what makes ignoring it silent: the pass wrote nothing, left any earlier
        record as it was, and would otherwise report a completed step. Set-reconciled
        every call (see ``record_capability_compatibility_state``), so it clears to None
        on the next run once the check records. Must be surfaced by
        ``render_reconcile_result``: it names a durable, blocking queue entry, and a
        field that writes blocking state but renders nothing is a silent switch-off.
    """
    operator_project_path: str
    from_version: str
    to_version: str
    mechanisms: List[MechanismReport] = field(default_factory=list)
    notice_path: Optional[str] = None
    migration_queue_path: Optional[str] = None
    stale_acceptance_reset: List[str] = field(default_factory=list)
    predicate_stubs_scaffolded: List["PredicateStubRemediation"] = field(default_factory=list)
    same_id_twins_healed: List[str] = field(default_factory=list)
    read_provisioner_violations: List["ReadProvisionerViolation"] = field(
        default_factory=list)
    adapter_enrolment_blocking_reason: Optional[str] = None
    undo_declaration_violations: List["UndoDeclarationViolation"] = field(
        default_factory=list)
    adapter_source_edits: List[str] = field(default_factory=list)
    tripwire_refusals: List[Dict[str, Any]] = field(default_factory=list)
    withdrawn_continuity_claim_files: List[str] = field(default_factory=list)
    withdrawn_continuity_claims_newly_named: List[str] = field(default_factory=list)
    capability_compatibility_not_recorded: Optional[str] = None
    kernel_call_shape_drift: List["KernelCallShapeDrift"] = field(default_factory=list)

    @property
    def any_affected(self) -> bool:
        return bool(self.mechanisms)

    @property
    def any_paused(self) -> bool:
        return any(m.paused for m in self.mechanisms)


# ===== Small stdlib helpers ====================================================

def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically AND DURABLY: temp file, fsync, replace, fsync PARENT
    DIRECTORY — preserving the destination's existing file mode (so an executable wrapper script
    stays executable; ``tempfile.mkstemp`` defaults to 0600, which would otherwise silently strip
    the exec bit on replace).

    ★ THE PARENT-DIRECTORY FSYNC WAS MISSING HERE, and the emitted writer's own docstring had
    already named the class: it calls the parent-directory fsync *"the part the project's other
    atomic writers omit"*. This was one of those omitters, and it is the writer that lays down
    pause markers during an operator's upgrade.

    `temp -> fsync(file) -> os.replace` makes the update ATOMIC: a reader sees the old bytes or
    the new bytes, never a torn mix. It does NOT make it DURABLE. The rename is a directory-entry
    change, so until the parent directory's own metadata is flushed the commit can be lost across
    a crash while the temp file it came from is already gone. For a pause record that is a
    FAIL-OPEN: the marker is what the write gate reads to refuse, so one reported as written and
    absent after a reboot is a refusal that is not on disk, and the capability is live again with
    nothing recording that it was ever held.

    Mirrors the emitted implementation exactly, including leaving the directory fsync UNGUARDED.
    A best-effort variant here would be a second, weaker implementation of one durability
    decision — the "two paths that must agree" shape — and the unguarded form already ships on
    these platforms in the emitted copy.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    preserved_mode = path.stat().st_mode if path.exists() else None
    fd, tmp = tempfile.mkstemp(prefix=".reconcile.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    if preserved_mode is not None:
        try:
            os.chmod(str(path), preserved_mode)
        except OSError:
            pass


# ===== 1. DETECT ================================================================

def scan_operator_mechanisms(
    operator_project_dir: Path,
    build_repo_root: Path,
    *,
    operator_code_dirs: Sequence[str] = OPERATOR_CODE_DIRS,
) -> Dict[str, List[Any]]:
    """Run the Task-5 scanner across the OPERATOR's own code (never the emitted
    ``agents/lib/external_write`` gate machinery) and group the violations found
    by the operator-project-relative path of the file they were found in.

    Returns ``{relpath: [Violation, ...]}`` — empty when nothing is affected.
    """
    operator_project_dir = Path(operator_project_dir).resolve()
    scan = _scan_module(Path(build_repo_root))
    by_relpath: Dict[str, List[Any]] = {}

    # B-opt2: fixed canonical dirs ∪ import-graph-discovered importers, deduped.
    targets: List[Path] = [
        operator_project_dir / d for d in operator_code_dirs
        if (operator_project_dir / d).is_dir()
    ]
    targets += discover_external_write_importers(operator_project_dir)

    seen: set = set()   # (resolved path, lineno, kind) -- a file under a canonical
                        # dir AND discovered as an importer is scanned once.
    for v in scan.scan_paths(targets):
        key = (Path(v.path).resolve().as_posix(), v.lineno, v.kind)
        if key in seen:
            continue
        seen.add(key)
        try:
            rel = Path(v.path).resolve().relative_to(operator_project_dir).as_posix()
        except ValueError:  # pragma: no cover - defensive
            rel = v.path
        by_relpath.setdefault(rel, []).append(v)
    return by_relpath


# ===== 2. SAFE-PAUSE (entrypoint level) =========================================

def _wrapper_relpath_for(writer_relpath: str) -> str:
    """The conventional entrypoint wrapper for a scheduled Python mechanism file:
    ``<dir>/<stem>.py`` -> ``<dir>/run_<stem>.sh`` — the SAME naming convention the
    wizard's own cron scaffolding already uses (a real emitted project's
    ``agents/cron/run_estate_upkeep.sh`` wrapping ``agents/cron/estate_upkeep.py``)."""
    p = Path(writer_relpath)
    return str(p.parent / f"run_{p.stem}.sh")


def _is_under_capability_dir(writer_relpath: str) -> bool:
    """(F-55 B1) True iff the flagged writer lives under the operator-capability
    directory (``agents/capabilities/`` in a real emitted project). Derived from
    the emitter's own ``DEFAULT_CAPABILITIES_REL`` — never hardcoded — so this
    stays correct if that convention ever moves. A capability in this shape has
    no ``run_<stem>.sh`` wrapper convention and is not cron/orchestrator-scheduled,
    so the entrypoint-level safe-pause mechanism does not structurally apply to
    it; see ``reconcile_upgrade``'s ``broken_requires_migration`` branch."""
    prefix = DEFAULT_CAPABILITIES_REL.as_posix().rstrip("/") + "/"
    return Path(writer_relpath).as_posix().startswith(prefix)


# (xvendor round-2, R2-1) The production scaffold
# (capability_code_scaffold.py's ``capability_module_stem``) writes a
# capability's module as ``agents/capabilities/<capability_id>_capability.py``
# -- so the file's own STEM carries this suffix, but its descriptor ``id`` (in
# security/capability_descriptors.json) equals the BARE ``capability_id``,
# with NO suffix. Before this fix, every mechanism_id derived below was the
# raw ``Path(relpath).stem`` -- WITH the suffix -- so ``resolve_paused_op_kinds``
# (which requires a descriptor entry with ``id == mechanism_id``) could never
# join against a REAL scaffolded capability's descriptor: the join silently
# failed, no ``paused_op_kinds`` marker was ever written, and the
# broken_requires_migration runtime-block fix (xvendor Finding-1) was
# defeated for every real capability. (The pre-fix regression test used a
# fixture filename with NO ``_capability`` suffix at all -- a real-emitted-
# path overfit that could never exercise this join.)
CAPABILITY_MODULE_SUFFIX = "_capability"


def _capability_mechanism_id(writer_relpath: str) -> str:
    """Normalize the mechanism_id for a flagged writer: strip exactly ONE
    trailing ``_capability`` suffix, but ONLY for a file under the
    operator-capability directory (see ``_is_under_capability_dir``) --
    never for a cron/scripts writer, whose mechanism_id is its plain file
    stem and must not be altered. Making ``mechanism_id == capability_id ==
    descriptor id`` here is what makes ``resolve_paused_op_kinds``'s descriptor
    lookup, the ``capability_identity`` alias index, and every other per-id
    consumer agree with each other and with the id the rebuild-paused-
    capability flow (Task B4, F-77) rebuilds under -- it keeps the SAME id
    rather than having the operator re-declare a new one. For a
    CAPABILITY-dir writer this value is ALSO what the pause-marker filename
    and migration-queue entry are keyed on (see ``_migration_identity``,
    below, which is identical to this for that shape). For a BESPOKE writer
    it no longer is -- see ``_migration_identity``."""
    stem = Path(writer_relpath).stem
    if _is_under_capability_dir(writer_relpath) and stem.endswith(CAPABILITY_MODULE_SUFFIX):
        return stem[: -len(CAPABILITY_MODULE_SUFFIX)]
    return stem


_NON_IDENTITY_CHARS_RE = re.compile(r"[^A-Za-z0-9]+")


def _migration_identity(
    writer_relpath: str,
    colliding_bespoke_stems: "frozenset[str]" = frozenset(),
) -> str:
    """(F-3A fix -- the root-cause fix for a validation-stop finding) The
    identity key used ONLY for three things: the pending-migrations queue's
    dedup/replace key (``_append_migration_request``), that same queue
    entry's ``mechanism_id`` field, and the pause-marker / pause-state
    FILENAME (``_pause_marker_path`` / ``_pause_state_path``). Never used for
    anything that needs to match the legacy per-capability_id/module-stem
    convention: the Orchestrator cron-route match
    (``_orchestrator_routed_entrypoint``), the descriptor ``id`` join in
    ``resolve_paused_op_kinds``, and the ``capability_identity`` module-stem
    resolve in ``_reset_accepted_for_scanner_red_capability`` all keep
    receiving ``_capability_mechanism_id``'s legacy value unchanged -- see
    ``reconcile_upgrade``'s call sites, which pass the two different values
    to the right places on purpose.

    For a CAPABILITY-dir writer (``_is_under_capability_dir``), this is
    IDENTICAL to ``_capability_mechanism_id`` -- unchanged, byte-for-byte.
    Many consumers depend on mechanism_id == capability_id == descriptor id
    for that shape (see ``_capability_mechanism_id``'s own docstring and this
    task's brief); this function must never diverge from it there.

    For a BESPOKE writer (anything else -- a cron/scripts mechanism, or a
    hand-rolled runner with no descriptor at all) whose bare file STEM is
    NOT in ``colliding_bespoke_stems`` (build-lead decision: relpath-keying is
    a real cost -- it degrades a clean id like "estate_upkeep" to
    "agents_cron_estate_upkeep" -- so it is paid ONLY by a writer that
    actually needs it), this returns the plain stem unchanged: identical to
    the pre-F-3A behavior, and identical to ``_capability_mechanism_id`` for
    that writer.

    For a BESPOKE writer whose stem IS in ``colliding_bespoke_stems``
    (``reconcile_upgrade`` computes this as a pre-pass: every bare stem shared
    by 2+ bespoke writers discovered in the SAME reconcile pass), this derives
    from the file's FULL project-relative path, with a short deterministic
    hex digest of that exact relpath appended -- e.g.
    ``agents/inbox/runner.py`` -> ``agents_inbox_runner_<8-hex-digest>``. The
    digest is what makes this GENUINELY collision-free (not just "usually
    distinct"): ``_NON_IDENTITY_CHARS_RE`` collapses every run of non-
    alphanumeric characters to a single "_", which is lossy -- e.g.
    ``agents/a.b/runner.py`` and ``agents/a-b/runner.py`` both normalize to
    the identical ``agents_a_b_runner`` -- so the normalized path ALONE is not
    a safe uniqueness guarantee once two colliding-stem writers also happen to
    normalize to the same string. Appending ``sha1(writer_relpath)[:8]``
    closes that gap: two DIFFERENT relpaths can never collide on both the
    normalized prefix AND the digest of their own (necessarily different)
    exact string. This is the actual bug this task fixes: the estate's real
    ``agents/inbox/runner.py`` and a hypothetical ``agents/upkeep/runner.py``
    both normalized to the SAME bare-stem mechanism_id ("runner") under the
    old scheme, so the second one processed in a single ``reconcile_upgrade``
    pass silently REPLACED the first's migration-queue entry
    (``_append_migration_request``'s own dedup-by-mechanism_id convention),
    and both wrappers' pause-marker guard blocks pointed at the exact same
    ``.wizard/paused-mechanisms/runner.*`` pair -- pausing (or later
    un-pausing) one falsely paused/unpaused the other too.

    Safe specifically because bespoke writers have no descriptor entry to
    begin with (add-capability's id-declaration convention only applies under
    ``agents/capabilities/``), so nothing downstream ever needed to join back
    on the legacy stem for them -- and a bespoke writer's live-write runtime
    block (when one is installed) keeps working regardless of what its marker
    is named.

    ★ THE REASON FOR THAT LAST CLAUSE WAS CORRECTED 2026-08-22; the CONCLUSION
    still holds and the old reason no longer does. This paragraph used to say
    the block survives because the gate's paused-marker loader
    ``write_gate._load_paused_op_kinds`` "globs every ``*.json`` ... and unions
    their ``paused_op_kinds`` content, filename-agnostic". **That function no
    longer exists.** It was replaced by ``write_gate._load_capability_holds``,
    which is NOT filename-agnostic: it reads each marker's own declared
    capability id and applies a corroborated-only rule, so a declared id that
    disagrees with its filename is treated as corrupt and refuses everything.

    The conclusion survives for a DIFFERENT reason, and it is worth stating
    because it is the one a future reader needs: a marker that declares no
    capability id contributes its operation kinds to the loader's
    ``unattributed`` set, and the gate's coarse refusal reads the union of
    attributed AND unattributed kinds. So an unattributed bespoke marker still
    blocks its own operation kinds -- filename-independently, but by falling
    into the unattributed bucket rather than by the loader ignoring filenames.

    That distinction is load-bearing elsewhere: because such a marker declares
    no capability, the hold-log derivation cannot name a subject for it and
    refuses outright, so a project holding a paused bespoke writer has no hold
    log at all. That is a known, pinned deferral rather than an oversight --
    see the bespoke-marker deferral tests alongside the derivation itself. See this task's brief ("Locked
    design") for the full analysis of every verified consumer."""
    if _is_under_capability_dir(writer_relpath):
        return _capability_mechanism_id(writer_relpath)
    p = Path(writer_relpath)
    stem = p.stem
    if stem not in colliding_bespoke_stems:
        return stem
    relpath_no_suffix = (p.parent / p.stem).as_posix()
    normalized = _NON_IDENTITY_CHARS_RE.sub("_", relpath_no_suffix).strip("_") or stem
    digest = hashlib.sha1(writer_relpath.encode("utf-8")).hexdigest()[:8]
    return f"{normalized}_{digest}"


def _migrate_legacy_bespoke_identity(
    operator_project_dir: Path,
    writer_relpath: str,
    legacy_id: str,
    migration_id: str,
) -> None:
    """(F-3A, Step 5 -- legacy-marker cleanup) A project that ran an
    upgrade-reconcile BEFORE this fix existed may carry a pause marker/state
    pair and a pending-migrations queue entry keyed on the OLD bare-stem
    identity (``legacy_id``) for a bespoke writer this fix now keys on its
    full relpath instead (``migration_id``). Left alone, that stale artifact
    would become an ORPHAN forever: nothing after this fix ever looks it up
    again by the old key, so it would neither get cleaned up nor kept
    coherent with the new one.

    No-op when ``legacy_id == migration_id`` (every capability-dir writer,
    and any bespoke writer whose derived key happens to already equal its
    legacy stem) or when no legacy artifact for THIS EXACT ``writer_relpath``
    exists. Deliberately checks the ``writer_relpath`` recorded INSIDE the
    old marker/queue-entry content before touching anything -- never a blind
    match on the bare stem alone, since an unrelated writer could coincidentally
    share that same legacy stem (that ambiguity is exactly what this fix
    closes; this cleanup must not re-introduce it by cross-wiring two
    different writers' state during migration). CRITICAL invariant fixed here:
    the legacy marker/state files are removed ONLY inside the confirmed-match
    branch below -- never as an unconditional sibling of that check. The
    unconditional form (present before this fix) deleted ANY legacy artifact
    at ``legacy_id`` the moment it existed on disk, even when its recorded
    ``writer_relpath`` belonged to a DIFFERENT writer that coincidentally
    shared the same legacy stem -- destroying that other writer's own live
    pause state.

    Also fixes a second, related fail-open: if ``writer_relpath``'s
    conventional wrapper was ALREADY safe-paused by an EARLIER reconcile pass
    (before this identity split existed), its inserted guard block is a frozen
    string that literally names the legacy marker FILENAME --
    ``_safe_pause_entrypoint`` never rewrites an existing guard (idempotent on
    ``_GUARD_BEGIN in original``). Deleting the legacy marker file without
    also updating that frozen reference would leave the guard's ``-e`` check
    pointing at nothing, silently UN-PAUSING an already-paused writer even
    though its pause state was "carried forward" onto the new key. See
    ``_rewrite_wrapper_guard_marker_id``, called below BEFORE the legacy files
    are removed, which keeps the guard and an existing marker in agreement --
    the invariant: a writer that was paused stays paused across this rekey.

    Carries the pause state FORWARD onto the new key (never silently drops
    an operator's existing pause) and removes the stale legacy-keyed
    marker/state files and queue entry so no orphan is left behind.

    Cut 1.4 fold (Finding #5b -- non-blocking minor, deferred): this only
    migrates the FORWARD direction (bare-stem `legacy_id` -> relpath-keyed
    `migration_id`, the shape a NEW stem collision produces). It does not
    handle the REVERSE transition: a writer that was relpath-keyed in some
    EARLIER pass (because it collided with another same-stem writer back
    then) whose collision no longer exists today (e.g. the other writer was
    removed) -- a fresh `migration_id` computation for it would now resolve
    back to the bare stem, but nothing here migrates a relpath-keyed marker
    back down to a stem-keyed one. The result is a stale relpath-keyed
    marker/state file left as an orphan. This is NOT a safety gap: the
    wrapper's guard block still literally references that same relpath-keyed
    `.pause` filename (see `_guard_block`/`_rewrite_wrapper_guard_marker_id`),
    so the writer correctly stays paused either way -- only the orphaned
    file's cleanup is deferred."""
    if legacy_id == migration_id:
        return
    operator_project_dir = Path(operator_project_dir)

    legacy_state_path = _pause_state_path(operator_project_dir, legacy_id)
    legacy_marker_path = _pause_marker_path(operator_project_dir, legacy_id)
    if legacy_state_path.exists():
        try:
            legacy_state = json.loads(legacy_state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            legacy_state = None
        if isinstance(legacy_state, dict) and legacy_state.get("writer_relpath") == writer_relpath:
            entrypoint_relpath = legacy_state.get("entrypoint_relpath") or _find_entrypoint(
                operator_project_dir, writer_relpath)
            # (F-3A residual fix) Capture whether the guard rewrite actually
            # succeeded -- previously discarded -- so the legacy `.pause`
            # unlink below can be gated on it. If it did NOT succeed, only
            # proceed with the unlink when there is no live guard reference
            # left to break (see `_wrapper_guard_still_references_legacy_marker`);
            # a guard that still names the legacy marker must keep that
            # marker file on disk, even as an orphan, rather than be
            # silently un-paused.
            safe_to_unlink_legacy_marker = True
            if entrypoint_relpath:
                rewrite_succeeded = _rewrite_wrapper_guard_marker_id(
                    operator_project_dir, entrypoint_relpath, legacy_id, migration_id)
                if not rewrite_succeeded:
                    safe_to_unlink_legacy_marker = not _wrapper_guard_still_references_legacy_marker(
                        operator_project_dir, entrypoint_relpath, legacy_id)

            new_state_path = _pause_state_path(operator_project_dir, migration_id)
            new_marker_path = _pause_marker_path(operator_project_dir, migration_id)
            if not new_state_path.exists():
                legacy_state["mechanism_id"] = migration_id
                _atomic_write(
                    new_state_path,
                    json.dumps(legacy_state, indent=2, sort_keys=True,
                               ensure_ascii=False) + "\n",
                )
            if legacy_marker_path.exists() and not new_marker_path.exists():
                new_marker_path.parent.mkdir(parents=True, exist_ok=True)
                new_marker_path.write_text("", encoding="utf-8")

            # (CRITICAL fix) Remove the legacy files ONLY here, inside the
            # confirmed writer_relpath match -- see the docstring above. A
            # legacy artifact that did NOT match this writer_relpath is left
            # completely untouched: it belongs to someone else.
            #
            # (F-3A residual fix) The `.pause` sentinel specifically is
            # further gated on `safe_to_unlink_legacy_marker`: the state
            # `.json` is always cleaned up (nothing reads it by the legacy
            # key any more), but the `.pause` file a still-un-rewritten guard
            # references must be left in place -- an orphaned marker file is
            # an acceptable cost; a silently un-paused writer is not.
            stale_paths = [legacy_state_path]
            if safe_to_unlink_legacy_marker:
                stale_paths.append(legacy_marker_path)
            for stale in stale_paths:
                try:
                    stale.unlink()
                except OSError:
                    pass

    queue_path = operator_project_dir / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(queue_path.read_text(encoding="utf-8")) if queue_path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    filtered = [
        e for e in existing
        if not (isinstance(e, dict) and e.get("mechanism_id") == legacy_id
                and e.get("writer_relpath") == writer_relpath)
    ]
    if len(filtered) != len(existing):
        _atomic_write(
            queue_path,
            json.dumps(filtered, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        )


def _find_entrypoint(operator_project_dir: Path, writer_relpath: str) -> Optional[str]:
    candidate = _wrapper_relpath_for(writer_relpath)
    if (Path(operator_project_dir) / candidate).is_file():
        return candidate
    return None


def _orchestrator_routed_entrypoint(
    operator_project_dir: Path, mechanism_id: str,
) -> Optional[str]:
    """Detect the OTHER scheduling shape: a scheduled job invoked through the
    Orchestrator (the wizard's default scheduling model — see
    ``agent_emitter._orchestrator_invocation``, which embeds a literal
    ``agent=<agent_id> cadence=...`` trigger string into ``cron_config.md``),
    rather than a dedicated ``run_<stem>.sh`` wrapper script.

    There is no per-mechanism wrapper FILE to gate in this shape — the
    Orchestrator invocation is a single inline command this module does not own
    or safely rewrite (doing so is out of this module's scope; it would mean
    editing the Orchestrator's own routing, not an operator-authored mechanism
    file). So this is DETECTION-only: it never causes anything to be paused, and
    the reconcile loop / notice renderer word this shape honestly (no auto-pause
    happened, so no continuity claim is made about it either — deny-by-default).

    Returns the ``cron_config.md`` relpath when a matching scheduled row is
    found for ``mechanism_id``, else None.
    """
    cron_config = Path(operator_project_dir) / CRON_CONFIG_REL
    if not cron_config.is_file():
        return None
    try:
        text = cron_config.read_text(encoding="utf-8")
    except OSError:
        return None
    marker = f"agent={mechanism_id} "
    if marker in text or text.rstrip().endswith(f"agent={mechanism_id}"):
        return CRON_CONFIG_REL
    return None


def _detect_entangled_read_outputs(source_text: str) -> List[str]:
    """Which read/report-shaped keywords (see ``_READ_OUTPUT_INDICATORS``) this
    file's own source (function names, docstrings, comments) surfaces — a
    heuristic (disclosed bound: textual, not semantic) signal that the SAME
    file/entrypoint that was just paused also produces read-only output the
    operator relies on. Order-stable and de-duplicated for deterministic notice
    wording."""
    lowered = source_text.lower()
    return [kw for kw in _READ_OUTPUT_INDICATORS if kw in lowered]


def _classify_read_output_entanglement(
    operator_project_dir: Path,
    writer_relpath: str,
    flagged_relpaths: Sequence[str],
) -> Tuple[Optional[bool], Optional[str], List[str]]:
    """Classify whether the entrypoint just paused ALSO carries read-only
    outputs the operator relies on (entangled) or whether a genuinely separate,
    positively-verified read-only entrypoint survives the pause untouched
    (separate). DENY-BY-DEFAULT: only returns ``(False, <relpath>, [])`` when a
    companion is POSITIVELY verified; every other case returns
    ``carries_read_outputs`` as ``True`` (entangled) or ``None`` (unknown), and
    both are treated identically by ``render_impact_notice`` — never a
    continuity promise without positive proof.

    Returns ``(carries_read_outputs, separate_readonly_entrypoint, labels)``.
    """
    writer_path = Path(operator_project_dir) / writer_relpath
    try:
        source_text = writer_path.read_text(encoding="utf-8")
    except OSError:
        return None, None, []

    labels = _detect_entangled_read_outputs(source_text)
    if labels:
        return True, None, labels

    # No entanglement signal in the writer's OWN file -- look for a genuinely
    # separate, verified read-only companion using the <stem><suffix> naming
    # convention. A candidate only counts as "verified" when it (a) exists,
    # (b) carries no scan violations of its own, and (c) has its own wrapper
    # that is neither missing nor already gated by this module.
    stem_path = Path(writer_relpath)
    for suffix in _READONLY_COMPANION_SUFFIXES:
        candidate_relpath = str(stem_path.parent / f"{stem_path.stem}{suffix}.py")
        candidate_file = Path(operator_project_dir) / candidate_relpath
        if not candidate_file.is_file():
            continue
        if candidate_relpath in flagged_relpaths:
            continue  # it has violations of its own -- not verified read-only
        candidate_wrapper_relpath = _wrapper_relpath_for(candidate_relpath)
        candidate_wrapper = Path(operator_project_dir) / candidate_wrapper_relpath
        if not candidate_wrapper.is_file():
            continue
        try:
            wrapper_text = candidate_wrapper.read_text(encoding="utf-8")
        except OSError:
            continue
        if _GUARD_BEGIN in wrapper_text:
            continue  # already paused itself -- not a surviving continuity path
        return False, candidate_wrapper_relpath, []

    return None, None, []


# ===== F-55 B2: paused_op_kinds resolution + the paused_live_write writer =====

def _load_capability_descriptor_set(operator_project_dir: Path) -> List[Dict[str, Any]]:
    """Fail-safe loader for the operator project's descriptor set
    (security/capability_descriptors.json). Mirrors write_gate.load_descriptor_set's
    own fail-safe convention exactly: absent / unreadable / malformed / non-array all
    resolve to [] -- never raises."""
    path = Path(operator_project_dir) / CAPABILITY_DESCRIPTOR_SET_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _extract_op_kind_literal(source_text: str) -> List[str]:
    """Statically extract a module-level ``OP_KIND = "<literal>"`` string
    assignment from a capability module's own source -- AST parse only, NEVER
    imported/executed (this module never runs operator-authored code).
    ``capability_code_scaffold.py``'s ``render_capability_module`` bakes exactly
    this constant into every emitted CAPABILITY-zone module (the SAME file
    this reconcile module flags under ``agents/capabilities/``) -- duplicated
    verbatim from its paired adapter module's own ``OP_KIND`` constant by
    design (see that template's own docstring on why it is duplicated, not
    imported). Returns ``[]`` when the source does not parse, or carries no
    such literal string assignment -- fail-closed/empty-safe, never guesses.

    MODULE-LEVEL ONLY (matches the docstring's own claim): this scans
    ``tree.body`` directly -- the top-level statement list of the parsed
    module -- rather than ``ast.walk`` (which would also visit an ``OP_KIND``
    assignment nested inside a function/class/branch). The emitted form this
    function targets (``capability_code_scaffold.py``'s
    ``render_capability_module``) always writes ``OP_KIND = "..."`` at
    module scope, so restricting the scan here can never miss the real
    literal -- it only prevents an unrelated nested ``OP_KIND`` name (e.g.
    inside a helper function) from being picked up by mistake."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        if isinstance(target, ast.Name) and target.id == "OP_KIND":
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return [value.value]
    return []


def resolve_paused_op_kinds(
    operator_project_dir: Path,
    mechanism_id: str,
    writer_relpath: str,
    descriptor_set: Sequence[Dict[str, Any]],
) -> List[str]:
    """(F-55 B2) Resolve the normalized ``paused_op_kinds`` for a flagged
    capability -- the value recorded into its pause-state marker so the
    emitted write_gate's runtime deny-branch (write_gate.evaluate_write_gate /
    PAUSED_MECHANISMS_DIR) can key on it.

    DESIGN NOTE -- a disclosed resolution of a real schema gap, not a
    pre-existing pinned mapping: the descriptor-entry schema
    (capability_registration.REGISTERED_ENTRY_KEYS /
    capability_descriptor_registry.ENTRY_KEYS) carries id / name /
    action_class / risk_class / recovery_profile_ref / declared_test_target /
    blast_radius_cap / accepted / phase_id -- NEVER an op_kind field. A
    descriptor entry therefore cannot answer "which op_kind" directly.

    Nor is it resolved indirectly through the contract registry -- but the
    REASON has changed, and this note used to state the old reason as
    verified fact. Its superseded wording, quoted so the correction is
    legible rather than silent: "(confirmed: OperationContract itself
    carries no capability/descriptor id either -- the two are joined only by
    an Operation instance's own surface/op_kind pair ...)". Both halves are
    false now. OperationContract carries a `capability_id`, and the
    capability -> descriptor join is spelled once, in
    external_write/write_gate.py's `_matching_entries`, as
    `entry["id"] == capability_id` AND `entry["risk_class"] == risk_class`;
    an Operation's `surface` is not read by that join at all. A sentence
    prefixed "confirmed:" is precisely the one a later reader will not
    re-check, so the two bodies -- `OperationContract` in
    external_write/contracts.py and `_matching_entries` in
    external_write/write_gate.py, each stating its own rule in its own
    docstring -- are what is authoritative here. If they and this paragraph
    ever disagree again, they are right and this paragraph is stale.

    What that leaves unchanged is the behavior below. A contract's
    `capability_id` is an owner claim declared by the capability's OWN code
    and used only as corroboration -- never as a trusted selector -- and it
    defaults to None, so routing descriptor -> contract -> op_kind through it
    would mean reading an untrusted and usually-absent field. So "resolved
    from the capability's descriptor entry" stays a two-part, fail-closed
    lookup:
      1. a descriptor entry with ``id == mechanism_id`` must EXIST -- the
         documented add-capability convention (descriptor id == capability_id
         == mechanism_id/file-stem; see wizard/skills/add-capability.md).
         Absent entry => ``[]`` (empty-safe, per this task's explicit
         contract -- never guesses at an op_kind for an undeclared
         capability).
      2. the actual op_kind VALUE is read from the flagged file's OWN
         SOURCE, never invented: capability_code_scaffold.py's emitted
         CAPABILITY-zone module (exactly the file this reconcile module
         flags) carries a literal ``OP_KIND = "..."`` module-level constant
         (render_capability_module / _CAPABILITY_MODULE_TEMPLATE) -- parsed
         statically by ``_extract_op_kind_literal``.
    Returns ``[]`` if either step fails to resolve -- fail-closed/empty-safe,
    never fabricates an op_kind."""
    has_descriptor = any(
        isinstance(e, dict) and e.get("id") == mechanism_id for e in descriptor_set
    )
    if not has_descriptor:
        return []
    writer_path = Path(operator_project_dir) / writer_relpath
    try:
        source_text = writer_path.read_text(encoding="utf-8")
    except OSError:
        return []
    return _extract_op_kind_literal(source_text)


# ===== Task B2 (F-75): missing-adapter-evidence-predicate auto-scaffold =====
#
# A DIFFERENT axis than every mechanism above: those are all driven off the AST
# bypass SCANNER (scan_operator_mechanisms), which only ever flags operator code
# that writes AROUND the gate. An existing capability that is fully gate-
# conformant -- its write path was never rewritten, the scanner has nothing to
# flag -- can STILL fall out of compliance when a contract-changing upgrade adds
# a NEW name to the shared `evidence.REQUIRED_EVIDENCE_PREDICATES` tuple (Task
# B1, F-74) that this capability's adapter, built against the OLDER contract,
# does not declare. Before this task there was no remediation for that gap at
# all (F-75): the capability would simply start failing self-QA/proof-time with
# no hint at what to do about it beyond diff-archaeology.
#
# Detection here therefore enumerates every capability the project KNOWS about
# via `capability_identity.build_capability_index` (one canonical_id per
# `agents/capabilities/<id>_capability.py` on disk) -- not just the
# scanner-flagged ones -- and, for each with an adapter module on disk
# (`agents/lib/external_write/adapters_<id>.py`, the exact filename
# `capability_code_scaffold.py`'s `CapabilityCodeSpec.adapter_module_stem`
# always emits), statically checks that module's own source (AST-parsed only,
# NEVER imported/executed -- same discipline as `_extract_op_kind_literal`
# above) for which required predicate names its Adapter class does not define.

@dataclass
class PredicateStubRemediation:
    """(Task B2, F-75) One capability whose adapter was auto-scaffolded with a
    FAILING `NotImplementedError` stub for a required evidence predicate a
    contract upgrade added that this capability's adapter -- built under an
    earlier contract -- did not declare. NEVER a passing stub (see
    `capability_code_scaffold.render_missing_evidence_predicate_stub`'s own
    anti-trust-theater docstring). The capability's proof/acceptance stays
    refused until a real implementation replaces the stub -- `capability_
    invariants` Check 7 and `copy_run_proof.validate_copy_run_proof` both
    still gate on the predicate actually WORKING, not merely existing (see
    those modules' own fixes for this same task)."""
    canonical_id: str
    adapter_relpath: str
    missing_predicates: List[str]


def _append_missing_predicate_migration_request(
    operator_project_dir: Path,
    canonical_id: str,
    adapter_relpath: str,
    missing_predicates: Sequence[str],
    from_version: str,
    to_version: str,
) -> Path:
    """(Task B2, F-75) Land (or refresh) a durable, disk-first repair task in
    the SAME pending-migrations queue `_append_migration_request` writes to --
    the dedicated `wizard/skills/rebuild-paused-capability.md` flow reads and
    drives this queue (Task B4, F-77), so this reuses that existing hand-off
    (the "standard rebuild loop" this task's own brief points at) rather than
    inventing a second queue. `wizard/skills/add-capability.md`'s Step A used
    to surface ANY entry here generically; B4 replaced that with a direct
    hand-off to `rebuild-paused-capability` instead, since add-capability's
    own scope is a genuinely new capability only and dead-ended a naive
    operator trying to rebuild an existing paused one.

    Idempotent: re-running an upgrade REPLACES this capability's existing
    entry (keyed on mechanism_id) rather than duplicating it -- mirrors
    `_append_migration_request`'s own convention exactly.

    Distinguished from a scanner-violation entry by `"kind":
    "missing_evidence_predicates"` and a `missing_predicates` field; no
    `violations` list (there is no bypass violation here -- this capability's
    write path is unchanged and still gate-conformant; it is simply missing a
    NEWLY required adapter method)."""
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    existing = [
        e for e in existing
        if not (isinstance(e, dict) and e.get("mechanism_id") == canonical_id
                and e.get("kind") == "missing_evidence_predicates")
    ]
    missing_joined = "/".join(missing_predicates)
    existing.append({
        "mechanism_id": canonical_id,
        "writer_relpath": adapter_relpath,
        "entrypoint_relpath": None,
        "requested_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "kind": "missing_evidence_predicates",
        "missing_predicates": list(missing_predicates),
        "reason": (
            "a contract upgrade added a required adapter evidence predicate "
            f"({missing_joined}) this capability's adapter did not declare -- a "
            "FAILING stub has been auto-scaffolded so the gap is visible instead "
            "of hidden; the capability stays paused/refused until a real "
            "implementation replaces it"
        ),
        "suggested_next_step": (
            "Use the rebuild-paused-capability flow: implement the real "
            f"{missing_joined} predicate method(s) auto-scaffolded in "
            f"{adapter_relpath} (they currently raise NotImplementedError), "
            "then let that flow carry this capability through proof and "
            "acceptance again."
        ),
        "status": "pending",
    })
    _atomic_write(path, json.dumps(existing, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return path


def _append_ambiguous_adapter_registration_manual_repair_request(
    operator_project_dir: Path,
    canonical_id: str,
    adapter_relpath: str,
    from_version: str,
    to_version: str,
    *,
    kind: str = "ambiguous_adapter_registration",
    reason: Optional[str] = None,
    suggested_next_step: Optional[str] = None,
) -> Path:
    """(F-1) Land (or refresh) a manual-repair task in the SAME
    pending-migrations queue `_append_missing_predicate_migration_request`
    writes to, for a capability whose adapter module has AT LEAST ONE
    module-level `register_adapter(...)` call this pass could not uniquely
    resolve to a single class (0 or >1 same-named candidates, or a
    non-constructor-call argument -- see `capability_code_scaffold.
    resolve_registered_adapter_classes`'s own docstring). Never guessed at:
    this pass scaffolds NOTHING for that registration -- a human (or a
    human-in-the-loop agent) must resolve the ambiguity by hand before any
    evidence-predicate stub can be safely targeted at it.

    Distinguished from a `missing_evidence_predicates` entry by `"kind":
    "ambiguous_adapter_registration"` -- keyed on BOTH `mechanism_id` and
    `kind` (not `mechanism_id` alone) so this entry and a co-existing
    `missing_evidence_predicates` entry for the SAME capability (e.g. one
    registration in a multi-adapter module is ambiguous while another
    resolves cleanly and genuinely needs a stub) never clobber each other.
    Idempotent: re-running an upgrade REPLACES this capability's existing
    entry of this SAME (mechanism_id, kind) pair rather than duplicating it.

    Reused (never duplicated) for a SECOND, unrelated cause via the
    `kind`/`reason`/`suggested_next_step` overrides: a `register_adapter(...)`
    call whose target class resolves fine but whose OP_KIND itself could not
    be read by `topology.discover_declarations` (see
    `AdapterAttributionUnresolvedError`). That cause is ADAPTER-scoped, not
    capability-scoped -- a property of the FILE, exactly like
    `adapter_migration_refused`/`adapter_enrolment_unreadable` below -- so
    its caller passes the adapter's own stem as `canonical_id` and a
    distinct `kind` ("adapter_registration_unresolved"), never the class-
    ambiguity kind's default identity space or wording. One queue-writing
    mechanism, two causes -- never guessing an id for either."""
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    existing = [
        e for e in existing
        if not (isinstance(e, dict) and e.get("mechanism_id") == canonical_id
                and e.get("kind") == kind)
    ]
    existing.append({
        "mechanism_id": canonical_id,
        "writer_relpath": adapter_relpath,
        "entrypoint_relpath": None,
        "requested_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "kind": kind,
        "reason": reason or (
            "this adapter module has a register_adapter(...) call whose "
            "target class could not be uniquely identified by static "
            "analysis -- the evidence-predicate migrator refuses to guess "
            "which class to check or repair"
        ),
        "suggested_next_step": suggested_next_step or (
            f"Open {adapter_relpath} and confirm which class each "
            "register_adapter(...) call registers (it must be a direct "
            "ClassName() constructor call naming exactly one class defined "
            "in this module), then check that class by hand against the "
            "required evidence predicates."
        ),
        "status": "pending",
    })
    _atomic_write(path, json.dumps(existing, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return path


def record_adapter_migration_refusals(
    operator_project_dir: Path,
    refusals: Sequence[Tuple[str, "AdapterMigrationOutcome"]],
    *,
    from_version: str,
    to_version: str,
) -> None:
    """Persist EXACTLY the set of migrations that declined to act this run.

    A refusal that exists only as a return value is how a remediation the
    operator needed goes missing -- the one that matters most is "there is more
    than one registered adapter class, so this has to be moved by hand", which is
    a dead end unless it lands somewhere durable and visible.

    Set-reconciled, not append-only: entries of this kind are rebuilt from THIS
    run's outcomes, so a refusal whose cause has since been fixed disappears on
    the next reconcile. Append-only would be a permanent block -- this entry kind
    records no content hash (so the auto-reaper cannot clear it) and carries no
    canonical id the acceptance flow can match, which would leave a repaired
    project blocked with no operator-reachable way out.

    Single authority: only entries of this kind are added or removed; every other
    entry is left exactly as found. A benign "nothing to do" outcome (structural
    ``TransformResult.benign`` / ``AdapterMigrationOutcome.benign``, never prose
    matching -- see ``TransformResult``'s own docstring) is never recorded -- a
    blocking entry in an already-correct project is a guard nobody reads.
    """
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []

    kept = [e for e in existing
            if not (isinstance(e, dict)
                    and e.get("kind") == "adapter_migration_refused")]

    for canonical_id, outcome in refusals:
        if outcome.benign:
            continue
        kept.append({
            "mechanism_id": canonical_id,
            "writer_relpath": outcome.relpath,
            "entrypoint_relpath": None,
            "requested_at": _utcnow_iso(),
            "from_version": from_version,
            "to_version": to_version,
            "kind": "adapter_migration_refused",
            "migration_name": outcome.migration_name,
            "reason": outcome.reason,
            "suggested_next_step": (
                f"Ask your assistant to look at {outcome.relpath} and finish this "
                "update by hand. It stopped rather than guess, so nothing has been "
                "changed in that file."),
            "status": "pending",
        })

    if kept == existing:
        return
    _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


#: Adapter modules the wizard itself ships into every project. They are
#: emitted-lib code, refreshed by the upgrade's own file delivery, and are never
#: migration targets: rewriting one in an operator's project would damage a
#: working shipped adapter. Kept as a name set rather than a zone lookup because
#: this decision is about provenance (who wrote the file), not about zoning.
_SHIPPED_ADAPTER_MODULE_NAMES = frozenset({"adapters.py", "adapters_gmail.py"})

_OPERATOR_ADAPTER_MANIFEST_REL = (
    DEFAULT_EXTERNAL_WRITE_REL / "operator_adapters.json").as_posix()


@dataclass(frozen=True)
class AdapterTargets:
    """The adapter modules this upgrade may rewrite.

    ``manifest_blocking_reason`` is set when an enrolment manifest is PRESENT but
    unusable. In that state ``relpaths`` is deliberately empty: migrating the
    subset the filename convention happens to find, and reporting success, is
    precisely the false green this resolution exists to prevent. The caller
    turns the reason into a durable blocking entry.
    """

    relpaths: Tuple[str, ...] = ()
    manifest_blocking_reason: Optional[str] = None


def resolve_adapter_migration_targets(
    operator_project_dir: Path,
    canonical_ids: Sequence[str],
) -> AdapterTargets:
    """Resolve which adapter modules the declared migration set may rewrite.

    Two sources, UNIONED, never one instead of the other:

      * the explicit enrolment manifest ``operator_adapters.json`` -- the typed
        source of truth the runtime registry already reads. Authoritative when
        present.
      * the ``adapters_<canonical_id>.py`` filename convention -- kept for
        installs that predate the manifest.

    The union is what closes the observed gap: an enrolled adapter whose filename
    does not match its capability's canonical id is invisible to the convention,
    and an install predating the manifest is invisible to the manifest.

    A PRESENT-but-unusable manifest is a fail-closed block, never a silent
    fallback. An ABSENT manifest is a clean no-op -- most installs have none.
    """
    root = Path(operator_project_dir)
    lib_rel = DEFAULT_EXTERNAL_WRITE_REL.as_posix()
    found: List[str] = []

    manifest_path = root / _OPERATOR_ADAPTER_MANIFEST_REL
    if manifest_path.exists():
        try:
            raw = manifest_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return AdapterTargets(
                (),
                f"the list of adapters you have added ({_OPERATOR_ADAPTER_MANIFEST_REL}) "
                f"could not be read ({exc.__class__.__name__}), so this upgrade "
                "cannot tell which of them still need updating")
        try:
            data = json.loads(raw)
        except ValueError:
            return AdapterTargets(
                (),
                f"the list of adapters you have added ({_OPERATOR_ADAPTER_MANIFEST_REL}) "
                "is not readable as a list, so this upgrade cannot tell which of "
                "them still need updating")
        if not isinstance(data, list) or any(
                not isinstance(stem, str) or not stem for stem in data):
            return AdapterTargets(
                (),
                f"the list of adapters you have added ({_OPERATOR_ADAPTER_MANIFEST_REL}) "
                "does not contain a plain list of adapter names, so this upgrade "
                "cannot tell which of them still need updating")
        for stem in data:
            found.append(f"{lib_rel}/{stem}.py")

    for canonical_id in canonical_ids:
        # resolver-monopoly-exempt: the filename-convention half of the UNION
        # above, deliberately kept for installs that predate the adapter list.
        # It is unioned WITH the declared list, never used instead of it, so a
        # name this convention cannot find is still found by the list -- which
        # is the whole point of taking both sources.
        found.append(f"{lib_rel}/adapters_{canonical_id}.py")

    keep: List[str] = []
    for relpath in found:
        if Path(relpath).name in _SHIPPED_ADAPTER_MODULE_NAMES:
            continue
        if not (root / relpath).is_file():
            continue
        if relpath not in keep:
            keep.append(relpath)
    return AdapterTargets(tuple(sorted(keep)), None)


class AdapterAttributionUnresolvedError(Exception):
    """Raised by ``attribute_adapter_to_capability`` when this adapter's
    capability cannot be safely determined -- NOT the same thing as "no
    capability serves it" (that is a clean, legitimate ``None`` return).
    Raised when:

      * the adapter module has at least one ``register_adapter(...)`` call
        whose op_kind ``topology.discover_declarations`` could not read
        (reported with ``op_kind=None`` and a named reason -- never
        dropped); or
      * the capabilities directory exists but could not be scanned (a
        permission problem, say) -- an ABSENT directory is a different,
        trustworthy case (most projects have no capabilities yet) and never
        raises this; or
      * a capability module under it exists but could not be read.

    In every one of these cases, treating the result as ``None`` would be
    indistinguishable from "genuinely serves no capability" -- exactly the
    silent-miss failure mode this whole mechanism exists to close.

    Carries TWO pieces of operator-facing text, built TOGETHER at the exact
    raise site that knows which of the three causes this is and which file
    is responsible, so the two can never disagree about what needs fixing:

      * ``reasons`` -- one or more plain-language strings, each already
        naming the responsible file (and line, where topology supplies
        one). Never an exception class name -- plain words only.
      * ``suggested_next_step`` -- a single plain-language instruction,
        naming the SAME file(s) ``reasons`` names, describing the repair
        that actually applies to THIS cause (never a repair for a
        different one of the three).

    A caller must use both exactly as given -- never re-deriving one from
    the other, never writing a fallback ``suggested_next_step`` of its own.
    Deciding both together, once, at the one place that knows the cause, is
    what makes it impossible for them to point at different files or
    different repairs (the failure this project keeps having to close).

    Callers must catch this and report it through a durable, operator-
    visible record, then move on to the next adapter -- never let it
    propagate uncaught, and never treat catching it as license to guess at
    a fallback id (the filename convention this whole mechanism replaces).
    """

    def __init__(self, reasons, suggested_next_step):
        self.reasons = tuple(reasons)
        self.suggested_next_step = suggested_next_step
        super().__init__(" / ".join(self.reasons))


def attribute_adapter_to_capability(
    operator_project_dir: Path, adapter_relpath: str,
) -> Optional[str]:
    """Which capability's declared op_kind does this adapter module serve?

    Joins on the op_kind BOTH sides DECLARE -- never the filename:

      * the adapter's own ``register_adapter(op_kind, ...)`` call site(s),
        read via ``topology.discover_declarations`` (AST-only; resolves the
        same shapes the emitted registry's own kernel resolves against, and
        REPORTS rather than silently drops a call site it cannot read);
      * each capability module's own ``OP_KIND`` literal, read via this
        file's existing ``_extract_op_kind_literal`` -- the same AST-only
        reader already used to classify a capability's evidence predicates.
        Reused rather than re-implemented so there is exactly one place that
        knows how to read a capability's ``OP_KIND``.

    Returns the capability's canonical id, or ``None`` if no capability
    declares an op_kind this adapter registers -- a legitimate outcome (an
    adapter can serve no capability), not an error. A ``None`` here can never
    surface as a WRONG capability id downstream: only RESOLVED op_kinds ever
    enter the join (an adapter declaration or a capability's OP_KIND that
    this checker could not read is EXCLUDED from the join, not treated as a
    wildcard).

    Raises ``AdapterAttributionUnresolvedError`` instead of returning
    ``None`` when this checker could not read something it needed to answer
    the question honestly (see that class's own docstring for the three
    causes) -- "we do not know" and "the answer is nothing" are different
    facts, and collapsing them into the same ``None`` is precisely the
    silent-miss regression this distinction exists to prevent. The caller
    must not treat catching this as a fallback license; see the exception's
    own docstring.

    Never imports the adapter or capability module -- AST source reads only,
    matching this file's and topology.py's existing discipline (this module
    runs under the toolkit interpreter, not the operator's virtual
    environment).
    """
    root = Path(operator_project_dir)
    adapter_path = root / adapter_relpath
    try:
        adapter_src = adapter_path.read_text(encoding="utf-8")
    except OSError:
        return None

    declarations = topology.discover_declarations(adapter_src, str(adapter_relpath))
    unresolved = tuple(
        d.unresolved_reason for d in declarations
        if d.role == "adapter" and d.unresolved_reason
    )
    if unresolved:
        raise AdapterAttributionUnresolvedError(
            unresolved,
            suggested_next_step=(
                f"Open {adapter_relpath} and make sure its operation name "
                "is written directly -- a plain quoted piece of text, or a "
                "single name defined at the top of the file -- not built "
                "by a function call, text formatting, or a loop this check "
                "cannot follow line by line. Then re-run the upgrade."
            ),
        )

    adapter_ops = {d.op_kind for d in declarations if d.role == "adapter" and d.op_kind}
    if not adapter_ops:
        return None

    caps_dir = root / DEFAULT_CAPABILITIES_REL
    caps_dir_display = DEFAULT_CAPABILITIES_REL.as_posix()
    try:
        # iterdir (not glob): glob silently swallows a PermissionError while
        # scanning, which would make an INACCESSIBLE capabilities directory
        # indistinguishable from an ABSENT one -- exactly the standing
        # fail-closed rule this must not violate. Sorted for the same
        # deterministic tie-break glob gave.
        cap_paths = sorted(caps_dir.iterdir())
    except FileNotFoundError:
        return None  # no capabilities directory at all -- a clean, trustworthy empty scan
    except OSError:
        # Plain words only -- no exception class name in operator-facing
        # text. "Could not be opened" covers a permission problem or any
        # other reason this folder could not be looked into.
        raise AdapterAttributionUnresolvedError(
            (
                f"the capabilities folder ({caps_dir_display}) could not be "
                "opened, so this check cannot tell what capabilities this "
                "project has",
            ),
            suggested_next_step=(
                f"Check that the folder {caps_dir_display} can be opened "
                "normally (a permissions problem is the usual cause), then "
                "re-run the upgrade."
            ),
        )

    unreadable_capability_reasons: List[str] = []
    unreadable_capability_relpaths: List[str] = []
    for cap_path in cap_paths:
        if not cap_path.name.endswith(f"{CAPABILITY_MODULE_SUFFIX}.py"):
            continue
        try:
            cap_src = cap_path.read_text(encoding="utf-8")
        except OSError:
            cap_relpath_display = f"{caps_dir_display}/{cap_path.name}"
            unreadable_capability_reasons.append(
                f"{cap_relpath_display} could not be opened, so this check "
                "cannot tell what it declares")
            unreadable_capability_relpaths.append(cap_relpath_display)
            continue
        for declared_op_kind in _extract_op_kind_literal(cap_src):
            if declared_op_kind in adapter_ops:
                return canonical_id_from_module_stem(cap_path.stem)

    if unreadable_capability_reasons:
        raise AdapterAttributionUnresolvedError(
            tuple(unreadable_capability_reasons),
            suggested_next_step=(
                "Check that the following file(s) can be opened normally "
                "(a permissions problem is the usual cause), then re-run "
                "the upgrade: " + ", ".join(unreadable_capability_relpaths)
            ),
        )
    return None


@dataclass(frozen=True)
class AdapterMigrationOutcome:
    """What ONE declared migration did to ONE adapter module.

    Recorded for changed AND unchanged outcomes alike: a refusal that goes
    nowhere is how a remediation the operator needed to know about gets lost.
    """

    relpath: str
    migration_name: str
    changed: bool
    reason: str
    detail: Tuple[str, ...] = ()
    benign: bool = False


def reconcile_adapter_migrations(
    operator_project_dir: Path,
    build_repo_root: Path,
    *,
    from_version: str,
    to_version: str,
) -> Tuple[List[PredicateStubRemediation], List["AdapterMigrationOutcome"], Optional[str]]:
    """Apply every DECLARED adapter migration to every resolved adapter module.

    One read, all migrations, one atomic write per module. Composition rather
    than sequencing is the shipped form deliberately: two passes that each read
    and write the same module make the second write clobber the first from stale
    text, and no test of either pass alone would notice.

    Returns ``(predicate_remediations, outcomes, blocking_reason)``.
    ``blocking_reason`` is non-None when the adapter-enrolment manifest is
    present but unusable -- the caller turns it into a durable blocking entry
    rather than proceeding against a partial target set.

    Best-effort per module, exactly as the pass it replaces: an unparseable or
    unwritable adapter skips that module and never half-corrupts a project.

    Also reconciles every resolved target's ADAPTER_PROFILE zone-registry
    entry (``adapter_profile_registry.json``), regardless of whether that
    target's source needed a migration -- see the inline comment at the call
    site for why. Idempotent and additive only; never touches a shipped
    baseline (those are excluded from ``targets`` before this function ever
    sees them).
    """
    operator_project_dir = Path(operator_project_dir)
    remediated: List[PredicateStubRemediation] = []
    outcomes: List[AdapterMigrationOutcome] = []
    refusals: List[Tuple[str, AdapterMigrationOutcome]] = []

    try:
        capability_identity = _external_write_module(build_repo_root, "capability_identity")
        evidence = _external_write_module(build_repo_root, "evidence")
    except Exception:
        return remediated, outcomes, None
    required = tuple(getattr(evidence, "REQUIRED_EVIDENCE_PREDICATES", ()) or ())
    try:
        index = capability_identity.build_capability_index(str(operator_project_dir))
        canonical_ids = sorted(index.canonical_ids)
    except Exception:
        return remediated, outcomes, None

    targets = resolve_adapter_migration_targets(operator_project_dir, canonical_ids)
    if targets.manifest_blocking_reason:
        return remediated, outcomes, targets.manifest_blocking_reason

    external_write_dir = operator_project_dir / DEFAULT_EXTERNAL_WRITE_REL
    context = MigrationContext(required_predicates=required)

    for relpath in targets.relpaths:
        adapter_path = operator_project_dir / relpath
        try:
            source = adapter_path.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue  # never guess at an unparseable adapter module

        # Id-space convention (deliberate, not incidental): this pass
        # writes queue entries of two different SCOPES, and each keys its
        # `mechanism_id` on the id that scope actually names:
        #   * CAPABILITY-scoped kinds (missing_evidence_predicates,
        #     ambiguous_adapter_registration -- and, elsewhere in this module,
        #     read_provisioner_missing/no_registered_adapter) key on
        #     `canonical_id`, the capability's own id (e.g. "inbox_management").
        #     These entries drive the rebuild-paused-capability flow and the
        #     acceptance ceremony, both of which operate per-CAPABILITY, so the
        #     id must be the capability's -- falling back to the adapter's own
        #     stem only when no capability declares an op_kind this adapter
        #     registers (see `attribute_adapter_to_capability` above), which
        #     is still the best available identity for a human reading the
        #     queue.
        #   * ADAPTER-scoped kinds (adapter_migration_refused,
        #     adapter_enrolment_unreadable) key on the ADAPTER MODULE's own
        #     stem, never a capability id -- a migration refusal or an
        #     unreadable enrolment manifest is a property of the adapter FILE,
        #     which may serve more than one capability (or none a filename
        #     convention can resolve), so forcing it onto one capability's id
        #     would be arbitrary at best and wrong at worst.
        # The two are NOT unified: an adapter-scoped entry legitimately names
        # an adapter, not a capability.
        # Attribution now joins on the declared op_kind (see
        # attribute_adapter_to_capability); the filename is never an input.
        # A third case belongs to neither bucket above: this checker could
        # not tell WHAT the adapter declares at all (an unresolvable
        # registration, or a capabilities scan it could not trust -- see
        # AdapterAttributionUnresolvedError). That is ADAPTER-scoped (kind
        # "adapter_registration_unresolved", keyed on the adapter's own
        # stem, handled below) -- never guessed into a capability id, and
        # never allowed to reach the capability-scoped writes past this point.
        adapter_stem = Path(relpath).stem
        try:
            canonical_id = attribute_adapter_to_capability(
                operator_project_dir, relpath) or adapter_stem
        except AdapterAttributionUnresolvedError as exc:
            # "we do not know what this adapter provides" is a DIFFERENT
            # fact from "it provides nothing a capability needs" -- silently
            # keying a capability-scoped entry on the adapter's own stem here
            # would be a WRONG capability id wearing a plausible-looking
            # disguise. Report it, ADAPTER-scoped (a property of this file,
            # same identity space as adapter_migration_refused below), and
            # move on -- one unreadable operator adapter must never stop the
            # rest of this reconcile.
            # `reason`'s wrapping sentence is deliberately cause-AGNOSTIC
            # (true for all three causes AdapterAttributionUnresolvedError
            # can carry, not just "the adapter's own declaration is
            # unreadable") -- the cause-SPECIFIC detail (which file, why)
            # comes entirely from `exc.reasons`/`exc.suggested_next_step`,
            # decided together at the one raise site that knows which cause
            # this is, so the two strings can never point at different
            # files or different repairs.
            _append_ambiguous_adapter_registration_manual_repair_request(
                operator_project_dir, adapter_stem, relpath,
                from_version, to_version,
                kind="adapter_registration_unresolved",
                reason=(
                    "this upgrade cannot safely tell which capability (if "
                    "any) this adapter belongs to: " + " / ".join(exc.reasons)
                ),
                suggested_next_step=exc.suggested_next_step,
            )
            continue  # report and contain -- never guess an id when we do not know

        _resolved, ambiguous_count = resolve_registered_adapter_classes(tree)
        if ambiguous_count:
            _append_ambiguous_adapter_registration_manual_repair_request(
                operator_project_dir, canonical_id, relpath,
                from_version, to_version,
            )

        current = source
        for migration in ADAPTER_MIGRATIONS:
            result = migration.plan(current, context)
            outcomes.append(AdapterMigrationOutcome(
                relpath=relpath, migration_name=migration.name,
                changed=result.changed, reason=result.reason,
                detail=tuple(result.detail), benign=result.benign,
            ))
            if result.changed:
                current = result.source
                if migration.name == "missing_evidence_predicates":
                    remediated.append(PredicateStubRemediation(
                        canonical_id=canonical_id, adapter_relpath=relpath,
                        missing_predicates=list(result.detail),
                    ))
                    _append_missing_predicate_migration_request(
                        operator_project_dir, canonical_id, relpath,
                        list(result.detail), from_version, to_version,
                    )
            else:
                # ADAPTER-scoped (see the id-space comment above): keyed on
                # the module's own stem, never `canonical_id` -- a refusal
                # kind names the adapter, not a capability.
                refusals.append((adapter_stem, outcomes[-1]))

        if current != source:
            _atomic_write(adapter_path, current)

        # `relpath` reached this point because resolve_adapter_migration_targets
        # already declared it an operator adapter (enrolment manifest UNION
        # canonical-id convention, shipped baselines excluded) -- not because
        # its source needed a migration. The ADAPTER_PROFILE zone allowlist is
        # a materialized view of that SAME declaration, so it is reconciled
        # here for every resolved target, changed or not: an enrolled adapter
        # missing its zone-registry entry is scan-RED on a file this reconcile
        # may have just repaired, which would block the operator's own
        # ability to rebuild or accept the fix. Reuses the sanctioned writer
        # (idempotent, additive) rather than hand-rolling the JSON. Best-
        # effort, like every other per-module step above: a failure here
        # skips this module's registration and never aborts the rest of the
        # reconcile.
        try:
            _update_adapter_profile_registry(external_write_dir, Path(relpath).name)
        except OSError:
            pass

    record_adapter_migration_refusals(
        operator_project_dir, refusals,
        from_version=from_version, to_version=to_version)

    return remediated, outcomes, None


# ===== The conformance POST-CONDITION ==========================================
#
# Every item above this line improves the enumeration of which adapter modules an
# upgrade should migrate. This check makes an enumeration bug non-fatal.
#
# It asks one question of the END STATE, after the migrations have run: for every
# op_kind a capability in this project declares, does the adapter class actually
# registered for it carry a read-client builder? The kernel builds a read facade
# unconditionally before running any capability's proposal step, so for a
# capability-declared op_kind the answer must be yes -- it is not a judgement
# call. If a migration missed a module for ANY reason -- a filename that does not
# match, an unusable enrolment manifest, a naming shape nobody predicted -- this
# still catches it and blocks.
#
# Two deliberate scope decisions, both of which a wider check gets wrong:
#
#  1. CAPABILITY-DECLARED op_kinds, not every registered one. The wizard ships
#     baseline adapters that register op_kinds no capability declares and that
#     legitimately have no read-client builder. Quantifying over every
#     registration would flag them in every project, fresh builds included, and a
#     guard that always fires is a guard people learn to click past.
#
#  2. STATIC analysis, never an import. The operator's adapters import vendor
#     SDKs this process has no reason to have, so an import-based check would
#     fail -- and therefore block -- in any project whose interpreter is not the
#     operator's. A fail-closed check that cannot run is a check that blocks
#     everything. The runtime property is asserted where dependencies are
#     controlled: the fresh-emit gate runs the real emitted wiring and proves a
#     working facade.


@dataclass(frozen=True)
class ReadProvisionerViolation:
    """One capability whose read path cannot work.

    ``kind`` is recorded on the durable queue entry so a later reader can tell a
    missing builder from a missing registration without re-deriving it.
    """

    capability_id: str
    op_kind: str
    adapter_relpath: Optional[str]
    kind: str
    reason: str


def _module_level_string_constants(tree: ast.Module) -> Dict[str, str]:
    """Module-scope ``NAME = "literal"`` assignments.

    Needed because a registration names its op_kind through a constant
    (``register_adapter(OP_KIND, Adapter())``), so resolving the registered
    op_kind means resolving that constant."""
    found: Dict[str, str] = {}
    for node in getattr(tree, "body", []):
        if not isinstance(node, ast.Assign):
            continue
        if not (isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                found[target.id] = node.value.value
    return found


def _registered_op_kind_classes(tree: ast.Module) -> Dict[str, str]:
    """Map each op_kind this module registers to the class name it registers.

    Reads ``register_adapter(<op_kind>, <Class>())`` calls at module scope,
    resolving an op_kind given as a module-level string constant. A
    registration contributes only when its second argument is a call of a
    bare name -- that name is recorded as-is, so a factory call such as
    ``make_adapter()`` has the same shape and still contributes, under the
    function's own name, which then fails the class lookup downstream and
    surfaces as a violation rather than a silent pass. A bare variable
    reference or a call through an attribute contributes nothing."""
    constants = _module_level_string_constants(tree)
    mapping: Dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if fname != "register_adapter" or len(node.args) < 2:
            continue
        op_arg, adapter_arg = node.args[0], node.args[1]
        if isinstance(op_arg, ast.Constant) and isinstance(op_arg.value, str):
            op_kind = op_arg.value
        elif isinstance(op_arg, ast.Name):
            op_kind = constants.get(op_arg.id, "")
        else:
            continue
        if not op_kind:
            continue
        if isinstance(adapter_arg, ast.Call) and isinstance(adapter_arg.func, ast.Name):
            mapping[op_kind] = adapter_arg.func.id
    return mapping


def _class_body_binds(node: ast.stmt, method_name: str) -> bool:
    """True when one class-body statement BINDS ``method_name`` in a shape the
    kernel's own lookup would find.

    The kernel resolves the provisioner with ``getattr(cls, name, None)`` on the
    CLASS, so what counts is what that lookup returns -- not whether the binding
    happens to be spelled as a ``def``.

    MATCHED: a plain ``def``, and an ASSIGNMENT with a real value
    (``name = builder`` / ``name: Callable = builder``). The assignment shape was
    previously invisible, so a healthy adapter that composes its builder rather
    than spelling a method got a blocking entry saying its read path was missing.
    A false red on a legitimate shape.

    DELIBERATELY NOT MATCHED, and each for a measured reason:

    * ``async def`` -- ``getattr`` finds it and the kernel calls it
      synchronously, so it yields a coroutine rather than a client. It does not
      satisfy the contract, so the refusal is CORRECT and widening to it would
      convert a real defect into a pass.
    * a BARE annotation (``name: Callable`` with no value) -- an annotation is a
      promise, not a binding, and ``getattr`` finds nothing. Silence must not
      certify.

    DISCLOSED, not fixed here: a ``@staticmethod`` IS matched (a decorated
    ``def`` is still a ``FunctionDef``) and yet FAILS at runtime, because
    ``getattr`` on the class returns the plain function and the kernel then
    passes the instance as its first argument. That is a false GREEN and the
    opposite direction from this repair; it needs its own decision -- refuse the
    decorator explicitly, or leave it to the runnable gate -- and is recorded
    rather than folded in silently.
    """
    if isinstance(node, ast.FunctionDef) and node.name == method_name:
        return True
    if isinstance(node, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == method_name
                   for t in node.targets)
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return isinstance(node.target, ast.Name) and node.target.id == method_name
    return False


def _class_or_in_module_base_defines(tree: ast.Module, class_name: str,
                                     method_name: str) -> bool:
    """True when ``class_name`` -- or any base class defined in this same module,
    transitively -- declares ``method_name``.

    Inheritance within the module is a legitimate shape; flagging it would be a
    false red. Bases from other modules are not followed: this check never
    imports, so an out-of-module base is simply unprovable here, which the
    fresh-emit runnable gate covers instead."""
    by_name = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    seen = set()
    queue = [class_name]
    while queue:
        name = queue.pop()
        if name in seen or name not in by_name:
            continue
        seen.add(name)
        node = by_name[name]
        if any(_class_body_binds(b, method_name) for b in node.body):
            return True
        for base in node.bases:
            if isinstance(base, ast.Name):
                queue.append(base.id)
    return False


def _adapter_registration_candidates(
    root: Path,
) -> Dict[str, List[Tuple[str, str, ast.Module]]]:
    """op_kind -> every ``(adapter_relpath, class_name, parsed module)`` in this
    project that registers it -- ALL candidates, never just the first one found.

    Reads the adapter directory rather than resolving by filename or manifest,
    which is what makes every post-condition built on it immune to a resolution
    bug in the migration's own target enumeration.

    THE FILENAME IS NOT AN INPUT, and that is a correction rather than a
    restatement. This enumeration globbed ``adapters*.py``, so a compliant
    adapter a human happened to name anything else was invisible -- and the
    caller then reported ``no_registered_adapter``, telling the operator nothing
    in the project can talk to the outside system for that capability. False, and
    blocking, on exactly the hand-named-file profile real operator projects have.
    A module now qualifies because it CARRIES A MODULE-SCOPE REGISTRATION, which
    is the same declaration join the runtime resolver uses.

    Widening this can only ADD candidates, and a caller reports a violation only
    when NONE of them is compliant, so the change cannot newly manufacture a
    violation -- it removes false ones and lets a real one be named for what it
    actually is.

    ``test_*.py`` is excluded, and the exclusion is a RULE rather than an
    incidental filename guess: a test module is categorically never emitted into
    an operator project, so one appearing in this directory is the operator's own
    and must not be able to satisfy a post-condition on their behalf. A compliant
    test double would otherwise mask a non-compliant production module, which is
    the fail-open direction.

    More than one adapter MODULE can register the SAME op_kind -- the runtime
    registry resolves that as LAST-registered-wins, an ordering this static pass
    has no reliable way to reproduce (it depends on the operator project's own
    import order, not on this glob's alphabetical sort). So every candidate is
    returned and a caller reports a violation only when NONE of them is
    compliant; binding to any ONE candidate can go wrong in BOTH directions (a
    shipped module that sorts early shadowing a compliant operator module, or a
    compliant module that sorts first shadowing a non-compliant one).

    ONE enumeration shared by every conformance post-condition below, rather than
    a copy per check -- two checks each re-deriving "which adapter serves this
    op_kind" is how they end up disagreeing.
    """
    registry: Dict[str, List[Tuple[str, str, ast.Module]]] = {}
    lib_dir = root / DEFAULT_EXTERNAL_WRITE_REL
    if not lib_dir.is_dir():
        return registry
    for adapter_path in sorted(lib_dir.glob("*.py")):
        if adapter_path.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        relpath = adapter_path.relative_to(root).as_posix()
        # A module with no module-scope registration contributes nothing, so the
        # declaration is what selects -- there is no name test to pass.
        for op_kind, class_name in _registered_op_kind_classes(tree).items():
            registry.setdefault(op_kind, []).append((relpath, class_name, tree))
    return registry


def _capability_declared_op_kinds(root: Path) -> List[Tuple[str, str]]:
    """Every ``(capability_id, op_kind)`` this project's capabilities DECLARE.

    The quantifier every conformance post-condition below is scoped to. NOT every
    REGISTERED op_kind: the wizard ships baseline adapters that register op_kinds
    no capability declares and that legitimately do not satisfy these checks, so
    the wider quantifier would fire in every project -- fresh builds and this
    suite's own fixtures included -- and a guard that always fires is a guard
    people learn to click past (the capability-declared scope-correction, and the
    many-to-one lesson that followed it).

    Skips, never guesses: a capability module that will not parse, or that
    declares no ``OP_KIND``, is refused elsewhere and contributes nothing here.

    ONE reader shared by every check, so the exempt identity surface below stays
    a single site rather than one per post-condition.
    """
    caps_dir = root / DEFAULT_CAPABILITIES_REL
    declared: List[Tuple[str, str]] = []
    if not caps_dir.is_dir():
        return declared
    for cap_path in sorted(caps_dir.glob(f"*{CAPABILITY_MODULE_SUFFIX}.py")):
        # resolver-monopoly-exempt: a CAPABILITY module's stem is not a guess at
        # its identity -- it IS the canonical identity, by definition (see
        # capability_identity.py, "Canonical id"), because the emitter owns that
        # filename and a build-time check refuses any capability whose four
        # identity fields disagree. This is the one stem that is authoritative;
        # an adapter's or a reader's stem is not, and must not be read this way.
        capability_id = cap_path.stem[: -len(CAPABILITY_MODULE_SUFFIX)]
        try:
            cap_tree = ast.parse(cap_path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        op_kind = _module_level_string_constants(cap_tree).get("OP_KIND", "")
        if not op_kind:
            continue  # a capability declaring no op_kind is refused elsewhere
        declared.append((capability_id, op_kind))
    return declared


def check_read_provisioner_conformance(
    operator_project_dir: Path,
) -> List[ReadProvisionerViolation]:
    """Assert every capability-declared op_kind has a usable read-client builder.

    Static, never an import. See ``_adapter_registration_candidates`` for how
    candidates are enumerated (and why every candidate is considered rather than
    one) and ``_capability_declared_op_kinds`` for why the quantifier is
    capability-declared op_kinds rather than every registration.

    Returns one violation per capability whose read path cannot work. An empty
    list means the property holds.
    """
    root = Path(operator_project_dir)
    registry = _adapter_registration_candidates(root)

    violations: List[ReadProvisionerViolation] = []
    for capability_id, op_kind in _capability_declared_op_kinds(root):
        candidates = registry.get(op_kind)
        if not candidates:
            violations.append(ReadProvisionerViolation(
                capability_id=capability_id, op_kind=op_kind,
                adapter_relpath=None, kind="no_registered_adapter",
                reason=(
                    f"`{capability_id}` says it performs `{op_kind}`, but no "
                    "adapter in this project is registered to handle it, so it "
                    "cannot talk to the outside system at all"),
            ))
            continue

        # A violation is reported only when NONE of the candidates that
        # register this op_kind defines the builder -- see this function's own
        # docstring for why picking just one candidate (in either direction)
        # is unsafe.
        if any(_class_or_in_module_base_defines(tree, class_name, PROVISIONER_NAME)
               for _relpath, class_name, tree in candidates):
            continue

        # None of them are compliant. Name one an operator can actually act
        # on: prefer a candidate that is NOT a wizard-shipped module (those
        # are excluded from migration and editing one would do nothing).
        reportable = [c for c in candidates
                      if Path(c[0]).name not in _SHIPPED_ADAPTER_MODULE_NAMES]
        relpath, class_name, _tree = (reportable or candidates)[0]
        violations.append(ReadProvisionerViolation(
            capability_id=capability_id, op_kind=op_kind,
            adapter_relpath=relpath, kind="read_provisioner_missing",
            reason=(
                f"`{capability_id}` needs to look at the outside system in "
                "read-only mode before it can work out what to change, but "
                f"`{class_name}` in {relpath} has no read-only reader on it, "
                "so that is not possible yet"),
        ))
    return violations


def record_read_provisioner_conformance(
    operator_project_dir: Path,
    violations: Sequence[ReadProvisionerViolation],
    *,
    from_version: str,
    to_version: str,
) -> None:
    """Persist the post-condition's verdict as durable, blocking, visible state.

    Reuses the pending-migrations queue rather than inventing a state file. The
    project-wide safety predicate selects every queue entry with a non-empty
    ``writer_relpath`` and ``pending`` status, regardless of kind or attribution,
    and an entry recording no violation kinds classifies as blocking because
    nothing recorded means nothing proven. So an entry written here is already
    open, already blocking live-enable, already named in the operator-facing
    state report, and already withholds the all-clear -- with no new blocking
    channel and no new persisted source of truth.

    Deliberately records NO content hash. The auto-reaper clears an entry whose
    file changed and which now scans clean; with a hash recorded, editing an
    unrelated line in the adapter would satisfy that and un-block a project whose
    read path was still broken. This kind is cleared by re-running the check --
    which happens on every upgrade and on every ``reconcile`` -- and by nothing
    else.

    Single authority: only entries of the kinds this check owns are added or
    removed. Every other entry is left exactly as found.
    """
    owned_kinds = {"read_provisioner_missing", "no_registered_adapter"}
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []

    kept = [e for e in existing
            if not (isinstance(e, dict) and e.get("kind") in owned_kinds)]

    for v in violations:
        if v.kind == "no_registered_adapter":
            next_step = (
                f"`{v.capability_id}` has nothing wired up to talk to the outside "
                "system. Ask your assistant to rebuild this capability, which "
                "will create and register the adapter it needs.")
        else:
            next_step = (
                f"Ask your assistant to add the read-only reader to the adapter "
                f"in {v.adapter_relpath}. This is a change to the adapter, not to "
                f"`{v.capability_id}` itself -- rebuilding the capability will "
                "not fix it.")
        kept.append({
            "mechanism_id": v.capability_id,
            "writer_relpath": v.adapter_relpath or (
                f"{DEFAULT_CAPABILITIES_REL.as_posix()}/"
                f"{v.capability_id}{CAPABILITY_MODULE_SUFFIX}.py"),
            "entrypoint_relpath": None,
            "requested_at": _utcnow_iso(),
            "from_version": from_version,
            "to_version": to_version,
            "kind": v.kind,
            "op_kind": v.op_kind,
            "reason": v.reason,
            "suggested_next_step": next_step,
            "status": "pending",
        })

    if kept == existing:
        return
    _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


# ===== The UNDO-DECLARATION conformance POST-CONDITION =========================
#
# Cut 1.9 clause (c). Same shape, same reasoning, and the same two scope decisions
# as the read-provisioner post-condition above -- see that section's header
# comment; everything it says about capability-declared quantification and about
# being static rather than importing operator code applies here unchanged.
#
# The question it asks of the END STATE, after the migrations have run: for every
# op_kind a capability in this project declares, does the adapter class that
# actually defines `undo_one` carry the trial-eligibility declaration where
# `adapter_registry._resolve_undo_declaration` will find it?
#
# What it deliberately does NOT check: the declaration's VALUE. `True` is a
# semantic claim about what a vendor call does, and only a human reading
# `undo_one` can make it -- an upgrade that set it True on the operator's behalf
# would be forging consent at a gate that authorizes an external write. So the
# division is: this post-condition guards DELIVERY of the contract clause (the
# declaration site exists, in the class the runtime reads), and
# `trial_eligibility.check_trial_eligibility` guards CONSENT (the value is
# actually True). A freshly emitted adapter is conformant here and still refused
# a trial there, which is correct on both counts.


@dataclass(frozen=True)
class UndoDeclarationViolation:
    """One capability-declared op_kind whose clause-(c) declaration is not where
    the runtime resolver reads it.

    ``kind`` distinguishes the two causes because the REPAIR differs: a missing
    declaration is added, whereas a SUPERSEDED one already exists in the file and
    must be re-declared on the overriding class. Telling an operator to "add the
    declaration" to a file that already has one sends them looking in the wrong
    class -- which is exactly why the kernel has a distinct
    ``UNDO_DECLARATION_SUPERSEDED`` sentinel rather than reporting both as
    "nothing declared it".
    """

    capability_id: str
    op_kind: str
    adapter_relpath: Optional[str]
    adapter_class: str
    kind: str
    reason: str


_UNDO_DECLARATION_MISSING_KIND = "undo_declaration_missing"
_UNDO_DECLARATION_SUPERSEDED_KIND = "undo_declaration_superseded"


def check_undo_declaration_conformance(
    operator_project_dir: Path,
) -> List[UndoDeclarationViolation]:
    """Assert every capability-declared op_kind carries the clause-(c)
    declaration where the runtime will read it.

    Resolution is delegated ENTIRELY to
    ``undo_declaration_migration.resolve_undo_declaration_site`` -- the SAME
    resolver the migration uses to decide where to write. A detector and an
    inserter that each decide for themselves which class they mean is the exact
    F-1 shared-resolver defect; there is one algorithm, so they cannot drift.

    A capability whose op_kind has NO registered adapter is deliberately NOT
    reported here: ``check_read_provisioner_conformance`` already reports that
    same fact as ``no_registered_adapter``, and two blocking entries for one cause
    is noise an operator has to disentangle.

    Returns one violation per non-conformant capability-declared op_kind. An empty
    list means the property holds.
    """
    root = Path(operator_project_dir)
    registry = _adapter_registration_candidates(root)

    violations: List[UndoDeclarationViolation] = []
    for capability_id, op_kind in _capability_declared_op_kinds(root):
        candidates = registry.get(op_kind)
        if not candidates:
            continue  # already reported by the read-provisioner post-condition

        sites = [(relpath, class_name,
                  resolve_undo_declaration_site(tree, class_name))
                 for relpath, class_name, tree in candidates]

        # Compliant when ANY candidate is compliant -- the runtime resolves
        # last-registered-wins and this static pass cannot reproduce that
        # ordering, so it never guesses which module would have won.
        if any(site.status == UNDO_DECLARATION_DECLARED
               for _relpath, _class_name, site in sites):
            continue

        # None are compliant. Name one an operator can actually act on: prefer a
        # candidate that is NOT a wizard-shipped module (those are excluded from
        # migration and editing one would do nothing), and prefer a SUPERSEDED
        # candidate over a missing one, because that is the more specific repair.
        reportable = [s for s in sites
                      if Path(s[0]).name not in _SHIPPED_ADAPTER_MODULE_NAMES]
        pool = reportable or sites
        superseded = [s for s in pool
                      if s[2].status == UNDO_DECLARATION_SUPERSEDED_STATUS]
        relpath, class_name, site = (superseded or pool)[0]

        if site.status == UNDO_DECLARATION_SUPERSEDED_STATUS:
            violations.append(UndoDeclarationViolation(
                capability_id=capability_id, op_kind=op_kind,
                adapter_relpath=relpath, adapter_class=class_name,
                kind=_UNDO_DECLARATION_SUPERSEDED_KIND,
                reason=(
                    f"`{capability_id}` can only be proved safe by a supervised "
                    "trial run that makes the change and then puts everything "
                    f"back. `{class_name}` in {relpath} writes its own version of "
                    "the undo step, but the note saying the undo puts things back "
                    "exactly as they were is attached further up, to code this "
                    "class replaced -- so it does not count for the version that "
                    "actually runs, and the trial cannot go ahead"),
            ))
            continue

        # Both remaining statuses mean the SAME operator-facing fact -- nothing
        # records whether the undo puts things back -- and the SAME repair:
        # record the answer on this class. They differ only in whether the undo
        # step itself is written in this file, and the wording must not assert
        # more than that. Claiming "there is no undo step" about a file whose undo
        # is simply inherited from elsewhere would be a false statement on a
        # durable blocking record.
        detail = ("has no note saying whether its undo step puts things back "
                  "exactly as they were"
                  if site.status == UNDO_DECLARATION_MISSING else
                  "has no note saying whether undoing a change puts things back "
                  "exactly as they were (its undo step is not written in that "
                  "file, so this cannot be worked out automatically)")
        violations.append(UndoDeclarationViolation(
            capability_id=capability_id, op_kind=op_kind,
            adapter_relpath=relpath, adapter_class=class_name,
            kind=_UNDO_DECLARATION_MISSING_KIND,
            reason=(
                f"`{capability_id}` can only be proved safe by a supervised trial "
                "run that makes the change and then puts everything back, and "
                f"`{class_name}` in {relpath} {detail} -- so that trial cannot go "
                "ahead and this capability cannot be approved for live use"),
        ))
    return violations


def record_undo_declaration_conformance(
    operator_project_dir: Path,
    violations: Sequence[UndoDeclarationViolation],
    *,
    from_version: str,
    to_version: str,
) -> None:
    """Persist the clause-(c) post-condition's verdict as durable, blocking,
    visible state.

    Mirrors ``record_read_provisioner_conformance`` exactly, for the same reasons
    -- read that function's docstring for the full account. In particular:

      * the EXISTING pending-migrations queue, no new blocking channel and no new
        persisted source of truth. The project-wide safety predicate selects every
        entry with a non-empty ``writer_relpath`` and ``pending`` status
        regardless of kind or attribution, so an entry written here is already
        blocking, already named in the operator-facing state report, and already
        withholds the all-clear;
      * NO content hash (``paused_content_sha256`` deliberately omitted): with one
        recorded, editing an unrelated line in the adapter would satisfy the
        stateless auto-reaper and un-block a project whose op_kind is still
        trial-ineligible. This kind is cleared by re-running the check -- which
        happens on every upgrade and every ``reconcile`` -- and by nothing else;
      * SET-RECONCILED, not append-only. Call this UNCONDITIONALLY: passing an
        empty ``violations`` is what clears entries once the adapters are fixed.
        An append-only recorder here would be a permanent block.

    Single authority: only the two kinds this check owns are added or removed.
    Every other entry is left exactly as found.
    """
    owned_kinds = {_UNDO_DECLARATION_MISSING_KIND,
                   _UNDO_DECLARATION_SUPERSEDED_KIND}
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []

    kept = [e for e in existing
            if not (isinstance(e, dict) and e.get("kind") in owned_kinds)]

    for v in violations:
        if v.kind == _UNDO_DECLARATION_SUPERSEDED_KIND:
            next_step = (
                f"Ask your assistant to move the note about undoing onto "
                f"`{v.adapter_class}` in {v.adapter_relpath} -- the class that "
                "writes its own undo step -- rather than leaving it on the code "
                "that class replaced. This is a change to the adapter, not to "
                f"`{v.capability_id}` itself; rebuilding the capability will not "
                "fix it.")
        else:
            # This wording is the ONLY route out of a durable block, so the action
            # it names has to be one that actually clears it: recording the answer
            # ON THE NAMED CLASS is honoured by the kernel wherever that class's
            # undo step lives -- in the same file or inherited from another one --
            # and `check_undo_declaration_conformance` reports clean on the next
            # run. An entry whose own instruction cannot clear it is a state the
            # operator cannot leave, which is worse than the false green it guards.
            next_step = (
                f"Ask your assistant to check what the undo step for "
                f"`{v.adapter_class}` in {v.adapter_relpath} actually does, and to "
                f"record the answer on `{v.adapter_class}` itself. It must only "
                "record yes if the undo genuinely puts things back exactly as they "
                "were -- recording yes when the undo works by removing what was "
                "added is worse than leaving it as it is. This is a change to the "
                f"adapter, not to `{v.capability_id}` itself; rebuilding the "
                "capability will not fix it.")
        kept.append({
            "mechanism_id": v.capability_id,
            "writer_relpath": v.adapter_relpath or (
                f"{DEFAULT_CAPABILITIES_REL.as_posix()}/"
                f"{v.capability_id}{CAPABILITY_MODULE_SUFFIX}.py"),
            "entrypoint_relpath": None,
            "requested_at": _utcnow_iso(),
            "from_version": from_version,
            "to_version": to_version,
            "kind": v.kind,
            "op_kind": v.op_kind,
            "reason": v.reason,
            "suggested_next_step": next_step,
            "status": "pending",
        })

    if kept == existing:
        return
    _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


# ===== The KERNEL CALL-SHAPE conformance check =================================
#
# THE QUESTION THIS ASKS, and why it is not the one the reconcile already asked.
# Every other pass in this module asks a ZONE question of an operator file: does
# it reach past the sanctioned surface? A release can also change the SHAPE of
# that surface -- widen a sealed-kernel function's keyword-only parameter list --
# and an operator file that carries its own stand-in copy of the old shape is
# then wrong without having moved. It is in the scanned set, it is read, and
# nothing was asking the question its breakage answers.
#
# Measured on a real operator project: a release widened one kernel function's
# keyword-only parameters from five to eight, TWO of that project's own check
# files carried a stand-in spelled with the five, and only ONE was repaired --
# because nothing enumerated the population. The agent that repaired it found it
# by running a suite on its own initiative and fixed what it happened to see.
# Fixing an instance is not fixing the class, and a class nobody enumerates is a
# class somebody repairs one member of.
#
# WHERE THE CONTRACT COMES FROM. The delivered kernel's own `def`, read out of
# the operator project's copy with `ast`. That IS the declaration -- there is no
# second registry to keep in step with it, and adding one would be exactly the
# re-spelled parameter list this check exists to catch. Nothing here spells a
# kernel function's name, a parameter name, or a count; every one of those is
# read off the delivered source. Static, never an import: this runs under a
# different interpreter than the operator's virtualenv, and the point of a
# stand-in is that importing the file executes the substitution.
#
# WHAT IT JOINS ON. The symbol the kernel DECLARES, reached through the alias the
# operator's own file bound in its own import statement. Never a filename, a
# stem, a directory, or a naming convention: the two real files lived in
# different directories under names sharing no stem, and a check keyed on either
# would have found one of them.
#
# WHAT IT DELIBERATELY DOES NOT CHECK, with the reason, because both bounds were
# settled by measurement rather than taste:
#
#   * POSITIONAL arity. The two real stand-ins accepted three positional
#     parameters where the kernel declared four -- and did so BEFORE the release
#     that broke them, on a project that was working. Checking arity would have
#     reported drift on a project with none, which is the always-fires shape this
#     module refuses elsewhere. A keyword-only parameter is different in kind: the
#     kernel's own signature says it can be passed no other way.
#
#   * A BINDING WHOSE RIGHT-HAND SIDE IS NOT DEFINED IN THE SAME FILE. The
#     subject of this check is an operator-authored stand-in, and where there is
#     no local definition there is no shape to read -- the same bound
#     `_class_or_in_module_base_defines` states about an out-of-module base.
#     Measured, and this is why it matters: on the real project, two of the four
#     bindings were `<kernel>.<symbol> = self._orig`, the restore half of a
#     correct patch/teardown pair. Reporting those would fire on every project
#     that patches correctly.
#
# ★ WHERE IT SKIPS RATHER THAN DECIDES -- READ THIS BEFORE TREATING AN EMPTY
# RESULT AS AN ALL-CLEAR, because turning "not determined" into "nothing needed"
# is the exact defect this check exists to close, and a detector whose own
# docstring does it is the worst place for it. An empty list means NO DRIFT WAS
# DETECTED. It does not mean none exists. Eight paths return without deciding:
#
#   1. The kernel directory is absent -> nothing is declared, nothing is checked.
#   2. A kernel module does not parse or cannot be read -> its symbols are absent
#      from the declaration, so every stand-in for them goes unchecked. See
#      `_kernel_declared_symbols` for what does and does not report that.
#   3. An operator file does not parse or cannot be read -> not checked.
#   4. The file names the kernel but binds no module handle in a form
#      `_kernel_module_aliases` reads -- e.g. a handle obtained through
#      `importlib.import_module(...)` or `sys.modules[...]` rather than an
#      `import` statement.
#   5. THE BINDING IS NOT A PLAIN ATTRIBUTE ASSIGNMENT. `setattr(mod, "sym", fn)`
#      and `unittest.mock.patch.object(mod, "sym", fn)` are mainstream idioms for
#      exactly this kind of scaffolding and NEITHER IS SEEN -- this pass reads an
#      `ast.Assign` whose target is an `ast.Attribute`, and nothing else.
#      Measured over the discovery population of the one real operator project
#      available (9 files, live tree and the post-release snapshot both):
#      `setattr` calls 0, mock-patch-shaped calls 0, attribute assignments 22/16
#      -- so on that project the blind spot covers nothing. That is a measurement
#      of ONE project, not a statement about projects in general.
#   6. The right-hand side is not a callable defined in this file (bullet 2
#      above) -> no shape to read.
#   7. Two definitions in one file share a name and DISAGREE about their keyword
#      surface -> which one the binding takes is undetermined, and guessing
#      either way would answer a question this pass did not resolve.
#   8. The file never reaches the population at all, because
#      `discover_external_write_importers` looks for the literal token and a file
#      that assembles it from pieces carries no literal. That residual is
#      disclosed at that function; this check inherits it whole.
#
# Instrument for that list: reading the control flow of this section's two
# functions, statement by statement. It is the population this section checked,
# NOT a proof that there is no ninth.
#
# NOT WRITTEN TO THE PENDING-WORK QUEUE, deliberately -- and the reason is the
# finding itself, not a load-bearing claim about blocking. An entry there is
# CLASSIFIED, by `writer_state_core.structural_classification`, which never sees
# this check's question. Where its three signals grant `non_live` (see
# `structural_classification`), the declared disposition sentence is "...it is not
# holding anything back and no action is needed for it" -- so routing this finding
# through that channel would
# render it, on the operator's own status surface, as needing nothing: a fresh
# instance of the contradiction this task exists to close. And for a file that
# verdict does NOT cover (an unreadable writer, a non-test one) the same entry
# lands in `blocking_bespoke_writer_migrations`, which `operator_acceptance` and
# `lifecycle_state` consume to hold live-enable -- so one kind would be inert on
# one file and block a whole project on another, decided by a classifier that
# was never asked about call shapes.
#
# It is reported instead on the two surfaces this pass writes -- the impact
# notice and the terminal summary -- and RE-DERIVED FROM SOURCE on every pass.
# What that re-derivation guarantees, at the width it holds: the returned result
# and the terminal summary name exactly the files still drifted at the moment of
# the run, so repairing one removes that one and leaves the rest named. It does
# NOT extend to the notice ARTIFACT: on the standalone `reconcile` route the
# notice is one fixed path, and when a run finds nothing at all the write guard
# does not fire, so a notice written by an earlier run stays on disk still naming
# files that have since been repaired. That is a property of the notice channel
# rather than of this check -- it predates it and is not introduced here -- but
# it is why the sentence above is scoped to two surfaces and not to three.
#
# DISCLOSED, so nobody reads more into this than it does: the per-file status
# the emitted health surface renders for such a file is decided elsewhere, by the
# writer-state classifier, and this pass does not change it.


@dataclass(frozen=True)
class KernelCallShapeDrift:
    """One operator-authored stand-in for a sealed-kernel function whose shape no
    longer matches what the delivered kernel declares.

    relpath / lineno:  the operator file and the line binding the stand-in.
    kernel_module:     the delivered kernel module the symbol was read from.
    symbol:            the kernel-declared name the stand-in was bound to -- the
                       value this detection joins on.
    stand_in_name:     the operator's own name for the callable it substituted
                       (``<lambda>`` when it is one). REPORTING only; nothing is
                       ever selected by it.
    missing_keyword_parameters: the kernel-declared keyword-only parameter names
                       the stand-in cannot accept, sorted. Never empty on a
                       recorded drift.
    """

    relpath: str
    lineno: int
    kernel_module: str
    symbol: str
    stand_in_name: str
    missing_keyword_parameters: Tuple[str, ...]


#: The import package the delivered kernel is reached through, DERIVED from the
#: one constant that already owns that layout rather than spelled again here.
_KERNEL_PACKAGE_NAME = DEFAULT_EXTERNAL_WRITE_REL.name


def _kernel_declared_symbols(
    operator_project_dir: Path,
) -> Dict[str, Dict[str, Tuple[str, ...]]]:
    """``module stem -> {function name -> its declared keyword-only parameter
    names}`` for every module-level function the DELIVERED kernel declares.

    The declaration itself, parsed out of the operator project's own copy of the
    kernel -- the code their files will really be substituted into. Read with
    ``ast``; nothing is imported and nothing is executed.

    A module that cannot be read or parsed contributes nothing, and this is a
    SILENT skip -- every symbol it declares then goes unchecked in every operator
    file, with nothing said about it here.

    WHAT ACTUALLY REPORTS AN UNPARSEABLE KERNEL MODULE, named rather than implied,
    and at the width it really holds: exactly ONE module,
    ``capability_structural_compatibility.KERNEL_RUNNER_BASENAME`` (the file that
    runs capabilities), whose unparseability raises ``CapabilityCompatibilityError``
    and surfaces through ``record_capability_compatibility`` as this pass's
    ``capability_compatibility_not_recorded``. **NOTHING reports it for any other
    kernel module** -- measured over this module's own handlers and the emitted
    package's: the two nearest analogues (``_adapter_registration_candidates`` and
    ``reconcile_adapter_migrations``, the latter commented "never guess at an
    unparseable adapter module") both ``continue`` in silence, and
    ``scan_operator_mechanisms`` deliberately never scans the kernel directory at
    all.

    THE STEM HERE IS NOT AN INFERRED IDENTITY, which is worth saying because
    inferring one from a filename is a defect this tree has shipped repeatedly.
    A module's stem is what ``import <package>.<stem>`` binds -- that is Python's
    own resolution rule, not a naming convention this code is trusting -- and it
    is used for exactly one thing: matching the import statement an operator file
    wrote against the file that statement really reaches. Nothing about a
    symbol's meaning, ownership or identity is read off a filename; that comes
    from the ``def`` inside."""
    lib_dir = Path(operator_project_dir) / DEFAULT_EXTERNAL_WRITE_REL
    declared: Dict[str, Dict[str, Tuple[str, ...]]] = {}
    if not lib_dir.is_dir():
        return declared
    for path in sorted(lib_dir.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        functions: Dict[str, Tuple[str, ...]] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions[node.name] = tuple(a.arg for a in node.args.kwonlyargs)
        declared[path.stem] = functions
    return declared


def _dotted_name(node: ast.AST) -> str:
    """``a.b.c`` for a Name/Attribute chain, ``""`` for anything else (a call, a
    subscript, ...). Used only to recognise which module an attribute assignment
    is being made ON."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else ""
    return ""


def _kernel_module_aliases(tree: ast.Module,
                           kernel_modules: "frozenset[str]") -> Dict[str, str]:
    """``local name -> kernel module stem``, from THIS file's own import
    statements.

    THE ADMISSION RULE, stated rather than enumerated as a list of forms, because a
    list drifts from the code beneath it and an earlier one already had: an
    ``import`` binds an alias when its dotted name is ``<pkg>.<mod>`` or a single
    segment; a ``from ... import`` binds one when its module is the kernel package
    or EMPTY -- and empty covers the package-relative ``from . import <mod>`` /
    ``from .. import <mod>``, because ``node.level`` is deliberately not read. In
    every case the final name must match a module the delivered kernel declares. A
    handle obtained any other way -- ``importlib.import_module``,
    ``sys.modules[...]`` -- yields no alias and the file is skipped (skip 4 in this
    section's header).

    TWO OF THOSE ADMISSIONS ARE UNQUALIFIED -- the bare ``import <mod>`` and the
    package-relative ``from . import <mod>`` -- AND THAT IS A DISCLOSED COLLISION,
    not a defended one. Matching the name IS the condition, never a guard against
    it: a project's own ``adapters.py`` reached either way, in a file that also
    mentions the kernel package anywhere (which is what the token-anywhere
    discovery selects on), resolves here to the KERNEL's ``adapters``. The
    conjunction needed for a false report is narrow -- that file must also rebind a
    name the kernel declares WITH keyword-only parameters, to a locally-defined
    callable missing one -- and narrowing the admission was considered and
    declined: it would narrow DETECTION, and under-inclusion is the direction that
    loses a real instance, which is the failure this whole section exists to
    close."""
    aliases: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if (len(parts) == 2 and parts[0] == _KERNEL_PACKAGE_NAME
                        and parts[1] in kernel_modules):
                    aliases[alias.asname or alias.name] = parts[1]
                elif len(parts) == 1 and parts[0] in kernel_modules:
                    aliases[alias.asname or alias.name] = parts[0]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in (_KERNEL_PACKAGE_NAME, ""):
                for alias in node.names:
                    if alias.name in kernel_modules:
                        aliases[alias.asname or alias.name] = alias.name
    return aliases


def _keyword_surface(node: ast.AST) -> Optional[Tuple["frozenset[str]", bool]]:
    """``(names this callable accepts by keyword, whether it accepts any keyword)``
    for a ``def``/``async def``/``lambda``; ``None`` for anything else.

    Positional-ONLY parameters are excluded from the name set on purpose: the
    caller cannot reach them by keyword, so their names cannot satisfy a
    keyword-only parameter of the declared shape."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return None
    args = node.args
    by_keyword = frozenset(
        [a.arg for a in args.args] + [a.arg for a in args.kwonlyargs])
    return by_keyword, args.kwarg is not None


def _local_callable_surfaces(tree: ast.Module) -> Dict[str, Optional[Tuple["frozenset[str]", bool]]]:
    """``name -> keyword surface`` for every function DEFINED in this file, at any
    nesting depth -- on the real project both stand-ins were defined inside a
    ``setUp`` method, which is why this walks the whole tree rather than
    ``tree.body``.

    A name defined more than once maps to ``None`` unless every definition of it
    has the identical keyword surface. Two candidates that disagree mean this pass
    cannot tell which one the binding takes, and guessing either way would be an
    answer to a question it did not resolve."""
    surfaces: Dict[str, Optional[Tuple["frozenset[str]", bool]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        surface = _keyword_surface(node)
        if node.name in surfaces and surfaces[node.name] != surface:
            surfaces[node.name] = None
        else:
            surfaces[node.name] = surface
    return surfaces


def check_kernel_call_shape_conformance(
    operator_project_dir: Path,
) -> List[KernelCallShapeDrift]:
    """Every operator-authored stand-in for a kernel function that cannot accept
    the shape the delivered kernel now declares.

    Quantified over the reconcile's OWN import-graph discovery
    (``discover_external_write_importers``) -- the same files this pass already
    reads, not a second enumeration that could disagree with it. That set is also
    the right one on its own merits: substituting a kernel symbol requires naming
    the kernel, and naming the kernel is what puts a file in that set.

    Returns one entry per binding, sorted by file then line. **AN EMPTY LIST MEANS
    NO DRIFT WAS DETECTED -- never that none exists.** Eight paths return without
    deciding -- seven of them here, the eighth inherited from the discovery this
    check quantifies over -- and they are enumerated in the section header above
    under "WHERE IT SKIPS RATHER THAN DECIDES". Read that list before letting any
    surface turn this result into an all-clear."""
    root = Path(operator_project_dir).resolve()
    declared = _kernel_declared_symbols(root)
    if not declared:
        return []
    kernel_modules = frozenset(declared)

    drifts: List[KernelCallShapeDrift] = []
    for path in discover_external_write_importers(root):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        aliases = _kernel_module_aliases(tree, kernel_modules)
        if not aliases:
            continue
        local_surfaces = _local_callable_surfaces(tree)
        try:
            relpath = path.resolve().relative_to(root).as_posix()
        except ValueError:  # pragma: no cover - defensive
            relpath = path.as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            # Named `assign_target`: a kernel function this check reads declares a
            # keyword-only parameter of the name this loop variable would
            # otherwise carry, and the collision reads as a false hit to anyone
            # auditing whether this code spells one.
            for assign_target in node.targets:
                if not isinstance(assign_target, ast.Attribute):
                    continue
                module = aliases.get(_dotted_name(assign_target.value))
                if module is None:
                    continue
                required = declared[module].get(assign_target.attr)
                if not required:
                    # Either not a symbol the kernel declares, or one whose
                    # declaration has no keyword-only parameters to be missing.
                    continue
                if isinstance(node.value, ast.Name):
                    surface = local_surfaces.get(node.value.id)
                    stand_in_name = node.value.id
                elif isinstance(node.value, ast.Lambda):
                    surface = _keyword_surface(node.value)
                    stand_in_name = "<lambda>"
                else:
                    # Not a callable authored in this file -- most often the
                    # restore half of a correct patch/teardown pair. See this
                    # section's header for why that is a skip, not a finding.
                    continue
                if surface is None:
                    continue
                by_keyword, accepts_any_keyword = surface
                if accepts_any_keyword:
                    continue
                missing = tuple(sorted(set(required) - by_keyword))
                if not missing:
                    continue
                drifts.append(KernelCallShapeDrift(
                    relpath=relpath, lineno=node.lineno, kernel_module=module,
                    symbol=assign_target.attr, stand_in_name=stand_in_name,
                    missing_keyword_parameters=missing))
    drifts.sort(key=lambda d: (d.relpath, d.lineno))
    return drifts


def record_adapter_enrolment_state(
    operator_project_dir: Path,
    blocking_reason: Optional[str],
    *,
    from_version: str,
    to_version: str,
) -> None:
    """Persist whether the adapter-enrolment manifest is CURRENTLY unusable, as
    durable, blocking, visible state -- set-reconciled from THIS run's verdict,
    never append-only.

    Mirrors ``record_read_provisioner_conformance`` exactly, for the same reason:
    an append-only recorder here would be a PERMANENT block. This kind
    deliberately records no content hash (so the stateless auto-reaper cannot
    clear it either -- editing an unrelated line in the manifest would satisfy a
    hash check without proving the manifest is readable again), and it carries
    no canonical id an acceptance flow could match. The only trustworthy
    clearing signal is "the check ran again and found nothing wrong" -- which is
    exactly what rebuilding this kind's entry from ``blocking_reason`` on every
    call provides. An earlier version of this recorder was append-only: it wrote
    an entry when the manifest was unreadable and NEVER removed it, so a project
    whose operator repaired the manifest exactly as instructed stayed blocked
    forever, with guidance telling them to do something they had already done.

    Call this UNCONDITIONALLY on every reconcile -- passing None for
    ``blocking_reason`` when there is no problem is what clears a previously
    written entry once the manifest has been repaired. Do not guard this call
    with ``if blocking_reason:``; that reintroduces the append-only defect this
    function exists to close.

    Single authority: only entries of this kind (``adapter_enrolment_unreadable``)
    are added or removed; every other entry is left exactly as found.
    """
    owned_kind = "adapter_enrolment_unreadable"
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []

    kept = [e for e in existing
            if not (isinstance(e, dict) and e.get("kind") == owned_kind)]

    if blocking_reason:
        kept.append({
            "mechanism_id": "adapter_enrolment",
            "writer_relpath": _OPERATOR_ADAPTER_MANIFEST_REL,
            "entrypoint_relpath": None,
            "requested_at": _utcnow_iso(),
            "from_version": from_version,
            "to_version": to_version,
            "kind": owned_kind,
            "reason": blocking_reason,
            "suggested_next_step": (
                f"Ask your assistant to repair {_OPERATOR_ADAPTER_MANIFEST_REL}. It "
                "should be a plain list of the adapter file names you have added. "
                "Until it is readable, this upgrade cannot safely tell which "
                "adapters still need updating, so it has stopped rather than "
                "guessing."),
            "status": "pending",
        })

    if kept == existing:
        return
    _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


#: The one kind ``record_capability_compatibility_state`` owns. Spelled once,
#: here, and read from here by everything that adds or removes it.
_COMPATIBILITY_NOT_RECORDED_KIND = "capability_compatibility_not_recorded"


def _declares_capabilities(operator_project_dir: Path) -> bool:
    """Whether this project has a capability inventory AT ALL.

    THE BOUND ON A FAIL-CLOSED CHECK'S INPUT SET, and it is here because the
    unbounded form was measured and was wrong. The compatibility record exists to
    answer a check that only ever asks about a DECLARED capability, so a project
    that declares none has nothing that check can refuse -- and "nothing was
    recorded" is not a finding about it. Quantified over every project instead,
    the durable block fired on every project with no capability kernel, which
    includes every build that does not write back at all.

    Measured, with the population stated: of this toolkit's own tests, FIFTEEN
    went red under the unbounded form. TWELVE were projects with no capability
    inventory at all, and those are the ones this bound is for. The other THREE
    declare a capability while carrying no file to run it, which this still
    reports -- correctly, and with a repair that clears it, since installing that
    file is what an update does.

    A PRESENCE QUESTION, NOT A SECOND READING. This does not parse the inventory
    or decide anything about its contents -- the classifier is the one reader of
    that. It asks only whether the file is there, which is the same distinction
    the classifier's own loader draws: a genuinely missing inventory means the
    project declares no capabilities, which is a complete and true answer, while
    a file that is present and damaged is a project whose declarations are
    unknown -- and unknown owes a record.

    ``os.stat``, never a truth-test on the path: a file that is there and cannot
    be opened must not read as one that is not there. Those are opposite facts,
    and here they point at opposite answers, so the unreadable case is treated as
    present -- the fail-closed direction.
    """
    try:
        os.stat(str(Path(operator_project_dir) / CAPABILITY_DESCRIPTOR_SET_REL))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def record_capability_compatibility_state(
    operator_project_dir: Path,
    not_recorded_message: Optional[str],
    *,
    from_version: str,
    to_version: str,
) -> None:
    """Persist "the structural-compatibility check was NOT recorded this run" as
    durable, blocking, visible state -- set-reconciled from THIS run's outcome,
    never append-only.

    WHY A PASS THAT RECORDED NOTHING NEEDS ITS OWN DURABLE ENTRY. The recorder
    returns rather than raises when it cannot write a verdict -- an unreadable
    kernel, an inventory it could not read, a write that failed -- and in every
    one of those it has written NOTHING and left any earlier record exactly as it
    was. To anything that does not look at what it returned, that is
    indistinguishable from a recorded pass: the upgrade reports success, the
    record on disk is whatever it already was, and every capability edited since
    then stays refused with nobody told why. Printing the reason is not enough,
    for the reason this module already learned about a different field: the note
    scrolls past and the project goes on reporting itself normal.

    Mirrors ``record_adapter_enrolment_state`` -- read that docstring for the full
    account of why this is set-reconciled. In short: an append-only recorder here
    would be a PERMANENT block, because this kind carries no content hash the
    stateless auto-reaper could clear (there is no single file whose editing
    proves the check ran) and no canonical id an acceptance flow could match. The
    only trustworthy clearing signal is "the check ran again and this time it
    recorded" -- which is what rebuilding this kind's entry from
    ``not_recorded_message`` on every call provides.

    Call this UNCONDITIONALLY: passing None when the pass DID record is what
    clears a previously written entry. Do not guard it with
    ``if not_recorded_message:``.

    ``reason`` is the recorder's own sentence, verbatim. It is not re-worded here
    because it names which of the three things went wrong and the repair for that
    one, and this function does not know which.

    "BLOCKING" IS MEASURED, NOT ASSUMED. What makes an entry here hold a project
    back is a selector in the emitted package, and which fields it reads is its
    business, not this writer's. Driven for real against an entry this function
    wrote, it classifies as one of the blocking writer states, so the word above
    is earned; a test pins that, because the claim is about another module's
    behaviour and would otherwise rot silently.

    Single authority: only entries of this kind are added or removed; every other
    entry is left exactly as found.
    """
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []

    kept = [e for e in existing
            if not (isinstance(e, dict)
                    and e.get("kind") == _COMPATIBILITY_NOT_RECORDED_KIND)]

    if not_recorded_message:
        # Imported here rather than at module scope: this module is reached from
        # the classifier's own import chain, so binding that chain at module
        # scope would leave whichever module imported first holding a half-built
        # copy of the other. Same convention as the migration set's own lazy
        # imports. The path is READ from the writer that owns it, never
        # re-spelled, so the entry always names the file that was not written.
        from capability_compatibility_record import COMPATIBILITY_RECORD_REL
        kept.append({
            "mechanism_id": "capability_compatibility",
            "writer_relpath": COMPATIBILITY_RECORD_REL,
            "entrypoint_relpath": None,
            "requested_at": _utcnow_iso(),
            "from_version": from_version,
            "to_version": to_version,
            "kind": _COMPATIBILITY_NOT_RECORDED_KIND,
            "reason": not_recorded_message,
            # SELF-CONTAINED, and that is a requirement rather than a style
            # preference. The single renderer that turns a queue entry into
            # operator-facing words returns the suggested next step and DROPS the
            # reason whenever a next step exists, so this string is the whole of
            # what an operator reads on the surface that outlives the terminal.
            # It therefore carries the cause and its fix -- the recorder's own
            # sentence, which names which of the three things went wrong and what
            # to do about that one -- and only then the re-run. Re-running clears
            # none of the three by itself; naming it alone would be an
            # instruction that, performed exactly as written, leaves the operator
            # exactly where they were. EIGHT other writers in this module put a
            # next step on this same queue; the two read alongside this one --
            # the adapter-enrolment entry and the did-not-finish entry -- are
            # self-contained for this reason. That is the population checked, not
            # a claim about all eight.
            "suggested_next_step": (
                f"{not_recorded_message} The way to run this check again is to "
                "ask your assistant to run `wizard reconcile`, which runs it "
                "against what is installed now. This entry clears by itself once "
                "the check has been recorded."),
            "status": "pending",
        })

    if kept == existing:
        return
    _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


def record_reconcile_incomplete(
    operator_project_dir: Path,
    detail: str,
    *,
    from_version: str,
    to_version: str,
) -> Path:
    """Persist "the upgrade safety check did not finish" as a blocking state.

    The apply itself may well have succeeded, and this deliberately does not undo
    it. What it prevents is the combination that actually hurts: a completed
    apply, a safety check that crashed, a note on stderr, and a project that
    reports itself normal. Since the read path now depends on this check having
    run, not-having-run is itself a blocking condition.

    Idempotent. Uses the same queue as every other remediation, so it is picked
    up by the project-wide predicate with no new channel.
    """
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    existing = [e for e in existing
                if not (isinstance(e, dict)
                        and e.get("kind") == "reconcile_incomplete")]
    existing.append({
        "mechanism_id": "upgrade_safety_check",
        "writer_relpath": MIGRATION_QUEUE_REL,
        "entrypoint_relpath": None,
        "requested_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "kind": "reconcile_incomplete",
        "reason": (
            "the upgrade safety check could not finish, so this project has not "
            f"been confirmed safe to run ({detail})"),
        "suggested_next_step": (
            "Ask your assistant to run `wizard reconcile`. That re-runs the same "
            "safety check against what is installed now. This entry clears by "
            "itself once the check completes."),
        "status": "pending",
    })
    _atomic_write(path, json.dumps(existing, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")
    return path


def _clear_reconcile_incomplete(operator_project_dir: Path) -> None:
    """Remove the did-not-finish marker. Called only from a reconcile run that
    reached this point, which is the only evidence that the check completed."""
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    if not path.exists():
        return
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(existing, list):
            return
    except (json.JSONDecodeError, OSError):
        return
    kept = [e for e in existing
            if not (isinstance(e, dict)
                    and e.get("kind") == "reconcile_incomplete")]
    if kept != existing:
        _atomic_write(path, json.dumps(kept, indent=2, ensure_ascii=False,
                                       sort_keys=True) + "\n")


def reconcile_missing_evidence_predicates(
    operator_project_dir: Path,
    build_repo_root: Path,
    *,
    from_version: str,
    to_version: str,
) -> List[PredicateStubRemediation]:
    """Back-compatible projection over :func:`reconcile_adapter_migrations`.

    Kept because existing callers and tests name this function; it is no longer
    a separate pass. There is exactly ONE pass over adapter modules now, and it
    applies every declared migration.
    """
    remediated, _outcomes, _blocking = reconcile_adapter_migrations(
        operator_project_dir, build_repo_root,
        from_version=from_version, to_version=to_version)
    return remediated


# ===== F-3B: hash-bound content record for scan.py's migration quarantine ====
#
# Anti-deadlock coupling with F-3A (relpath-keyed migration identity, Task 1):
# `_safe_pause_entrypoint`/`_write_paused_live_write_state` gate a writer's
# wrapper (or install a runtime block) WITHOUT ever touching the flagged
# `writer_relpath` file itself, and `_append_migration_request` queues it for
# the operator's rebuild flow -- but the file stays exactly as scanner-red as
# it was before. Left alone, the NEXT time the real build-time gate runs
# (`python3 agents/lib/external_write/scan.py agents/`, recursively) it
# re-flags that SAME still-unmigrated file and fails the build: a hard
# deadlock, since a non-technical operator has no way to "fix" a violation
# that is, by design, awaiting a future rebuild rather than an immediate
# repair. `scan.py`'s hash-bound quarantine (F-3B) closes that gap by
# exempting a violation ONLY when it is provably the SAME pause-time
# violation on the SAME unedited file -- this helper records the content hash
# that quarantine hinges on.
def _content_sha256(operator_project_dir: Path, writer_relpath: str) -> Optional[str]:
    """sha256 hex digest of ``writer_relpath``'s CURRENT on-disk bytes, read at
    pause/queue-time. Becomes ``paused_content_sha256`` in both the pause
    marker and the pending-migrations queue entry. Returns ``None`` -- never
    fabricates a hash -- if the file cannot be read; a caller storing
    ``None`` simply means the quarantine can never match it later (fail-
    closed), the same "cannot resolve, do not guess" discipline every other
    helper in this module follows (see `_extract_op_kind_literal`'s own
    docstring)."""
    try:
        content = (Path(operator_project_dir) / writer_relpath).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(content).hexdigest()


def _write_paused_live_write_state(
    operator_project_dir: Path,
    mechanism_id: str,
    writer_relpath: str,
    violations: List[Any],
    from_version: str,
    to_version: str,
    paused_op_kinds: List[str],
) -> None:
    """(F-55 B2) Write the pause-state marker for a ``paused_live_write``
    capability. Unlike ``_safe_pause_entrypoint``, this NEVER touches an
    entrypoint wrapper -- there is none to gate at this shape (see
    ``_is_under_capability_dir``'s own docstring). The capability keeps
    running; its live writes for the resolved ``paused_op_kinds`` are denied
    at RUNTIME instead, by the emitted write_gate's deny-branch reading this
    exact marker file (any ``*.json`` directly under
    PAUSED_MECHANISMS_DIR_REL). Mirrors ``_safe_pause_entrypoint``'s state
    shape (mechanism_id / writer_relpath / credentials_preserved /
    migration_status) with ``paused_op_kinds`` ADDED and
    ``entrypoint_relpath`` explicitly ``None``."""
    marker_path = _pause_marker_path(operator_project_dir, mechanism_id)

    state = {
        "mechanism_id": mechanism_id,
        "writer_relpath": writer_relpath,
        "entrypoint_relpath": None,
        "state": "paused_live_write",
        "paused_op_kinds": list(paused_op_kinds),
        "paused_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "reason": "external-write gate violation detected on upgrade",
        "violations": [
            {"path": writer_relpath, "line": getattr(v, "lineno", None),
             "kind": getattr(v, "kind", "")}
            for v in violations
        ],
        "credentials_preserved": True,
        "migration_status": "pending",
        "paused_content_sha256": _content_sha256(operator_project_dir, writer_relpath),
    }
    _pause_state_path(operator_project_dir, mechanism_id).parent.mkdir(
        parents=True, exist_ok=True)
    _atomic_write(
        _pause_state_path(operator_project_dir, mechanism_id),
        json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )

    # ★ SENTINEL SECOND. The enforcing ``.json`` record above is written FIRST because the two
    # halves of this marker have DIFFERENT readers: ``write_gate`` reads the record ONLY (the
    # string ``.pause`` occurs zero times in that module), while the inserted entrypoint guard's
    # own existence test reads the sentinel alone and the health surface answers "paused" on
    # either. So a crash between the two writes, in the other order, can leave the sentinel with
    # no record -- the capability REPORTS as switched off while the gate refuses nothing. Written
    # this way a crash leaves the enforcing record with no sentinel, which over-refuses, and the
    # next reconcile restores the sentinel.
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    if not marker_path.exists():
        marker_path.write_text("", encoding="utf-8")


# ===== Task B2: rebuild/migration forces accepted:false until re-trial =======
#
# F-62 root cause (real estate dogfood finding): a previously-ACCEPTED capability
# was rewritten into a scanner-red shape (rebuilt / migrated / never brought onto
# the current gate) and its descriptor stayed accepted:true with NO pause marker
# at all — only a manual expert edit (accepted:true -> false) prevented the
# un-retrialed, rewritten write path from being live-authorized. B1 made the
# PAUSED state coherent (accepted:false + marker + queued migration, never
# "accepted:true but paused" limbo) but never flips accepted itself — that is
# deliberately this task's job: the ONE place acceptance is REVOKED on a
# detected code change. The acceptance ceremony remains the sole writer of
# accepted:true.
#
# Fail-safe direction: if a capability's identity cannot be resolved (unknown /
# ambiguous), nothing is reset here — never a guess at which descriptor entry to
# touch. This is not a regression: a capability that cannot be resolved to a
# real, on-disk capability module was never a candidate for the runtime-block
# marker either (see resolve_paused_op_kinds's own empty-safe convention).


def _reset_accepted_for_scanner_red_capability(
    operator_project_dir: Path,
    build_repo_root: Path,
    mechanism_id: str,
    descriptor_set: List[Dict[str, Any]],
) -> Optional[str]:
    """(Task B2) Force ``descriptor.accepted`` back to ``False`` for every
    descriptor entry that resolves to the SAME capability as ``mechanism_id`` —
    a capability this reconcile just found scanner-red under
    ``agents/capabilities/`` (rebuilt, migrated, or never brought onto the
    current gate). Never inherits a prior ``accepted: true`` onto rewritten,
    un-retrialed code.

    Keys through the SAME A1 canonical-id identity resolver
    (``external_write.capability_identity``) every other lifecycle consumer
    uses — resolving ``mechanism_id`` in its own ``module_stem`` namespace and
    then matching every alias the resolved capability is known by (never a
    bare ``entry["id"] == mechanism_id`` string check), so a legacy identity
    split (a descriptor id that differs from the capability's own module stem
    — the estate/F-60 shape) still gets its accepted:true entry found and
    reset, not silently missed.

    Mutates ``descriptor_set`` in place (the caller's own just-loaded
    snapshot) and, if anything changed, atomically writes it back to
    ``security/capability_descriptors.json``. Returns the resolved
    ``canonical_id`` (for the caller to follow up with
    ``lifecycle_state.reconcile_state``), or ``None`` if this capability's
    identity could not be resolved — fail-safe: no guess, nothing touched.
    """
    try:
        capability_identity = _external_write_module(build_repo_root, "capability_identity")
        identity = capability_identity.build_capability_index(
            str(operator_project_dir)).resolve(mechanism_id, "module_stem")
    except Exception:
        return None

    changed = False
    for entry in descriptor_set:
        if (isinstance(entry, dict) and entry.get("id") in identity.aliases
                and entry.get("accepted") is True):
            entry["accepted"] = False
            changed = True
    if changed:
        _atomic_write(
            operator_project_dir / CAPABILITY_DESCRIPTOR_SET_REL,
            json.dumps(descriptor_set, indent=2, ensure_ascii=False) + "\n",
        )
    return identity.canonical_id


def _reconcile_lifecycle_state_best_effort(
    operator_project_dir: Path, build_repo_root: Path, canonical_id: str,
) -> None:
    """(Task B2) Call B1's ``lifecycle_state.reconcile_state`` so the pause-
    marker and pending-migration MATERIALIZED VIEWS become coherent with the
    (possibly just-reset) ``accepted`` SSOT. Reused, not re-implemented: this
    module already wrote its OWN marker via ``_write_paused_live_write_state``
    earlier in this same reconcile pass; ``reconcile_state`` MERGES onto that
    existing marker (adding the ``canonical_id`` field B1 introduced, and
    refreshing ``paused_op_kinds`` if stale) rather than discarding its
    upgrade-time diagnostics — see ``lifecycle_state._merge_marker_state``'s
    own docstring.

    Best-effort by design: a failure here (unresolvable identity, or a
    present-but-unreadable descriptor/migration-queue file —
    ``ReconcileStateError``) must not take down this whole upgrade-reconcile
    pass over every OTHER mechanism. The safety-critical act — forcing
    ``accepted`` back to ``False`` — has already landed (by
    ``_reset_accepted_for_scanner_red_capability``, above) regardless of
    whether this coherence step succeeds.
    """
    try:
        lifecycle_state = _external_write_module(build_repo_root, "lifecycle_state")
        lifecycle_state.reconcile_state(str(operator_project_dir), canonical_id)
    except Exception:
        pass


# ===== Task 4 (F-2): heal same-id descriptor twins at source =================================
#
# The D' single-line acceptance command (operator_acceptance.py's `resolve_pending_phase`)
# derives a capability's phase from its descriptor entry; when the descriptor set carries MORE
# THAN ONE entry sharing the exact same `id` (the registry never enforces `id` as a primary
# key), that is a data-integrity defect -- an `identity_conflict` (see capability_health.py's
# `_same_id_unaccepted_conflict_ids`) -- not something a non-technical operator should ever be
# asked to dedup by hand. This heals it AT SOURCE, during the SAME scanner-status-independent
# reconcile pass as B2b/B2 above, so a corrupted registry self-heals on the next upgrade.

def _heal_same_id_descriptor_twins(operator_project_dir: Path) -> List[str]:
    """(Task 4, F-2) Dedup/strip unaccepted orphaned same-id descriptor twins in
    ``security/capability_descriptors.json``.

    For every capability_id with 2+ raw entries sharing that EXACT id string where MORE THAN
    ONE of them is unaccepted (the same trigger ``capability_health`` surfaces as
    ``identity_conflict``):
      * exactly one of the group is ``accepted: true`` -- keep it, strip every unaccepted
        duplicate (they add nothing an accepted row doesn't already carry: the ledger/audit
        history any of them might have authorized is keyed by the shared ``id`` string, not by
        the row's position in the array, so it stays reachable regardless of which row survives);
      * none of the group is accepted -- keep the FIRST occurrence (stable, deterministic),
        strip the rest (a clean, never-touched duplicate carries no state of its own to lose --
        the same "safe to retire" reasoning ``capability_health``'s normalized-twin
        classification already applies to a different-but-equivalent shape);
      * MORE THAN ONE of the group is accepted -- a genuinely contradictory shape this function
        does not resolve; left completely untouched for a person to sort out (never guessed).

    A group with only ONE unaccepted entry (0 or 1) is entirely untouched, whether or not it
    also has an accepted row -- this mirrors ``capability_health``'s own ">1 unaccepted" trigger
    exactly, so healing and detection never disagree about what counts as a conflict.

    Returns the sorted list of capability_ids actually healed this pass (mirrors every other
    scanner-status-independent pass's own "ids acted on" return convention, e.g.
    ``_reconcile_conformant_rebuild_staleness``). Fail-safe: an absent/unreadable/malformed
    descriptor set is a normal no-op (``[]``), never a raised error blocking the rest of
    reconcile -- mirrors ``_load_capability_descriptor_set``'s own fail-safe convention (this
    function reuses it rather than re-reading the file a second way)."""
    entries = _load_capability_descriptor_set(operator_project_dir)
    if not entries:
        return []

    by_id: Dict[str, List[int]] = {}
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        cap_id = entry.get("id")
        if isinstance(cap_id, str) and cap_id:
            by_id.setdefault(cap_id, []).append(idx)

    keep_indices = set(range(len(entries)))
    healed: List[str] = []
    for cap_id, idxs in by_id.items():
        if len(idxs) <= 1:
            continue
        accepted_idxs = [i for i in idxs if entries[i].get("accepted") is True]
        unaccepted_idxs = [i for i in idxs if entries[i].get("accepted") is not True]
        if len(unaccepted_idxs) <= 1:
            # Not this check's concern -- 0 or 1 unaccepted entry in the group, whether or not
            # an accepted row is also present (mirrors capability_health's own trigger exactly).
            continue
        if len(accepted_idxs) > 1:
            # Genuinely contradictory -- more than one row claims to be THE accepted one for
            # this id. Not auto-resolved; leave every row untouched for a human to sort out.
            continue
        if len(accepted_idxs) == 1:
            # Keep the accepted row; every unaccepted duplicate is a stale, safely-discardable
            # twin -- the accepted row is now authoritative.
            for i in unaccepted_idxs:
                keep_indices.discard(i)
        else:
            # None accepted -- keep the first occurrence (stable, deterministic), strip the rest.
            for i in unaccepted_idxs[1:]:
                keep_indices.discard(i)
        healed.append(cap_id)

    if not healed:
        return []

    new_entries = [entries[i] for i in sorted(keep_indices)]
    _atomic_write(
        operator_project_dir / CAPABILITY_DESCRIPTOR_SET_REL,
        json.dumps(new_entries, indent=2, ensure_ascii=False) + "\n",
    )
    return sorted(healed)


# ===== Task B2b: conformant-rebuild acceptance-hash staleness (the SCANNER-CLEAN half) =======
#
# B2 above only ever revokes a capability the AST scanner finds RED -- a raw kernel-write / bypass
# shape. A capability that was rebuilt but kept its `run_operation` / `run_enveloped_operation`
# call shape stays scanner-clean and NEVER enters `by_relpath` (the loop above never even sees
# it), so it would otherwise keep `accepted: true` forever: write_gate authorizes on
# `accepted is True` alone and never re-checks `implementation_hash`. This closes that half by
# running B2b's detector/revoker (`lifecycle_state.acceptance_hash_is_stale` /
# `revoke_stale_acceptance`, agents/lib/external_write/lifecycle_state.py) against EVERY
# capability-dir canonical id known to this project -- not only the scanner-flagged ones.

def _reconcile_conformant_rebuild_staleness(
    operator_project_dir: Path, build_repo_root: Path,
) -> List[str]:
    """(Task B2b) Revoke acceptance for every capability-dir capability whose
    ``implementation_hash`` no longer matches its acceptance audit record, REGARDLESS of whether
    the AST scanner flagged it -- the scanner-red ones above are already reset by
    ``_reset_accepted_for_scanner_red_capability``, and re-checking them here is a harmless no-op
    (already ``accepted: false``, so ``acceptance_hash_is_stale`` reports "not accepted -> not
    stale" and nothing further happens to them).

    Best-effort, per capability (mirrors ``_reconcile_lifecycle_state_best_effort``'s own
    convention): a failure resolving or checking ONE capability must never take down this whole
    reconcile pass over every other one.

    CEILING (disclosed, per this task's brief): this runs once per upgrade-reconcile pass -- NOT a
    per-write runtime guarantee. A stale acceptance stays live until the next upgrade/reconcile
    (or an operate-time ``revoke_stale_acceptance`` call, wired the same way at B2b's own
    docstring).

    Returns the canonical ids actually revoked this pass (never surfaced to the operator as raw
    ids directly -- see ``ReconcileResult.stale_acceptance_reset``'s own docstring)."""
    revoked: List[str] = []
    try:
        capability_identity = _external_write_module(build_repo_root, "capability_identity")
        lifecycle_state = _external_write_module(build_repo_root, "lifecycle_state")
    except Exception:
        return revoked
    try:
        index = capability_identity.build_capability_index(str(operator_project_dir))
    except Exception:
        return revoked
    for canonical_id in sorted(index.canonical_ids):
        try:
            result = lifecycle_state.revoke_stale_acceptance(
                str(operator_project_dir), canonical_id)
        except Exception:
            continue
        if getattr(result, "revoked", False):
            revoked.append(result.canonical_id)
    return revoked


def _pause_marker_path(operator_project_dir: Path, mechanism_id: str) -> Path:
    return Path(operator_project_dir) / PAUSED_MECHANISMS_DIR_REL / f"{mechanism_id}.pause"


def _pause_state_path(operator_project_dir: Path, mechanism_id: str) -> Path:
    return Path(operator_project_dir) / PAUSED_MECHANISMS_DIR_REL / f"{mechanism_id}.json"


def _sh_single_quote(value: str) -> str:
    """``value`` as one POSIX single-quoted shell word.

    ESCAPES rather than validating-and-skipping. A relpath or an id carrying an
    apostrophe is legal on every filesystem this runs on, and the alternative --
    omitting the tripwire for such a wrapper -- would silently exempt exactly the
    mechanism nobody would think to check.
    """
    return "'" + str(value).replace("'", "'\\''") + "'"


def _guard_recorder_lines(mechanism_id: str, entrypoint_relpath: str) -> str:
    """The lines the fired guard runs to make its own firing survive on disk.

    ONE producer, two consumers: ``_guard_block`` (a wrapper being paused now) and
    ``_insert_tripwire_into_existing_guard`` (a wrapper paused before this existed).
    A second copy of these lines is how the two populations come to be recorded
    differently.

    Three properties are load-bearing and each is here on purpose:

      * THE EXIT IS NOT PART OF THIS. These lines end at the recorder call. The
        guard's ``exit 0`` is its own statement, after them, unconditional -- any
        shape like ``recorder && exit 0`` falls through to the payload when the
        recorder fails, which is a paused writer running live against the
        operator's real external surface.
      * ``|| :`` NEUTRALISES THE RECORDER'S STATUS. Not cosmetic: a wrapper invoked
        as ``sh -e wrapper.sh`` would otherwise abort on a nonzero recorder before
        reaching the exit. The recorder still reports honestly (a nonzero exit and
        a structured stderr line); it is this layer that refuses to act on it.
      * STDOUT IS THE WRAPPER'S. The recorder is redirected to ``/dev/null`` on
        stdout so it can never be mistaken for the paused script's own output;
        stderr is deliberately NOT redirected, so its one structured line lands in
        whatever log the scheduler already collects.
    """
    prefix = _relative_prefix(entrypoint_relpath)
    recorder = f"{prefix}/{SUPPRESSED_INVOCATION_RECORDER_REL}"
    pause_state = _wrapper_guard_pause_state_ref(entrypoint_relpath, mechanism_id)
    return (
        "  # Records that this run was stopped, so it survives somewhere other than\n"
        "  # this log file. Failing to record it can never let the paused work run:\n"
        "  # the exit below is a separate, unconditional statement, and `|| :` stops a\n"
        "  # nonzero status here from pre-empting it under `sh -e`.\n"
        f'  python3 "{_GUARD_HERE_VAR}/{recorder}" record \\\n'
        f"    --mechanism-id {_sh_single_quote(mechanism_id)} \\\n"
        f"    --entrypoint {_sh_single_quote(entrypoint_relpath)} \\\n"
        f'    --project-root "{_GUARD_HERE_VAR}/{prefix}" \\\n'
        f'    --pause-state "{_GUARD_HERE_VAR}/{pause_state}" >/dev/null || :\n'
    )


def _guard_block(mechanism_id: str, writer_relpath: str, marker_from_wrapper: str,
                 from_version: str, to_version: str,
                 entrypoint_relpath: str) -> str:
    """The guard, comments included, as it is written into the operator's own file.

    ITS COMMENTS SAY ONLY WHAT THIS FUNCTION CAN ESTABLISH: which upgrade paused
    this entrypoint, which file was found writing outside the project, and what
    clears it. It used to close with an unconditional promise that a genuinely
    separate read-only entrypoint was unaffected -- the same claim class the impact
    notice REFUSES to make unless such an entrypoint was positively verified to
    survive the pause. Nothing here is passed that determination, and a promise on a
    per-mechanism fact this function does not have is not made truer by hedging it,
    so it is not made at all. ``_pause_notice_lines`` is where that fact exists and
    where the operator is told it, one way or the other.

    The promise reached operator wrappers for as long as this guard has existed, and
    changing it here reaches only guards written from now on.
    ``_WITHDRAWN_CONTINUITY_CLAIMS`` is how the already-written copies are found and
    corrected in the notice instead. The reason it is corrected there rather than in
    the wrapper is NOT that this toolkit never writes to an operator's wrapper -- it
    does, to add the record-keeping lines
    (``_insert_tripwire_into_existing_guard``). It is that the whole-file byte-identity
    post-condition guarding that write is what keeps a guard rewrite from silently
    un-pausing a writer, and rewriting comment text inside the guard would mean
    widening it.
    """
    return (
        f"{_GUARD_BEGIN}\n"
        f"# This entrypoint was safe-paused by the upgrade to {to_version} (from "
        f"{from_version}) because {writer_relpath} was found to change something "
        "outside this project directly, bypassing the external-write safety check.\n"
        "# It stays paused -- and its saved access (credentials) stays untouched -- until\n"
        "# the fix is reviewed and approved through the rebuild-paused-capability flow.\n"
        '_RECONCILE_HERE="$(cd "$(dirname "$0")" && pwd)"\n'
        f'if [ -e "{_GUARD_HERE_VAR}/{marker_from_wrapper}" ]; then\n'
        f"{_GUARD_PAUSED_ECHO_LINE}\n"
        f"{_guard_recorder_lines(mechanism_id, entrypoint_relpath)}"
        f"{_GUARD_EXIT_LINE}\n"
        "fi\n"
        f"{_GUARD_END}\n"
        "\n"
    )


def _relative_prefix(wrapper_relpath: str) -> str:
    """``..`` segments from the wrapper's own directory back up to the project
    root — computed statically at pause-time (we know the wrapper's relpath then),
    so the inserted guard never needs runtime path arithmetic beyond a plain
    existence check."""
    depth = len(Path(wrapper_relpath).parent.parts)
    return "/".join([".."] * depth) if depth else "."


def _wrapper_guard_marker_ref(entrypoint_relpath: str, mechanism_id: str) -> str:
    """The exact marker-existence-check path string the inserted guard block
    (see ``_guard_block``) embeds for ``mechanism_id``, as seen from
    ``entrypoint_relpath``'s own wrapper location. Cut 1.4 fold (Finding #5a
    -- non-blocking minor, DRY): extracted so
    ``_rewrite_wrapper_guard_marker_id`` and ``_wrapper_guard_still_
    references_legacy_marker`` -- which each used to reconstruct this SAME
    string independently -- can never silently diverge if the marker-path
    format ever changes. This is on the fail-closed pause-safety path
    (F-3B coupling): a mismatch between the two reconstructions could either
    fail to rewrite a stale guard reference, or fail to detect one still
    present -- both would silently un-pause a writer. Pure string
    construction; no I/O."""
    prefix = _relative_prefix(entrypoint_relpath)
    return f"{prefix}/{PAUSED_MECHANISMS_DIR_REL}/{mechanism_id}.pause"


def _wrapper_guard_marker_test(entrypoint_relpath: str, mechanism_id: str) -> str:
    """The marker reference AS THE GUARD'S OWN EXISTENCE TEST SPELLS IT -- quoted, and
    prefixed by the variable the guard resolves its directory into.

    WHY THE ANCHORS MATTER. The reference is a DEPTH-RELATIVE path, so an unanchored
    substring test lets one depth match another: ``../<marker>`` occurs inside
    ``../../<marker>``, and ``./<marker>`` inside ``../<marker>``. Measured: a copy of a
    paused wrapper one directory shallower looked like a second claimant of the same
    mechanism, the join went ambiguous, and the live wrapper kept its original bytes with
    no tripwire -- a fail-closed outcome, but caused by a false positive rather than by a
    real ambiguity. Anchored on both sides, only the reference at THIS wrapper's own
    depth counts.

    Built from the same single helper as every other guard-reference site, so the two can
    never diverge.
    """
    return f'"{_GUARD_HERE_VAR}/{_wrapper_guard_marker_ref(entrypoint_relpath, mechanism_id)}"'


def _wrapper_guard_pause_state_ref(entrypoint_relpath: str,
                                   mechanism_id: str) -> str:
    """The pause-STATE record's path as seen from ``entrypoint_relpath``'s own
    wrapper location -- the companion of ``_wrapper_guard_marker_ref``, built the
    same way from the same constant.

    The fired guard hands this to the recorder so the recorder can read the
    entangled-read-output determination this module derived at pause time. Passing
    the path (rather than letting the recorder compose it) is what keeps
    ``PAUSED_MECHANISMS_DIR_REL`` from acquiring one more spelling: it is already
    duplicated-by-value at each side of the build/emitted boundary that needs it,
    and the recorder is on neither side of that -- it is handed the answer.
    """
    prefix = _relative_prefix(entrypoint_relpath)
    return f"{prefix}/{PAUSED_MECHANISMS_DIR_REL}/{mechanism_id}.json"


def _within_project(operator_project_dir: Path, path: Path) -> bool:
    """Whether ``path`` really lives inside the project, symlinks resolved.

    The lexical tests (absolute, ``..``) miss a symlink: it is neither, and it
    resolves wherever its target is. Nothing here reads or writes anything outside an
    operator's own project, and a path that cannot be resolved is treated as outside.
    """
    try:
        real_root = Path(os.path.realpath(str(operator_project_dir)))
        real_path = Path(os.path.realpath(str(path)))
    except OSError:
        return False
    return real_path != real_root and real_root in real_path.parents


def _discover_guarded_wrappers(operator_project_dir: Path) -> List[str]:
    """Relpaths of the operator's own files that CARRY A MANAGED PAUSE GUARD, found by
    looking for the guard rather than by trusting a field.

    WHY THIS EXISTS, measured on a copy of a real operator project: **every real pause
    record on that estate declares ``entrypoint_relpath: null``** (they are
    ``paused_live_write`` records written by the state reconciler, which gates an
    op_kind rather than a file), while the wrapper carrying the live entrypoint guard —
    the one whose firing silently stopped a daily summary, an alert and a backup for
    nine days — sits on disk naming that same mechanism's pause marker. Anything keyed
    on that field alone therefore has **zero reach on the population it was built
    for**, and no fixture written from the same assumption as the code can show it. The
    guard is self-identifying, so it is what gets looked for.

    Bounded and declared: the project's own tree with ``_DISCOVERY_EXCLUDE_DIR_NAMES``
    pruned — which is what keeps `.wizard/backups/` snapshots out, since a frozen copy
    of past state is not a file an operator can act on. Same discovery shape, and the
    same lesson, as ``discover_external_write_importers``: a fixed directory list
    missed a real writer on this same estate.

    ``.sh`` only, because that is the extension the pause writer produces
    (``run_<stem>.sh``). Stated as a limit rather than left implicit: a guard
    hand-copied into a file with another extension is not found here. Symlinks are
    skipped, and identity is NOT taken from any of this — see
    ``_guarded_wrapper_for_declared_id``, which joins on the marker the guard itself
    names.

    Never raises: it runs on the ordinary upgrade path.
    """
    root = Path(operator_project_dir)
    found: List[str] = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in _DISCOVERY_EXCLUDE_DIR_NAMES)
        for name in sorted(filenames):
            if not name.endswith(".sh"):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not _within_project(root, path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            if _GUARD_BEGIN not in text:
                continue
            try:
                found.append(path.relative_to(root).as_posix())
            except ValueError:  # pragma: no cover - built under root
                continue
    return sorted(found)


def _guarded_wrapper_for_declared_id(
    operator_project_dir: Path,
    guarded_wrappers: Sequence[str],
    mechanism_id: str,
) -> Tuple[Optional[str], List[str]]:
    """``(relpath, claimants)`` for the guarded wrapper that gates ``mechanism_id``.

    THE JOIN IS THE MARKER THE GUARD ITSELF TESTS, matched in the ANCHORED form the
    guard spells it in (``_wrapper_guard_marker_test``; the unanchored form let one
    depth's reference match another's). A wrapper's path, directory and stem decide
    nothing: two of them could be named anything, and inferring a mechanism from a
    filename is how a rename points a pass at another mechanism's wrapper.

    Deny-by-default in both directions. No match → ``(None, [])``: nothing is
    established, nothing is claimed. TWO OR MORE matches → ``(None, [both paths])``:
    which one gates the mechanism is not established either, so neither is written to --
    and **the claimants are returned rather than discarded**, because the route out of
    that refusal is a person reading the files and they cannot do that without being
    told which files.
    """
    matches = []
    for relpath in guarded_wrappers:
        marker_test = _wrapper_guard_marker_test(relpath, mechanism_id)
        path = Path(operator_project_dir) / relpath
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if _GUARD_BEGIN in text and marker_test in text:
            matches.append(relpath)
    if len(matches) == 1:
        return matches[0], matches
    return None, matches


def _rewrite_wrapper_guard_marker_id(
    operator_project_dir: Path,
    entrypoint_relpath: str,
    legacy_id: str,
    migration_id: str,
) -> bool:
    """(F-3A CRITICAL fix) ``entrypoint_relpath``'s wrapper may ALREADY carry a
    safe-pause guard block inserted by an EARLIER reconcile pass (before this
    identity split existed). That guard's marker-existence check
    (``_guard_block``) is a FROZEN string literally naming the ``legacy_id``
    ``.pause`` filename -- ``_safe_pause_entrypoint`` never rewrites an
    existing guard (its own idempotency check is exactly ``_GUARD_BEGIN not
    in original``). If ``_migrate_legacy_bespoke_identity`` then moved/removed
    that legacy marker file without also updating this frozen reference, the
    guard's ``-e`` check would find nothing and the wrapper would run the
    paused script again -- silently UN-PAUSING a writer that was safe-paused
    before this fix landed.

    Rewrites that ONE embedded path in place, from the legacy filename to the
    new ``migration_id``-keyed filename, so the guard and the marker this
    same reconcile pass (re)writes under ``migration_id`` stay in agreement.
    No-op (returns False) when there is no guard block, the ids already
    match, or the guard does not reference the exact legacy filename (nothing
    to migrate) -- never a blind substring replace that could touch an
    unrelated marker reference."""
    if legacy_id == migration_id:
        return False
    wrapper_path = Path(operator_project_dir) / entrypoint_relpath
    try:
        original = wrapper_path.read_text(encoding="utf-8")
    except OSError:
        return False
    if _GUARD_BEGIN not in original:
        return False
    old_marker_ref = _wrapper_guard_marker_ref(entrypoint_relpath, legacy_id)
    new_marker_ref = _wrapper_guard_marker_ref(entrypoint_relpath, migration_id)
    if old_marker_ref not in original:
        return False
    _atomic_write(wrapper_path, original.replace(old_marker_ref, new_marker_ref))
    return True


def _wrapper_guard_still_references_legacy_marker(
    operator_project_dir: Path, entrypoint_relpath: str, legacy_id: str,
) -> bool:
    """(F-3A residual fix, Step 5 gate) Best-effort read of
    ``entrypoint_relpath``'s CURRENT on-disk content -- called only after a
    ``_rewrite_wrapper_guard_marker_id`` attempt did NOT return ``True`` -- to
    tell apart the two reasons that can happen: (a) there was never a guard
    block naming the legacy marker to begin with (no wrapper, no
    ``_GUARD_BEGIN``, or a guard that already names something else), in which
    case deleting the legacy ``.pause`` file is harmless; versus (b) a guard
    IS present and still literally names the legacy marker file, in which
    case deleting it would leave that guard's ``-e`` check pointing at
    nothing -- silently un-pausing the writer. Mirrors
    ``_rewrite_wrapper_guard_marker_id``'s own read + reference-reconstruction
    logic, but never mutates anything; any read failure is treated as "no
    guard to protect" (fail-closed lives in the caller only withholding the
    unlink when this returns True, not in guessing here)."""
    wrapper_path = Path(operator_project_dir) / entrypoint_relpath
    try:
        content = wrapper_path.read_text(encoding="utf-8")
    except OSError:
        return False
    if _GUARD_BEGIN not in content:
        return False
    old_marker_ref = _wrapper_guard_marker_ref(entrypoint_relpath, legacy_id)
    return old_marker_ref in content


# ===== The suppressed-invocation tripwire, and its reach ======================
#
# THE PROBLEM THIS SOLVES, AND WHY IT NEEDED ITS OWN MECHANISM
#
# ``_safe_pause_entrypoint`` inserts a guard ONLY when the wrapper does not already
# carry one (``if _GUARD_BEGIN not in original``), and nothing else rewrites a
# guard's BODY -- ``_rewrite_wrapper_guard_marker_id`` rewrites exactly one embedded
# marker path and says so.
#
# So a tripwire added only to newly-generated guard bodies would reach none of the
# wrappers that already carry a guard -- which is the entire population that has
# ever exhibited the problem. On a real operator estate a wrapper paused before any
# of this existed fired NINE TIMES OVER NINE DAYS with nobody told. A mechanism
# whose consuming branch never executes on the only population that has the problem
# is not a fix.
#
# WHY THE CHANGE IS AN INSERTION AND NOT A REGENERATION. Replacing an existing
# guard body would be a rewrite on the fail-closed pause-safety path: a rewrite
# that goes wrong un-pauses a live writer, which is far worse than a missing count.
# So one anchored insertion is made and NOTHING else is touched -- the marker the
# guard pauses on, the comment lines, the exit, and every byte of the operator's own
# payload stay exactly as they are. That is verified as a POST-CONDITION over the
# whole file before anything is published, not assumed from the construction.

def _read_wrapper_bytes_exact(wrapper_path: Path) -> str:
    """A wrapper's content with its line endings EXACTLY as they are on disk.

    ``Path.read_text`` applies universal newlines, so a CRLF wrapper reads back
    LF-normalised. That silently defeated the whole-file post-condition below: the
    candidate and the original were both compared post-normalisation, so they
    matched, and then the write emitted LF -- converting every line ending in the
    operator's own payload. Measured before this was fixed: a CRLF wrapper went in
    with 10 CRLF pairs and came out with 0, reported as ``upgraded``, while this
    module's docstring claimed the payload was byte-identical.

    Decoding the raw bytes keeps ``\\r\\n`` intact, which is what makes the
    post-condition a statement about the file rather than about a normalisation of
    it. A non-UTF-8 wrapper raises ``UnicodeDecodeError``, handled by the caller.
    """
    return wrapper_path.read_bytes().decode("utf-8")


# ----- WHAT A REFUSAL MAY AND MAY NOT SAY -------------------------------------
#
# THIS SURFACE MAKES NO CLAIM ABOUT WHETHER A REFUSED WRAPPER IS STILL STOPPED, and
# that absence is the design rather than an omission.
#
# It carried such a claim three times. First one blanket sentence ("each one is still
# safely paused; what is missing is only the record-keeping"). Then a three-value
# determination computed from the file, meant to make the sentence true per class.
# Each round the wording improved and each round it was measured false over a wrapper
# whose payload RAN -- most recently through the refusal class whose DEFINING property
# is a guard shape this module does not recognise, where the determination rested on
# two substrings found anywhere inside that unrecognised block.
#
# The lesson is not about wording. Substring matching over a shell block cannot
# establish "this guard will stop this writer": a marker reference and an exit line
# can both be present in a block that is inverted (`[ ! -e ]`), disabled
# (`if false; then`), positioned below the payload, or unparseable by the shell. The
# mechanism available here cannot support the claim, so the claim is gone rather than
# refined a fourth time.
#
# What a refusal reports is only what was established: WHICH wrapper, THAT the
# record-keeping lines were not added to it, and WHY -- plus a route to the one thing
# that can actually answer the protection question, which is a person reading the
# file. Saying nothing about protection status is defensible and true.

#: Every refusal label, one per cause, each with its own plain sentence below. A
#: closed vocabulary rather than one generic label, because five distinct causes
#: previously reached the operator as one identical note -- and because the
#: dispatcher's membership test decides whether a refusal is REPORTED AT ALL, so a
#: label missing from this tuple is a silently dropped refusal, which is the
#: invisible-gap class this whole task exists to close. Pinned by
#: ``test_every_refusal_label_is_reportable_and_has_its_own_sentence``.
_REFUSED = "refused"
_REFUSED_UNREADABLE_WRAPPER = "refused_unreadable_wrapper"
_REFUSED_NOT_TEXT = "refused_not_text"
_REFUSED_GUARD_NOT_ONE_BLOCK = "refused_guard_not_one_block"
_REFUSED_GUARD_MARKERS_OUT_OF_ORDER = "refused_guard_markers_out_of_order"
_REFUSED_GUARD_REGION_NOT_DELIMITED = "refused_guard_region_not_delimited"
_REFUSED_GUARD_EXIT_BEFORE_MESSAGE = "refused_guard_exit_before_message"
_REFUSED_FOREIGN_MARKER = "refused_foreign_marker"
_REFUSED_LINE_ENDINGS = "refused_line_endings"
_REFUSED_UNRECOGNISED_GUARD = "refused_unrecognised_guard"
_REFUSED_CHANGE_NOT_CONFINED = "refused_change_not_confined"
_REFUSED_WRITE_FAILED = "refused_write_failed"
_REFUSED_READBACK_FAILED = "refused_readback_failed"
_REFUSED_NOT_VERIFIED = "refused_not_verified"
_REFUSED_NEEDS_PERSON = "refused_needs_person"
_REFUSED_UNREADABLE_PAUSE_RECORD = "refused_unreadable_pause_record"
_REFUSED_UNPARSEABLE_PAUSE_RECORD = "refused_unparseable_pause_record"
_REFUSED_PAUSE_RECORD_WRONG_SHAPE = "refused_pause_record_wrong_shape"
_REFUSED_ID_DISAGREEMENT = "refused_id_disagreement"
_REFUSED_ID_ABSENT = "refused_id_absent"
#: DECLARED, but not as a name anything could use: ``""``, whitespace, a number, a
#: boolean, a list, an object. The absent-vs-different split keyed on ``is None``, so
#: every one of those was reported as naming a DIFFERENT job than its filename --
#: three facts collapsed into the one that is repaired by choosing between two names,
#: which is not the repair any of them needs.
_REFUSED_ID_NOT_A_NAME = "refused_id_not_a_name"
#: The record names no wrapper AND more than one guarded file claims this mechanism's
#: pause marker. Which one gates it is not established, so none is written to.
_REFUSED_WRAPPER_NOT_ESTABLISHED = "refused_wrapper_not_established"
_REFUSED_CANNOT_RECORD_ID = "refused_cannot_record_id"
_REFUSED_UNEXPECTED = "refused_unexpected"
#: Not a wrapper at all -- the whole pass could not run. Rendered as a pass-wide
#: statement on BOTH surfaces, never as one unnamed job with a reporting gap.
_REFUSED_PASS_NOT_RUN = "refused_pass_not_run"

_REFUSAL_OUTCOMES: Tuple[str, ...] = (
    _REFUSED,
    _REFUSED_UNREADABLE_WRAPPER,
    _REFUSED_NOT_TEXT,
    _REFUSED_GUARD_NOT_ONE_BLOCK,
    _REFUSED_GUARD_MARKERS_OUT_OF_ORDER,
    _REFUSED_GUARD_REGION_NOT_DELIMITED,
    _REFUSED_GUARD_EXIT_BEFORE_MESSAGE,
    _REFUSED_FOREIGN_MARKER,
    _REFUSED_LINE_ENDINGS,
    _REFUSED_UNRECOGNISED_GUARD,
    _REFUSED_CHANGE_NOT_CONFINED,
    _REFUSED_WRITE_FAILED,
    _REFUSED_READBACK_FAILED,
    _REFUSED_NOT_VERIFIED,
    _REFUSED_NEEDS_PERSON,
    _REFUSED_UNREADABLE_PAUSE_RECORD,
    _REFUSED_UNPARSEABLE_PAUSE_RECORD,
    _REFUSED_PAUSE_RECORD_WRONG_SHAPE,
    _REFUSED_ID_DISAGREEMENT,
    _REFUSED_ID_ABSENT,
    _REFUSED_ID_NOT_A_NAME,
    _REFUSED_WRAPPER_NOT_ESTABLISHED,
    _REFUSED_CANNOT_RECORD_ID,
    _REFUSED_UNEXPECTED,
    _REFUSED_PASS_NOT_RUN,
)

#: One plain sentence per cause. NO jargon, no exception text, no internal cost
#: asides -- and, deliberately, NO statement about whether the job is still stopped.
#: Each says what could not be done and why, which is what was established.
_REFUSAL_OPERATOR_NOTES: Dict[str, str] = {
    _REFUSED: "we could not add the lines that record a skipped run",
    _REFUSED_UNREADABLE_WRAPPER: (
        "we could not read the file that starts this job, so we could not add the "
        "lines that record a skipped run"),
    _REFUSED_NOT_TEXT: (
        "the file that starts this job is not plain text we can read, so we could "
        "not add the lines that record a skipped run"),
    # FOUR sentences where there was one. The single sentence said "has more than
    # one of our safety blocks in it", which was true at one of its four return
    # sites and false at three -- a one-begin/zero-end wrapper has FEWER than one
    # complete block, and out-of-order markers are one block written wrongly. Those
    # routes previously rendered a true generic sentence, so sharpening the label
    # without splitting it MOVED a false claim onto the operator surface.
    _REFUSED_GUARD_NOT_ONE_BLOCK: (
        "the file that starts this job does not contain exactly one complete safety "
        "block of ours -- there is either more than one, or one that is missing its "
        "start or end -- so we could not tell which part applies and did not change "
        "it"),
    _REFUSED_GUARD_MARKERS_OUT_OF_ORDER: (
        "in the file that starts this job, the start and end markers of our safety "
        "block are the wrong way round, so we could not tell where the block begins "
        "and ends, and did not change it"),
    # "for a DIFFERENT job" was false: this route is reached whenever the block
    # carries record-keeping lines that are not the ones we would write now, which
    # includes lines for THIS job that have been reformatted. What is established is
    # that they do not match, not whose they are.
    _REFUSED_GUARD_REGION_NOT_DELIMITED: (
        "the file that starts this job already has record-keeping lines that are not "
        "the ones we would write, and the block's own message and stop lines are not "
        "each present exactly once, so we could not tell which part to replace"),
    _REFUSED_GUARD_EXIT_BEFORE_MESSAGE: (
        "in the file that starts this job, the block's stop line comes before its "
        "message, so we could not tell which part to replace"),
    _REFUSED_FOREIGN_MARKER: (
        "the safety block in the file that starts this job refers to a different "
        "job's pause record, so we did not change it"),
    _REFUSED_LINE_ENDINGS: (
        "the file that starts this job uses Windows-style line endings, which the "
        "lines we add cannot work with -- converting it to plain line endings would "
        "let it report"),
    _REFUSED_UNRECOGNISED_GUARD: (
        "the safety block in the file that starts this job is not arranged the way "
        "we expect, so there was no safe place to add our lines"),
    _REFUSED_WRITE_FAILED: (
        "we could not write to the file that starts this job, so we could not add "
        "the lines that record a skipped run"),
    _REFUSED_NOT_VERIFIED: (
        "the change we made to the file that starts this job did not read back the "
        "way we wrote it, so we put the file back as it was"),
    # SPLIT from the one above: that sentence claims the change "did not read back
    # the way we wrote it", which is a comparison. When the read-back RAISES there
    # is nothing to compare, so it was false on that route.
    _REFUSED_READBACK_FAILED: (
        "we could not read the file that starts this job back after changing it, so "
        "we could not check the change and put the file back as it was"),
    _REFUSED_CHANGE_NOT_CONFINED: (
        "the change we prepared for the file that starts this job would have "
        "altered more than our own added lines, so we did not make it"),
    _REFUSED_NEEDS_PERSON: (
        "we could not add the lines that record a skipped run, and putting the file "
        "back the way it was did not succeed either -- this one needs a person to "
        "look at the file itself before it is relied on again"),
    _REFUSED_UNREADABLE_PAUSE_RECORD: (
        "one of the pause records could not be read, so we could not tell which job "
        "it belongs to or add anything for it"),
    # SPLIT: a record that was READ perfectly and then would not parse was reported
    # as one that "could not be read". Read and understood are different facts, and
    # only the second one failed here.
    _REFUSED_UNPARSEABLE_PAUSE_RECORD: (
        "one of the pause records was read but its contents could not be made sense "
        "of, so we could not tell which job it belongs to or add anything for it"),
    # SPLIT: a record that reads and parses perfectly but holds the wrong kind of
    # value was reported as one that "could not be read".
    _REFUSED_PAUSE_RECORD_WRONG_SHAPE: (
        "one of the pause records was readable but does not hold the kind of "
        "contents we expect, so we could not tell which job it belongs to or add "
        "anything for it"),
    _REFUSED_ID_DISAGREEMENT: (
        "one of the pause records names a different job than its own filename does, "
        "and we did not choose between the two"),
    # SPLIT: a record with NO job name in it was reported as one that "names a
    # different job". Absent and different are not the same fact -- the distinction
    # this pass enforces everywhere else.
    _REFUSED_ID_ABSENT: (
        "one of the pause records does not say which job it belongs to, so we could "
        "not add anything for it"),
    # SPLIT again: a record that DOES say which job it belongs to, but says it with
    # something no job could be called, was also reported as naming a different job.
    # Empty and wrong are not the same fact either.
    _REFUSED_ID_NOT_A_NAME: (
        "one of the pause records does not name a job in a form we can use -- what it "
        "holds is blank, or is not a name at all -- so we could not add anything "
        "for it"),
    # THE ONLY SENTENCE HERE WITH A DETAIL SLOT, and it earns one: the route out of this
    # refusal is a person reading the files, which nobody can do without knowing which
    # ones. The two paths are data the refusal already holds -- see ``_refusal_record``.
    _REFUSED_WRAPPER_NOT_ESTABLISHED: (
        "more than one of your files that start a job carries a safety block for this "
        "same job ({detail}), so we could not tell which one is the one being stopped, "
        "and we changed neither"),
    _REFUSED_CANNOT_RECORD_ID: (
        "this job's name cannot be used for a record file, so there is nowhere to "
        "write down a skipped run for it"),
    # "so the file was left as it was" is precisely what an UNKNOWN failure cannot
    # establish -- this handler catches anything the guarded paths inside did not
    # anticipate, so by construction nobody knows where it stopped. If it cannot
    # establish what happened to the file, it must not say what happened to the file.
    #
    # THE DIAGNOSTIC `reason` AT THAT SITE SAYS THE SAME THING. It used to end "it
    # keeps the guard it had and will not report being stopped", which asserted the
    # state this note refuses to assert -- the two channels contradicting each other
    # about one event, with the declared fact siding against the diagnostic.
    _REFUSED_UNEXPECTED: (
        "something unexpected went wrong while working on the file that starts this "
        "job, and we cannot tell from here what state that left it in -- ask your "
        "assistant to look at that file itself"),
    _REFUSED_PASS_NOT_RUN: (
        "we could not look at your paused scheduled jobs at all this time, so none "
        "of them can report a skipped run and we cannot say which are affected"),
}


def _refusal_record(mechanism_id: str, entrypoint_relpath: Any, outcome: str,
                    reason: str, detail: str = "") -> Dict[str, Any]:
    """One refused wrapper: the diagnostic reason, and the plain sentence an operator
    reads.

    ``reason`` stays exactly as the refusing site wrote it -- it is what a log or a
    test wants, and it carries exception text and internal comparisons that must not
    reach a notice promising plain language. ``operator_note`` is the operator's half.

    ``detail`` IS DATA, NOT PROSE, and it exists because one refusal needed the operator
    to know WHICH files conflict. A sentence in ``_REFUSAL_OPERATOR_NOTES`` may carry a
    ``{detail}`` slot; the refusing site supplies only the value. That keeps ONE sentence
    per cause in the table (a site that composed its own would be a second spelling) and
    ONE rendering path for both surfaces, which already read ``operator_note``. When a
    site mints such a label with nothing to fill the slot, the slot and its parentheses
    are removed rather than left dangling.

    There is deliberately NO third field about whether the wrapper is still stopped.
    See this section's header: three attempts at one established themselves as
    unsupportable by the only evidence available here.
    """
    note = _REFUSAL_OPERATOR_NOTES.get(outcome, _REFUSAL_OPERATOR_NOTES[_REFUSED])
    if "{detail}" in note:
        note = (note.format(detail=detail) if detail
                else note.replace(" ({detail})", ""))
    return {
        "mechanism_id": mechanism_id,
        "entrypoint_relpath": (entrypoint_relpath
                               if isinstance(entrypoint_relpath, str) else None),
        "outcome": outcome,
        "reason": reason,
        "operator_note": note,
    }


def _insert_tripwire_into_existing_guard(
    operator_project_dir: Path,
    entrypoint_relpath: str,
    mechanism_id: str,
) -> Tuple[str, str]:
    """Insert the tripwire into ``entrypoint_relpath``'s ALREADY-PRESENT guard.

    Returns ``(outcome, reason)``. ``outcome`` is ``"upgraded"``,
    ``"already_current"``, ``"skipped"`` (there is no managed guard here to add it
    to), or one refusal label -- one per cause. NOT any member of
    ``_REFUSAL_OUTCOMES``: that tuple is the full set the DISPATCHER reports, and
    ELEVEN of its members are the caller's to mint (every pause-record class, the
    wrapper-not-established class, the cannot-record-id class, the unexpected backstop,
    the pass-not-run class and the bare fallback), none of which can come back from
    here. Every number in this paragraph is asserted by
    ``test_the_reachable_label_COUNT_in_the_docstring_is_pinned``, including this derived
    one -- it read "two", then "ANY member", then "ten", and the third staleness landed
    on the very commit that added a label while a pin asserting only the other two
    numbers stayed green. Measured: 14 are reachable,
    from four places -- this function's own seven checks, ``_refuse_unconfined_change``
    (one), ``_repair_stale_recorder_identity`` (two of its own, plus whatever it
    propagates from the other two), and ``_publish_guard_change`` (FOUR, not two: the
    three it chooses itself plus the ``_REFUSED_NEEDS_PERSON`` escalation
    ``_restore_after_failed_check`` substitutes when the restore also fails).
    ``_restore_wrapper`` returns none -- it answers only the restore question, because
    one label standing for two different established facts is what made that split
    necessary. The enumeration used to read ``"refused"`` alone, which was
    the contract the dispatcher's membership test has to stay in sync with; the
    membership test is now over that tuple and pinned by a test, so the two cannot
    drift apart silently.

    Every refusal leaves the wrapper byte-for-byte as it was, WITH ONE EXCEPTION
    named rather than glossed: ``_REFUSED_NEEDS_PERSON`` is precisely the case where
    a write happened and putting the original back ALSO failed, so the file is in a
    state nobody verified. That is why it is the one refusal whose sentence sends the
    operator to the file itself. Every other refusal path either wrote nothing or
    restored what was there.

    The bar for touching it at all is deliberately high, because the failure this is
    guarding against is silently un-pausing a writer:

      * exactly one guard block, its markers in order;
      * the guard must literally name THIS mechanism's pause marker, reconstructed
        from the same single helper every other guard-reference site uses. A guard
        naming something else is one whose pause semantics this cannot confirm;
      * the anchor line must appear exactly once inside the block;
      * and after construction, the candidate must differ from the original by
        NOTHING except the inserted lines -- checked over the entire file, so the
        payload, the marker check and the exit are all covered by one assertion
        rather than three hopeful ones;
      * and the published bytes are read back and compared, with a restore of the
        original if they disagree.
    """
    wrapper_path = Path(operator_project_dir) / entrypoint_relpath
    try:
        original = _read_wrapper_bytes_exact(wrapper_path)
    except FileNotFoundError:
        return "skipped", f"no wrapper file at {entrypoint_relpath}"
    except OSError as exc:
        return _REFUSED_UNREADABLE_WRAPPER, (
            f"the wrapper {entrypoint_relpath} could not be read "
                           f"({exc.strerror or exc!r})")
    except UnicodeDecodeError:
        return _REFUSED_NOT_TEXT, (
            f"the wrapper {entrypoint_relpath} is not text this can "
                           "read, so it is left untouched")
    if _GUARD_BEGIN not in original:
        return "skipped", f"{entrypoint_relpath} carries no managed pause guard"
    if original.count(_GUARD_BEGIN) != 1 or original.count(_GUARD_END) != 1:
        return _REFUSED_GUARD_NOT_ONE_BLOCK, (
            f"{entrypoint_relpath} does not carry exactly one complete managed "
            "pause guard block (begin/end counts "
            f"{original.count(_GUARD_BEGIN)}/{original.count(_GUARD_END)}); which "
            "part gates this mechanism cannot be established")
    begin = original.index(_GUARD_BEGIN)
    end = original.index(_GUARD_END)
    if end < begin:
        return _REFUSED_GUARD_MARKERS_OUT_OF_ORDER, (
            f"{entrypoint_relpath}'s guard markers are out of "
                           "order, so its block cannot be delimited")
    block = original[begin:end]

    recorder_lines = _guard_recorder_lines(mechanism_id, entrypoint_relpath)
    recorder_ref = (f"{_relative_prefix(entrypoint_relpath)}/"
                    f"{SUPPRESSED_INVOCATION_RECORDER_REL}")
    # ALREADY-CURRENT IS JUDGED ON THE DECLARED IDENTITY, NOT ON THE PATH.
    #
    # The recorder's path is mechanism-id-independent, so keying on it alone
    # short-circuits forever a guard whose recorder args name the WRONG id -- and
    # that is reachable, not hypothetical: `_rewrite_wrapper_guard_marker_id`
    # rewrites the embedded `.pause` reference when a bespoke writer's stem starts
    # colliding, and rewrites nothing else. The guard would then pause on the new
    # marker while the recorder kept passing the legacy id, the record would be
    # written under an id whose marker no longer exists, the health surface would
    # find no marker for it, and the all-clear would come back WHILE THE GUARD IS
    # STILL FIRING -- the exact green-over-a-stopped-wrapper this task exists to
    # remove, reintroduced by inferring identity from incidental structure.
    #
    # Requiring the block to carry the lines for THIS declared id makes a stale id
    # a repairable difference instead of an invisible one.
    # THE BAR FOR TOUCHING THE FILE AT ALL, AND IT GOES FIRST.
    #
    # This check used to sit BELOW the two branches beneath it, which meant the
    # identity-repair path wrote to a guard whose pause semantics this had just
    # declared it could not confirm -- and reported `upgraded`. Measured: a guard
    # naming `SOMETHING_ELSE.pause`, with recorder lines for a stale id, was
    # rewritten to declare the new id while still pausing on the foreign marker. The
    # write stayed contained (the post-condition held, the marker line and payload
    # were untouched), but it bypassed a refusal class this function's own docstring
    # and the sweep's disclosed-refusal list both enumerate -- so the code and its
    # freshly-corrected comment disagreed again, one round later. Ordering it first
    # is the whole fix, and it applies to every branch by construction rather than
    # by each branch remembering.
    marker_ref = _wrapper_guard_marker_ref(entrypoint_relpath, mechanism_id)
    if marker_ref not in block:
        return _REFUSED_FOREIGN_MARKER, (
            f"{entrypoint_relpath}'s guard does not name this mechanism's pause "
            "marker, so what it actually pauses on cannot be confirmed; it is left "
            "exactly as it is (a missing count is far cheaper than a writer that "
            "silently resumes)")

    if recorder_lines in block:
        return "already_current", ""
    if recorder_ref in block:
        return _repair_stale_recorder_identity(
            wrapper_path, original, begin, end, block, recorder_lines,
            entrypoint_relpath, mechanism_id)
    anchor = f"{_GUARD_PAUSED_ECHO_LINE}\n"
    if block.count(anchor) != 1:
        if f"{_GUARD_PAUSED_ECHO_LINE}\r\n" in block:
            # NAMED, not folded into the generic refusal below, because the generic
            # wording ("not where this expects it") would send someone looking at
            # the guard rather than at the line endings.
            #
            # Why this REFUSES rather than adapting: the lines it would insert use
            # backslash line continuations, and in a CRLF file a backslash escapes
            # the CR instead of continuing the line -- so an ending-aware insertion
            # would produce a guard that does not parse as intended, which is far
            # worse than no tripwire. A CRLF shell script is already hazardous on
            # this platform for the same underlying reason.
            return _REFUSED_LINE_ENDINGS, (
                f"{entrypoint_relpath} uses Windows-style line endings, and the "
                "record-keeping lines cannot be added to it safely (they rely on "
                "line continuations, which those endings break). It keeps the guard "
                "it had and will not report being stopped; converting the file to "
                "plain line endings would let it report")
        return _REFUSED_UNRECOGNISED_GUARD, (
            f"{entrypoint_relpath}'s guard does not carry its stopped-run message "
            "exactly once where this expects it, so there is no safe place to "
            "anchor the insertion")

    candidate = original[:begin] + block.replace(anchor, anchor + recorder_lines) \
        + original[end:]
    problem = _tripwire_insertion_problem(
        original, candidate, entrypoint_relpath, mechanism_id)
    if problem:
        return _refuse_unconfined_change(problem)

    return _publish_guard_change(wrapper_path, original, candidate,
                                 entrypoint_relpath, "upgraded")


def _repair_stale_recorder_identity(
    wrapper_path: Path, original: str, begin: int, end: int, block: str,
    recorder_lines: str, entrypoint_relpath: str, mechanism_id: str,
) -> Tuple[str, str]:
    """Bring an already-present tripwire's DECLARED IDENTITY up to date.

    Reached only when the guard carries the recorder's path but not the lines for
    this mechanism's declared id -- i.e. the id went stale, which
    ``_rewrite_wrapper_guard_marker_id`` can cause and does not itself fix.

    The replaced region is delimited by the guard's own two fixed lines (the
    stopped-run message and the exit), so the marker the ``-e`` test looks at --
    which lives ABOVE the message -- is outside it and cannot be touched. The same
    whole-file post-condition the insertion path uses then verifies that, over the
    entire file, before anything is published.
    """
    anchor = f"{_GUARD_PAUSED_ECHO_LINE}\n"
    exit_line = f"{_GUARD_EXIT_LINE}\n"
    if block.count(anchor) != 1 or block.count(exit_line) != 1:
        return _REFUSED_GUARD_REGION_NOT_DELIMITED, (
            # NOT "for a different mechanism". This route fires whenever the lines are
            # not the ones we would write now, which includes reformatted lines for
            # THIS mechanism -- whose they are is not established, and the operator
            # sentence for this label already says only that.
            f"{entrypoint_relpath}'s guard carries record-keeping lines that are not "
            "the ones we would write, and its own message and exit lines are not each "
            "present exactly once, so the region to replace cannot be delimited")
    start = block.index(anchor) + len(anchor)
    stop = block.index(exit_line)
    if stop < start:
        return _REFUSED_GUARD_EXIT_BEFORE_MESSAGE, (
            f"{entrypoint_relpath}'s guard has its exit before its stopped-run "
            "message, so the region to replace cannot be delimited")
    stale_region = block[start:stop]
    candidate = (original[:begin] + block[:start] + recorder_lines + block[stop:]
                 + original[end:])
    problem = _tripwire_insertion_problem(
        original, candidate, entrypoint_relpath, mechanism_id,
        replaced_text=stale_region)
    if problem:
        return _refuse_unconfined_change(problem)
    return _publish_guard_change(wrapper_path, original, candidate,
                                 entrypoint_relpath, "upgraded")


def _publish_guard_change(wrapper_path: Path, original: str, candidate: str,
                          entrypoint_relpath: str,
                          success: str) -> Tuple[str, str]:
    """Write ``candidate``, verify it read back, and restore ``original`` if it did
    not. ONE implementation for both the insertion and the identity repair.

    EVERY write here is inside a handler, including the restores. A read-only
    wrapper directory, an immutable wrapper, a read-only mount or ENOSPC is an
    ORDINARY filesystem condition, and this pass runs unconditionally on every
    reconcile ahead of the impact notice and both durable blocking post-conditions
    -- so an escaping OSError would turn an upgrade into a raw traceback for a
    non-technical operator, with pauses already applied, no notice written, and a
    previously-recorded blocking entry left permanently uncleared. The tripwire is
    an observability improvement; it has no business being able to take down the
    upgrade around it.

    Nothing here can un-pause a writer: the write is temp-file + atomic replace, so
    a failure leaves the guard byte-for-byte intact.
    """
    try:
        _atomic_write(wrapper_path, candidate)
    except OSError as exc:
        return _REFUSED_WRITE_FAILED, (
            f"{entrypoint_relpath} could not be written ({exc.strerror or exc!r}), "
            "so it keeps the guard it had and will not report being stopped")
    try:
        published = _read_wrapper_bytes_exact(wrapper_path)
    except (OSError, UnicodeDecodeError) as exc:
        # A read that RAISED establishes a different fact from a read that came back
        # different: there is nothing to compare. One label said the change "did not
        # read back the way we wrote it" for both.
        return _restore_after_failed_check(
            wrapper_path, original, _REFUSED_READBACK_FAILED,
            f"{entrypoint_relpath} could not be read back after the change "
            f"({exc!r})")
    if published != candidate:
        return _restore_after_failed_check(
            wrapper_path, original, _REFUSED_NOT_VERIFIED,
            f"{entrypoint_relpath} did not read back as written")
    return success, ""


def _refuse_unconfined_change(problem: str) -> Tuple[str, str]:
    """The whole-file post-condition rejected the prepared change.

    ONE return site for what were two identical ones (the insertion path and the
    identity-repair path), so this label cannot come to mean two things. The
    established fact is the same at both: nothing was written, and the reason is the
    post-condition's own.
    """
    return _REFUSED_CHANGE_NOT_CONFINED, problem


def _restore_after_failed_check(wrapper_path: Path, original: str,
                                checked_label: str, why: str) -> Tuple[str, str]:
    """Put ``original`` back after a failed verification, and report which fact holds.

    ``checked_label`` is the label for WHICH check failed -- passed in, because the
    caller is the only thing that knows, and folding both callers onto one label made
    that label false for one of them. The restore only decides whether the outcome
    ESCALATES: if the file could not be put back, no statement about the change is the
    important one any more, and the escalation replaces it.
    """
    restored, reason = _restore_wrapper(wrapper_path, original, why)
    return (checked_label if restored else _REFUSED_NEEDS_PERSON), reason


def _restore_wrapper(wrapper_path: Path, original: str,
                     why: str) -> Tuple[bool, str]:
    """Put ``original`` back after a failed verification.

    Returns ``(restored, reason)``. It answers ONLY the restore question and no
    longer picks a refusal label: the label depends on which check failed, which is
    the caller's knowledge, and returning one from here is what made a single label
    stand for two different established facts.

    The restore is itself a write and can itself fail. Reporting "the original has
    been restored" unconditionally -- as this once did -- would be a claim about a
    write whose outcome was never checked, on the one path where the wrapper is in a
    state nobody verified.
    """
    try:
        _atomic_write(wrapper_path, original)
    except OSError as exc:
        return (False,
                f"{why}, and putting the original back also failed "
                f"({exc.strerror or exc!r}) -- this wrapper needs a person to look "
                "at it before it is relied on again")
    return True, f"{why}; the original has been restored"


def _tripwire_insertion_problem(original: str, candidate: str,
                                entrypoint_relpath: str,
                                mechanism_id: str,
                                *, replaced_text: str = "") -> Optional[str]:
    """``None`` when ``candidate`` is ``original`` with ``replaced_text`` swapped for
    the tripwire and nothing else changed; a plain-language reason otherwise.

    ``replaced_text`` defaults to ``""`` (a pure insertion). The identity-repair path
    passes the stale region it is replacing, so BOTH guard changes are verified by
    this one post-condition rather than by two that could diverge.

    The first check is the strong one and subsumes the rest: swapping the tripwire
    back for what it replaced must reproduce the original EXACTLY. That is what
    establishes that the operator's payload, the guard's comments and -- critically
    -- the marker the ``-e`` test looks at are untouched, rather than three separate
    checks each of which could be the one that was forgotten. The three that follow
    are stated anyway because they are the properties a reader needs to see
    asserted, and because a future change to the construction above would break
    them first.
    """
    recorder_lines = _guard_recorder_lines(mechanism_id, entrypoint_relpath)
    if candidate.replace(recorder_lines, replaced_text, 1) != original:
        return (f"the change to {entrypoint_relpath} was not confined to the "
                "record-keeping lines, so it is not being made")
    if candidate.count(_GUARD_BEGIN) != 1 or candidate.count(_GUARD_END) != 1:
        return (f"the result for {entrypoint_relpath} would not carry exactly one "
                "managed pause guard block")
    marker_ref = _wrapper_guard_marker_ref(entrypoint_relpath, mechanism_id)
    if candidate.count(marker_ref) != original.count(marker_ref):
        return (f"the result for {entrypoint_relpath} would not check the same "
                "pause marker")
    new_block = candidate[candidate.index(_GUARD_BEGIN):
                          candidate.index(_GUARD_END)]
    exit_line = f"{_GUARD_EXIT_LINE}\n"
    if recorder_lines not in new_block or exit_line not in new_block:
        return (f"the result for {entrypoint_relpath} would not carry both the "
                "record-keeping lines and the unconditional exit inside the guard")
    if new_block.index(recorder_lines) > new_block.index(exit_line):
        return (f"the result for {entrypoint_relpath} would place the "
                "record-keeping lines after the exit, where they can never run")
    return None


def _recordable_mechanism_id_refusal(build_repo_root: Path,
                                     mechanism_id: str) -> Optional[str]:
    """Why ``mechanism_id`` could never keep a record, or ``None``.

    Asks the recorder module's OWN rule (``mechanism_id_refusal``) through this
    module's existing sanctioned channel for its trusted, stdlib-only operate-time
    modules (``_external_write_module``, the same one used for
    ``capability_identity`` and ``lifecycle_state``) -- so this module carries no
    copy of the rule. A build-side copy that disagreed with the recorder is precisely
    how "the tripwire is installed" and "the tripwire can record" came apart in the
    first place.

    WHAT THAT ESTABLISHES, EXACTLY -- because the obvious stronger claim is false in
    two different ways:

      * It asks the copy of the recorder in the tree this TOOLKIT runs from, which is
        the copy this same upgrade delivers and whose lines the guard is about to
        embed. It is NOT the copy already sitting in the operator's project, which
        during a reconcile can be from an older version. So the guarantee is "the rule
        asked here is the rule this upgrade ships", never "the rule the operator's
        current on-disk recorder enforces".
      * ``_external_write_module`` resolves through ``importlib.import_module``, so
        once anything in the process has imported the recorder the module comes from
        the import cache and ``build_repo_root`` no longer decides which file
        answers. In the real flow that first import IS this channel, from this root,
        so the answer is the shipped rule -- but the argument is not a per-call
        guarantee, and a test that pointed it at a bogus root passed for that reason
        rather than for the one it claimed.

    The earlier phrasing here -- "cannot drift from the program that enforces it" --
    claimed both of those away, and was wrong on both counts.

    NO SILENT PASS. A build root is required, and a failure to resolve or ask the
    rule REFUSES rather than shrugging -- silence must not mean "fine" on a check
    whose absence is the defect it exists to prevent. The refusal is a plain reason
    the caller surfaces, not an exception, so one unresolvable module cannot abort
    the upgrade (see ``upgrade_paused_entrypoint_guards``' own containment note).
    """
    try:
        module = _external_write_module(Path(build_repo_root), "suppressed_invocation")
        refusal = module.mechanism_id_refusal(mechanism_id)
    except Exception as exc:  # noqa: BLE001 -- becomes a refusal, never an escape.
        return ("whether a record can be kept for it could not be established "
                f"({exc!r}), and it is not assumed that one can")
    if isinstance(refusal, str) and refusal:
        return refusal
    if refusal is None:
        return None
    return (f"the check on whether a record can be kept answered {refusal!r}, which "
            "is neither a reason nor a clean result, so it is not treated as one")


def upgrade_paused_entrypoint_guards(
    operator_project_dir: Path,
    build_repo_root: Path,
) -> Dict[str, Any]:
    """Bring the tripwire to every DECLARED paused mechanism's wrapper whose guard
    shape can be positively confirmed -- and refuse, visibly, on any that cannot.

    Stated that way rather than as "every wrapper" because the second is not what
    this does. A refused wrapper stays paused and stays SILENT -- it will not report
    being stopped -- and that is the right side to fail on, because the alternative
    is editing a guard whose pause semantics are not understood. The full refusal
    set, so the residual is disclosed rather than discovered:

      * two guard blocks in one wrapper (which one gates this mechanism is
        unestablished);
      * a guard that does not name this mechanism's reconstructed pause marker;
      * a pause record whose declared ``mechanism_id`` disagrees with its filename,
        is missing, is not a usable name, or that cannot be read or parsed -- four
        distinct facts, four labels, because only the first is repaired by choosing
        between two names;
      * a wrapper that is not readable, or not UTF-8;
      * **a wrapper with Windows-style (CRLF) line endings.** The inserted lines use
        backslash continuations, which a CR before the newline breaks, so an
        ending-aware insertion would emit a guard that does not parse as intended.
        Refused and named as such rather than adapted.
      * a wrapper whose write, read-back or restore fails for any filesystem reason.
      * **a record that names no wrapper while MORE THAN ONE guarded file claims this
        mechanism's pause marker** (``_REFUSED_WRAPPER_NOT_ESTABLISHED``) -- which one
        gates it is unestablished, so neither is written to. The route to an answer is
        the one every refusal in this list shares and the notice's own section states:
        a person reads the files.

    ONE MORE THING IT DOES, disclosed because it changes the shape of an operator's
    own file: if the wrapper is a SYMLINK, the atomic replace makes it a regular
    file at that path, with the link's target left untouched. The mode is preserved,
    so it stays executable and still paused. Measured: this happens AT MOST ONCE per
    wrapper -- the pass that installs the tripwire -- because every later reconcile
    finds the lines already present and performs no write at all (verified by
    unchanged mtime across three further passes). A stale declared id is the only
    other thing that writes again.

    This is the reach mechanism, and it reaches TWO populations rather than one:

      * every wrapper a pause record NAMES -- deliberately driven by the records
        rather than by the mechanisms flagged in this pass, because a writer that was
        paused and has since been deleted, renamed or quarantined is never re-flagged
        by the scanner, so the per-mechanism loop never reaches it while its wrapper is
        still on disk, still guard-paused, and still the thing a schedule invokes;
      * every ``.sh`` file whose GUARD claims a declared mechanism's pause marker, found
        by ``_discover_guarded_wrappers`` (``.sh`` because that is what the pause writer
        produces -- said here too, because "every wrapper" is the overclaim this
        paragraph's own sibling had just been corrected for) and joined by
        ``_guarded_wrapper_for_declared_id``.
        **This half exists because the first one reaches nothing on real operator data:**
        the records there declare ``entrypoint_relpath: null`` (they are
        ``paused_live_write`` records, which gate an op_kind rather than a file) while a
        wrapper carrying a live guard for the same mechanism sits on disk with no
        recorder lines. Measured on a copy of a real project — that is precisely the
        estate's shape, and the earlier sentence claiming otherwise was written from a
        fixture.

    Returns ``{"upgraded": [ids], "already_current": [ids],
    "refused": [{"mechanism_id", "reason"}], "scan_error": None or reason}``.

    IDENTITY IS THE DECLARED VALUE. A filename is a candidate id; the record's own
    ``mechanism_id`` is the identity, and a disagreement between the two is
    reported rather than resolved by picking one -- keying on the filename would let
    a renamed record point this at another mechanism's wrapper.

    ABSENT IS NOT INACCESSIBLE. A project that has never paused anything has no
    marker directory, which is the overwhelmingly common case including every fresh
    build: it reports nothing. A directory that exists and cannot be read sets
    ``scan_error`` -- nothing can be established about it. ``os.stat``, not
    ``isdir``, because ``isdir`` answers False for both.

    ``build_repo_root`` IS REQUIRED, with no default. It is what the recorder's own
    id rule is asked through, and a default of ``None`` used to SKIP that check
    silently -- a pass-by-default on a check whose absence is exactly the defect it
    exists to prevent. Silence has to refuse here, so there is no value of this
    argument that means "do not check".

    BOUNDED, AND THAT IS ABOUT ESCAPING FAILURES, NOT JUST ABOUT INPUTS. Its input
    set is one directory's own ``.json`` files. But an input bound alone does not
    bound the DAMAGE: this function is called unconditionally on every reconcile,
    ahead of the impact notice and both durable blocking post-conditions, so an
    exception escaping it would abort the upgrade around it -- pauses applied, no
    notice written, a previously-recorded blocking entry left uncleared, and a raw
    traceback in front of a non-technical operator. An ordinary read-only wrapper
    directory or ENOSPC is enough to cause that. So NOTHING escapes: no failure
    reachable per mechanism, expected or not, leaves this function as an exception --
    each becomes a ``refused`` entry, and the caller renders those into the notice.

    WHAT IT MAY COST, stated without rounding down. Usually a tripwire and nothing
    else. The one exception is the double-failure branch reached through
    ``_restore_after_failed_check`` (a verification failure whose restore ALSO
    fails), which can leave a wrapper in a
    state its own reported reason says needs a person to look at before it is relied
    on again -- still paused, since the guard write is atomic, but not a state to
    describe as "only a tripwire".

    (The docstring here previously claimed the input bound "keeps a fail-closed
    answer from being able to affect anything else." That was false as written --
    the wrapper writes were outside every handler -- and it is the reason this
    paragraph now names the containment it actually has.)
    """
    root = Path(operator_project_dir)
    report: Dict[str, Any] = {"upgraded": [], "already_current": [],
                              "refused": [], "scan_error": None}
    directory = root / PAUSED_MECHANISMS_DIR_REL
    try:
        mode = os.stat(str(directory)).st_mode
    except FileNotFoundError:
        return report
    except OSError as exc:
        report["scan_error"] = (
            f"the record of paused mechanisms at {PAUSED_MECHANISMS_DIR_REL} could "
            f"not be examined ({exc.strerror or exc!r}), so it is not possible to "
            "tell which paused entrypoints can report being stopped")
        return report
    if not stat.S_ISDIR(mode):
        report["scan_error"] = (
            f"{PAUSED_MECHANISMS_DIR_REL} is where the record of paused mechanisms "
            "belongs, but it is not a folder")
        return report
    try:
        names = sorted(os.listdir(str(directory)))
    except OSError as exc:
        report["scan_error"] = (
            f"the record of paused mechanisms at {PAUSED_MECHANISMS_DIR_REL} could "
            f"not be listed ({exc.strerror or exc!r}), so it is not possible to "
            "tell which paused entrypoints can report being stopped")
        return report

    # ONE discovery pass for the whole sweep, not one per record: the population of
    # guarded wrappers does not change while this loop runs, and the pass has to stay
    # cheap enough to run on every reconcile (measured on a real project: 19 `.sh`
    # files read, 3 ms).
    guarded_wrappers = _discover_guarded_wrappers(root)

    for name in names:
        if not name.endswith(".json"):
            continue
        candidate_id = name[: -len(".json")]
        path = directory / name
        try:
            raw_state = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_UNREADABLE_PAUSE_RECORD,
                f"the pause record {name} could not be read ({exc!r}), so the "
                "mechanism it belongs to cannot be established"))
            continue
        try:
            state = json.loads(raw_state)
        except ValueError as exc:
            # READ fine, would not PARSE. Reported as "could not be read" until this
            # split, which is a different fact about a different failure.
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_UNPARSEABLE_PAUSE_RECORD,
                f"the pause record {name} was read but could not be parsed "
                f"({exc!r}), so the mechanism it belongs to cannot be "
                "established"))
            continue
        if not isinstance(state, dict):
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_PAUSE_RECORD_WRONG_SHAPE,
                f"the pause record {name} parsed but is a "
                f"{type(state).__name__}, not a record"))
            continue
        declared = state.get("mechanism_id")
        if declared is None:
            # ABSENT, not different. Reported as "names a different job" until this
            # split -- the same absent-vs-other distinction this pass enforces for a
            # missing file, a missing marker and a missing declaration.
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_ID_ABSENT,
                f"the pause record {name} carries no mechanism_id at all, so the "
                "mechanism it belongs to cannot be established"))
            continue
        if not (isinstance(declared, str) and declared.strip()):
            # DECLARED, AND UNUSABLE -- a third fact, and the split above only got two
            # of them. Keying the absent branch on `is None` left `""`, whitespace and
            # every non-string JSON value falling through to the disagreement branch,
            # where each was reported as naming a DIFFERENT job than its own filename.
            # Measured on all of them. The shape of this test is the one the
            # `entrypoint_relpath` check one branch below already used.
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_ID_NOT_A_NAME,
                f"the pause record {name} declares mechanism_id {declared!r}, which is "
                "not a usable name, so the mechanism it belongs to cannot be "
                "established"))
            continue
        if declared != candidate_id:
            report["refused"].append(_refusal_record(
                candidate_id, None, _REFUSED_ID_DISAGREEMENT,
                f"the pause record {name} declares mechanism_id "
                f"{declared!r}; the two disagree and this does not "
                "choose between them"))
            continue
        entrypoint = state.get("entrypoint_relpath")
        if not (isinstance(entrypoint, str) and entrypoint.strip()):
            # A `paused_live_write` record names no wrapper: it gates an op_kind at
            # the write gate rather than a file. THE PREMISE THAT USED TO FOLLOW --
            # "so there is no guard to carry a tripwire either" -- IS FALSE ON REAL
            # DATA, and it cost this mechanism its whole reach. Measured on a copy of
            # a real operator project: BOTH pause records are that shape with a null
            # entrypoint, and a wrapper carrying a live entrypoint guard for the same
            # mechanism_id is on disk with no record-keeping lines at all. The guard
            # that silently stopped nine scheduled runs was invisible to the pass
            # built to find it.
            #
            # So the wrapper is looked for instead of being taken from the record, and
            # joined on the marker the guard itself names (never on its path). If no
            # guarded wrapper claims this mechanism's marker, there is genuinely
            # nothing here and that sentence is true again.
            entrypoint, claimants = _guarded_wrapper_for_declared_id(
                root, guarded_wrappers, declared)
            if len(claimants) > 1:
                report["refused"].append(_refusal_record(
                    declared, None, _REFUSED_WRAPPER_NOT_ESTABLISHED,
                    f"the pause record for {declared} names no wrapper, and "
                    f"{len(claimants)} files carrying a safety block claim this "
                    "mechanism's pause marker "
                    f"({', '.join(claimants)}), so which one gates it is not "
                    "established",
                    detail=_human_join(claimants)))
                continue
            if not entrypoint:
                continue
        # ASKED BEFORE ANYTHING IS CLAIMED. A mechanism id the recorder will refuse
        # cannot keep a record, so installing the lines and reporting `upgraded`
        # would assert reach this does not have -- and the recorder's own refusal
        # would land only in the scheduled job's log, which is the exact place this
        # whole task exists because nobody reads. Reported as `refused` with the
        # recorder's own reason, and `reconcile_upgrade` renders every refusal into
        # the impact notice.
        #
        # (This comment previously ended "so it is visible where the other refusals
        # are." Nothing surfaced any of them at the time -- the caller discarded the
        # report -- so the sentence asserted a visibility improvement the mechanism
        # did not deliver. It is true now because the rendering exists, not because
        # the wording was softened.)
        id_refusal = _recordable_mechanism_id_refusal(build_repo_root, declared)
        if id_refusal:
            report["refused"].append(_refusal_record(
                declared, entrypoint, _REFUSED_CANNOT_RECORD_ID,
                f"{entrypoint} was left as it is because a record could "
                f"not be kept for this mechanism: {id_refusal}"))
            continue
        try:
            outcome, reason = _insert_tripwire_into_existing_guard(
                root, entrypoint, declared)
        except Exception as exc:  # noqa: BLE001 -- reported, never allowed to escape.
            # The backstop for anything the handlers inside did not anticipate. It
            # exists because of WHERE this is called from, not because a specific
            # failure is expected: see this function's docstring. One wrapper's
            # unexpected failure must not take the upgrade, nor the other paused
            # wrappers' tripwires, with it.
            report["refused"].append(_refusal_record(
                declared, entrypoint, _REFUSED_UNEXPECTED,
                f"{entrypoint} could not be given the record-keeping "
                f"lines ({exc!r}); what state that left the file in is not "
                "established here"))
            continue
        if outcome == "upgraded":
            report["upgraded"].append(declared)
        elif outcome == "already_current":
            report["already_current"].append(declared)
        elif outcome in _REFUSAL_OUTCOMES:
            report["refused"].append(_refusal_record(
                declared, entrypoint, outcome, reason))
    return report


def _record_pause_entanglement(
    operator_project_dir: Path,
    mechanism_id: str,
    carries_read_outputs: Optional[bool],
    entangled_read_outputs: Sequence[str],
    separate_readonly_entrypoint: Optional[str] = None,
) -> bool:
    """Thread this pass's entangled-read-output determination onto the pause-state
    record, so the fired guard's recorder can name which read-only outputs this pass
    found reason to think went dark with the pause -- or record that it could not
    establish that either way. The upstream signal is textual, not semantic (see
    ``_detect_entangled_read_outputs``), and that bound travels with the labels
    rather than being narrowed here.

    It has to be threaded somewhere: the pause state
    ``_safe_pause_entrypoint`` writes carries no entangled labels, and
    ``_guard_block`` is not passed them either. The pause-state record is where it
    goes because entanglement is a property OF THE PAUSE -- what this pause
    darkened -- and because that record is the one file the fired guard can already
    be pointed at without any new path crossing the boundary. The new
    suppressed-invocation fact keeps its own schema and its own file; nothing here
    overloads the migration queue or a run envelope.

    ADDITIVE and idempotent: every field the record already carried survives, and a
    second call with the same determination performs no write. NEVER CREATES the
    record -- a mechanism that was not paused gets nothing fabricated for it, and a
    record that cannot be read or parsed is left exactly as it is (the pause itself
    is already in force; this is a label, and losing a label must never risk the
    record that holds the pause).

    Returns True iff the record was rewritten.
    """
    path = _pause_state_path(Path(operator_project_dir), mechanism_id)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if not isinstance(state, dict):
        return False
    desired: Dict[str, Any] = {
        "carries_read_outputs": carries_read_outputs,
        "separate_readonly_entrypoint": separate_readonly_entrypoint,
        "entangled_read_outputs": list(entangled_read_outputs or ()),
    }
    if all(key in state and state[key] == value
           for key, value in desired.items()):
        return False
    state.update(desired)
    try:
        _atomic_write(
            path,
            json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    except OSError:
        # A LABEL, on a record whose pause is already in force. An ordinary
        # filesystem failure here must cost the label and nothing else: this runs
        # inside the per-mechanism loop, ahead of the queue write, the impact notice
        # and both durable blocking post-conditions, so an escaping OSError would
        # abort the upgrade partway through over a naming detail.
        return False
    return True


def _safe_pause_entrypoint(
    operator_project_dir: Path,
    mechanism_id: str,
    writer_relpath: str,
    entrypoint_relpath: str,
    violations: List[Any],
    from_version: str,
    to_version: str,
) -> None:
    """Idempotently gate ``entrypoint_relpath`` so invoking it prints
    ``paused pending migration`` and exits, WITHOUT ever touching
    ``writer_relpath`` (the flagged operator file itself)."""
    operator_project_dir = Path(operator_project_dir)
    wrapper_path = operator_project_dir / entrypoint_relpath
    original = wrapper_path.read_text(encoding="utf-8")

    if _GUARD_BEGIN not in original:
        prefix = _relative_prefix(entrypoint_relpath)
        marker_from_wrapper = f"{prefix}/{PAUSED_MECHANISMS_DIR_REL}/{mechanism_id}.pause"
        guard = _guard_block(mechanism_id, writer_relpath, marker_from_wrapper,
                             from_version, to_version, entrypoint_relpath)
        lines = original.splitlines(keepends=True)
        if lines and lines[0].startswith("#!"):
            new_content = lines[0] + guard + "".join(lines[1:])
        else:
            new_content = guard + original
        _atomic_write(wrapper_path, new_content)

    marker_path = _pause_marker_path(operator_project_dir, mechanism_id)

    state = {
        "mechanism_id": mechanism_id,
        "writer_relpath": writer_relpath,
        "entrypoint_relpath": entrypoint_relpath,
        "paused_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "reason": "external-write gate violation detected on upgrade",
        "violations": [
            {"path": writer_relpath, "line": getattr(v, "lineno", None),
             "kind": getattr(v, "kind", "")}
            for v in violations
        ],
        "credentials_preserved": True,
        "migration_status": "pending",
        "paused_content_sha256": _content_sha256(operator_project_dir, writer_relpath),
    }
    _pause_state_path(operator_project_dir, mechanism_id).parent.mkdir(
        parents=True, exist_ok=True)
    _atomic_write(
        _pause_state_path(operator_project_dir, mechanism_id),
        json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )

    # ★ SENTINEL SECOND. The enforcing ``.json`` record above is written FIRST because the two
    # halves of this marker have DIFFERENT readers: ``write_gate`` reads the record ONLY (the
    # string ``.pause`` occurs zero times in that module), while the inserted entrypoint guard's
    # own existence test reads the sentinel alone and the health surface answers "paused" on
    # either. So a crash between the two writes, in the other order, can leave the sentinel with
    # no record -- the capability REPORTS as switched off while the gate refuses nothing. Written
    # this way a crash leaves the enforcing record with no sentinel, which over-refuses, and the
    # next reconcile restores the sentinel.
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    if not marker_path.exists():
        marker_path.write_text("", encoding="utf-8")


# ===== Task E (Cut 1.5 / v0.19.0): ADVISORY owning-capability link -- UX ONLY ===================
#
# Duplicated-by-value from ``_ext_write_state.derive_owning_capability`` (wizard/agents/lib/
# external_write/_ext_write_state.py) -- never imported: THIS module is build-side toolkit
# (ships via ``wizard self-update``), that module is the emitted runtime kernel copied into the
# operator's own project. Every shared algorithm crossing that boundary is duplicated-by-value,
# never imported, the same discipline this module already follows for
# ``MIGRATION_QUEUE_REL``/``PAUSED_MECHANISMS_DIR_REL``/etc. -- see this module's own imports
# and ``_ext_write_state.py``'s module docstring.
#
# Stamps ``owning_capability_id`` / ``ownership_status`` onto a bespoke-writer migration entry
# AT THE MOMENT IT IS QUEUED (``_append_migration_request``, immediately below) -- a purely
# advisory annotation a completion/acceptance view MAY use to enrich its plain-language message
# ("fix `<writer>` (part of `<capability>`)"). NEVER a safety input: Task A's project-wide,
# attribution-free block (the mere EXISTENCE of an open bespoke-writer entry) already covers
# safety regardless of whether this resolves an owner -- nothing in ``reconcile_upgrade`` or
# anywhere else in this module may ever let these two fields change a scan/pause/queue decision.
# See ``test_owning_capability_advisory.py``'s dedicated safety-independence assertions for the
# runtime-side proof of this same boundary.

def _owning_capability_known_modules(operator_project_dir: Path) -> Dict[str, Path]:
    """capability_id -> source file path, for every ``agents/capabilities/<capability_id>_
    capability.py`` on disk under ``operator_project_dir`` -- the known-capability universe this
    derivation matches a writer's evidence against. Fail-safe: an absent capabilities directory
    yields ``{}``, never a raise (this is advisory-only; it must never be able to abort
    anything)."""
    cap_dir = Path(operator_project_dir) / DEFAULT_CAPABILITIES_REL
    found: Dict[str, Path] = {}
    if not cap_dir.is_dir():
        return found
    suffix = f"{CAPABILITY_MODULE_SUFFIX}.py"
    for path in sorted(cap_dir.glob(f"*{suffix}")):
        if not path.is_file():
            continue
        cap_id = path.name[: -len(suffix)]
        if cap_id:
            found[cap_id] = path
    return found


def _owning_capability_module_literal(source_text: str, target_name: str) -> Optional[str]:
    """Statically extract a module-level ``<target_name> = "<literal>"`` string assignment via
    AST parse only -- NEVER imported/executed. Generalizes ``_extract_op_kind_literal`` (same
    discipline) to any single target name, so this one helper covers both ``OP_KIND`` and
    ``ENVELOPE_CAPABILITY_ID`` evidence below. MODULE-LEVEL ONLY (``tree.body``, not
    ``ast.walk``). Returns ``None`` when the source does not parse, cannot be read, or carries
    no such literal -- fail-closed/empty-safe (toward "no evidence"), never guesses."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        if isinstance(target, ast.Name) and target.id == target_name:
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
    return None


def _owning_capability_imports_module(source_text: str, module_stem: str) -> bool:
    """True iff ``source_text`` contains an import naming ``module_stem`` (a capability's
    module stem, e.g. ``google_sheets_capability``) -- ``import <module_stem>``, a dotted
    ``import a.b.<module_stem>``, ``from a.b import <module_stem>``, or ``from <module_stem>
    import x`` / ``from a.b.<module_stem> import x``. AST parse only, NEVER imported/executed.
    Walks the WHOLE tree (``ast.walk``), unlike the module-level-only literal extractor above --
    an import can legitimately appear anywhere a writer chooses to place it. Returns ``False`` on
    any parse failure -- fail-closed toward "no evidence", never guesses."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == module_stem or alias.name.endswith("." + module_stem):
                    return True
        elif isinstance(node, ast.ImportFrom):
            if node.module and (
                node.module == module_stem or node.module.endswith("." + module_stem)
            ):
                return True
            for alias in node.names:
                if alias.name == module_stem:
                    return True
    return False


def _derive_owning_capability_at_reconcile(
    operator_project_dir: Path, writer_relpath: str,
) -> Tuple[Optional[str], str]:
    """ADVISORY-ONLY ranked-evidence derivation, called once at migration-queue-write time by
    ``_append_migration_request`` (never re-derived later by this module -- a completion/
    acceptance view on the RUNTIME side may re-derive fresh via ``_ext_write_state.derive_
    owning_capability`` instead of trusting this stamp; see that function's own docstring for
    the full ranked-evidence contract this mirrors: STRONG-only evidence -- the writer imports
    ``<id>_capability``, OR carries a literal ``ENVELOPE_CAPABILITY_ID`` matching a known
    capability id, OR shares its ``OP_KIND`` with EXACTLY ONE known capability; WEAK stem/path
    similarity is NEVER authority).

    Returns ``(owning_capability_id_or_None, "resolved" | "ambiguous" | "unresolved")``. NEVER a
    safety input and never raises: any read/parse failure, a missing writer file, or an absent/
    empty capabilities directory simply contributes no evidence rather than aborting."""
    try:
        writer_source = (Path(operator_project_dir) / writer_relpath).read_text(encoding="utf-8")
    except OSError:
        return None, "unresolved"

    known = _owning_capability_known_modules(operator_project_dir)
    if not known:
        return None, "unresolved"

    candidates: set = set()

    # Signal 1: the writer imports `<id>_capability` for some known capability id.
    for cap_id in known:
        if _owning_capability_imports_module(
            writer_source, f"{cap_id}{CAPABILITY_MODULE_SUFFIX}"
        ):
            candidates.add(cap_id)

    # Signal 2: the writer carries a literal ENVELOPE_CAPABILITY_ID == <canonical id>.
    envelope_literal = _owning_capability_module_literal(writer_source, "ENVELOPE_CAPABILITY_ID")
    if envelope_literal is not None and envelope_literal in known:
        candidates.add(envelope_literal)

    # Signal 3: the writer's own OP_KIND literal is shared with EXACTLY ONE known capability.
    writer_op_kind = _owning_capability_module_literal(writer_source, "OP_KIND")
    if writer_op_kind is not None:
        sharing: List[str] = []
        for cap_id, cap_path in known.items():
            try:
                cap_source = cap_path.read_text(encoding="utf-8")
            except OSError:
                continue
            if _owning_capability_module_literal(cap_source, "OP_KIND") == writer_op_kind:
                sharing.append(cap_id)
        if len(sharing) == 1:
            candidates.add(sharing[0])

    if len(candidates) == 1:
        return next(iter(candidates)), "resolved"
    if len(candidates) >= 2:
        return None, "ambiguous"
    return None, "unresolved"


# ===== 3. GUIDE MIGRATION ========================================================

def _append_migration_request(
    operator_project_dir: Path,
    mechanism_id: str,
    writer_relpath: str,
    entrypoint_relpath: Optional[str],
    violations: List[Any],
    from_version: str,
    to_version: str,
) -> Path:
    """Land (or refresh) a durable, disk-first migration request in the pending-
    migrations queue that ``wizard/skills/rebuild-paused-capability.md`` reads
    and drives (Task B4, F-77) — this is the hand-off to the dedicated
    rebuild flow: approval-gated migration, never an automatic silent
    rewrite. ``add-capability.md`` no longer absorbs this queue; its scope is
    a genuinely new capability only.

    Idempotent: re-running an upgrade (or a later reconcile pass) for the same
    mechanism_id REPLACES its existing entry rather than duplicating it.

    Dedupes on ``(mechanism_id, kind)``, not ``mechanism_id``
    alone -- matching every sibling recorder in this module. ``mechanism_id``
    alone was safe only by the accident of call ordering (nothing else writing
    to this queue currently reuses this exact mechanism_id with a different
    kind for the SAME entry-writing pass); a future reorder, or a mechanism_id
    that happens to collide with another kind's id, would otherwise silently
    replace -- and drop -- an unrelated queued violation.
    """
    kind = "external_write_gate_violation"
    path = Path(operator_project_dir) / MIGRATION_QUEUE_REL
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (json.JSONDecodeError, OSError):
        existing = []
    existing = [
        e for e in existing
        if not (isinstance(e, dict) and e.get("mechanism_id") == mechanism_id
                # `e.get("kind") is None` covers an entry of this SAME family
                # written before this field existed (every other kind this
                # module writes has always carried a "kind" -- a None here can
                # only be this recorder's own pre-fix shape), so an upgrading
                # project's stale un-kinded entry is replaced rather than left
                # behind as a duplicate alongside the newly-kinded one.
                and e.get("kind") in (kind, None))
    ]
    # (Cut 1.5 / v0.19.0, Task E -- ADVISORY ONLY, never a safety input) Best-effort
    # owning-capability attribution, computed once here at queue-write time. See
    # `_derive_owning_capability_at_reconcile`'s own docstring immediately above for the
    # ranked-evidence contract and the hard "never gates safety" boundary this stamp must
    # never be allowed to cross.
    owning_capability_id, ownership_status = _derive_owning_capability_at_reconcile(
        operator_project_dir, writer_relpath)
    existing.append({
        "mechanism_id": mechanism_id,
        "writer_relpath": writer_relpath,
        "entrypoint_relpath": entrypoint_relpath,
        "requested_at": _utcnow_iso(),
        "from_version": from_version,
        "to_version": to_version,
        "kind": kind,
        "reason": "flagged non-conformant with the external-write gate on upgrade",
        "violations": [
            {"path": writer_relpath, "line": getattr(v, "lineno", None),
             "kind": getattr(v, "kind", "")}
            for v in violations
        ],
        # (F-3B, anti-deadlock) scan.py's hash-bound migration quarantine keys
        # on this exact field to verify the paused file has not been edited
        # since pause-time -- see `_content_sha256`'s own docstring.
        "paused_content_sha256": _content_sha256(operator_project_dir, writer_relpath),
        "suggested_next_step": (
            "Use the rebuild-paused-capability flow to rebuild this mechanism's write "
            "path so it routes through a registered external-write adapter "
            "(run_operation), then let that flow carry it through proof and "
            "acceptance again."
        ),
        # (Cut 1.5 / v0.19.0, Task E) ADVISORY ONLY -- see the derivation's own docstring.
        # `owning_capability_id` is None unless `ownership_status == "resolved"`.
        "owning_capability_id": owning_capability_id,
        "ownership_status": ownership_status,
        "status": "pending",
    })
    _atomic_write(path, json.dumps(existing, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return path


# ===== 4. NOTICE (plain language) ================================================
#
# WHY THE NOTICE NEEDS A SECOND STATE AXIS
# -----------------------------------------
# ``MechanismReport.state`` answers "what did this upgrade DO to the file". It
# cannot answer "what would it TAKE to clear the file", and the notice needs
# BOTH: on a real project all seven affected files shared one ``state``
# (``broken_requires_migration``) and therefore one byte-identical sentence,
# including four test modules each told that its ability to make changes outside
# the project had been switched off and that it would be rebuilt, and one writer
# that a rebuild cannot fix at all.
#
# The second axis already exists, and it has exactly ONE home: the emitted
# kernel's ``_ext_write_state.classify_bespoke_writer_entry`` -- the same
# classifier the operator's own health surface reads. This module consults THAT
# classifier (via the sanctioned ``_external_write_module`` channel it already
# uses for ``lifecycle_state`` / ``capability_identity`` / ``evidence``, all
# trusted, stdlib-only kernel modules resolved from the toolkit's single
# canonical ``agents/lib/external_write/`` home) rather than re-deriving the
# rule. Re-deriving it would put a second copy of a safety-adjacent judgement on
# disk, and a PARTIAL copy is worse than none here: the "this is only a test
# file" determination requires three independent signals, all required, and a
# copy that dropped the third would hand the operator a false "no action needed"
# about a file the running system does invoke.
#
# The renderer itself stays a PURE function of its arguments -- no import, no
# filesystem. ``reconcile_upgrade`` does the one classification pass and stamps
# the answer onto each ``MechanismReport`` (see ``_writer_states_by_relpath``).

# Duplicated-by-value from the emitted classifier's own ``WriterState`` -- its
# values are already a serialization contract (they go into health/report JSON
# verbatim), and holding them here is what lets the renderer stay import-free.
# PINNED byte-identical AND exhaustive against the real class by
# ``test_impact_notice_kind_aware.WriterStateVocabularyPinTests``, so this second
# copy cannot drift and a newly-added state cannot land silently in the
# fall-through bucket.
_WRITER_STATE_BLOCKING_LIVE_ENABLE = "blocking_live_enable"
_WRITER_STATE_NEEDS_PERSON = "needs_person"
_WRITER_STATE_NON_LIVE = "non_live"
_WRITER_STATE_ACKNOWLEDGED_RISK = "acknowledged_risk"
_WRITER_STATE_RESOLVED = "resolved"

#: MOST-CAUTIOUS FIRST. Two open queue entries can name the same writer file; if
#: they classify differently, the EARLIER state here wins, so a second entry can
#: never talk the notice down from "someone has to deal with this" into "nothing
#: to do here". Also the exhaustive set the pin test checks against.
#:
#: SCOPE: this ordering picks between two states the classifier DID determine.
#: It is NOT the fallback for a state it could not determine -- that is
#: ``_writer_state_of``, which lands on ``blocking_live_enable`` (index 1) on
#: purpose, and says why.
_WRITER_STATE_NOTICE_PRECEDENCE: Tuple[str, ...] = (
    _WRITER_STATE_NEEDS_PERSON,
    _WRITER_STATE_BLOCKING_LIVE_ENABLE,
    _WRITER_STATE_ACKNOWLEDGED_RISK,
    _WRITER_STATE_NON_LIVE,
    _WRITER_STATE_RESOLVED,
)

#: The states the notice has dedicated wording for. Anything else -- unset, or a
#: state added to the classifier after this renderer was written -- falls back to
#: ``_WRITER_STATE_BLOCKING_LIVE_ENABLE``'s demand-action wording, which is the
#: fail-closed direction (today's behavior, never a new reassurance).
_WRITER_STATES_WITH_OWN_WORDING: Tuple[str, ...] = (
    _WRITER_STATE_NON_LIVE,
    _WRITER_STATE_NEEDS_PERSON,
    _WRITER_STATE_ACKNOWLEDGED_RISK,
)


def _writer_states_by_relpath(
    operator_project_dir: Path, build_repo_root: Path,
) -> Dict[str, str]:
    """``writer_relpath -> WriterState`` for every OPEN bespoke-writer entry in
    the operator project's pending-migrations queue, via the ONE canonical
    classifier (``_ext_write_state.bespoke_writer_state_report``).

    Called by ``reconcile_upgrade`` AFTER its per-mechanism loop has queued every
    entry (``_append_migration_request``) and BEFORE it renders the notice, so
    the classifier sees this pass's own entries. That ordering is load-bearing
    and is guarded by a test.

    FAIL-SAFE, NEVER FAIL-STOP: an unavailable classifier, an unreadable or
    malformed queue, or any other failure yields ``{}`` rather than raising. Each
    mechanism then renders with an empty ``writer_state``, which the notice
    renders with the pre-existing wording, byte-identical. A degraded
    classification must never be able to abort an upgrade's impact notice. What
    that fallback wording does and does not assert is stated exactly at
    ``MechanismReport.writer_state`` -- it is the status-quo sentence, not a
    verified one, and it is not the most cautious sentence available."""
    try:
        ext_state = _external_write_module(build_repo_root, "_ext_write_state")
        report = ext_state.bespoke_writer_state_report(str(operator_project_dir))
    except Exception:
        return {}
    if not isinstance(report, dict):
        return {}
    ordered: List[str] = list(_WRITER_STATE_NOTICE_PRECEDENCE)
    ordered += sorted(s for s in report if s not in _WRITER_STATE_NOTICE_PRECEDENCE)
    found: Dict[str, str] = {}
    for state in ordered:
        for entry in report.get(state) or []:
            if not isinstance(entry, dict):
                continue
            relpath = entry.get("writer_relpath")
            if isinstance(relpath, str) and relpath and relpath not in found:
                found[relpath] = state
    return found


def _writer_state_of(m: MechanismReport) -> str:
    """The remediation state the notice renders for ``m``. Anything the renderer
    has no dedicated wording for -- unset (classifier unavailable) or a state
    invented after this code was written -- becomes
    ``_WRITER_STATE_BLOCKING_LIVE_ENABLE``: the demand-action wording, which is
    what this notice said before ``writer_state`` existed.

    NOT the head of ``_WRITER_STATE_NOTICE_PRECEDENCE``, and this fallback is
    not claimed to be the most cautious answer available. It carries one thing
    the classifier did not verify -- that the file will be REBUILT through the
    reviewed process -- and the alternative fallback carries a different
    unverified claim (that no automatic fix can clear it). See
    ``MechanismReport.writer_state`` for why the status-quo wording is kept
    rather than substituting one unverified sentence for another."""
    ws = m.writer_state or ""
    if ws in _WRITER_STATES_WITH_OWN_WORDING:
        return ws
    return _WRITER_STATE_BLOCKING_LIVE_ENABLE


def _restored_when(m: MechanismReport) -> str:
    """The plain-language verb for "when does this come back".

    A writer that needs a person is never told it comes back when it is REBUILT
    -- a rebuild is precisely what will not clear it (the real case: a writer
    whose banned network import also delivers the operator's daily alerts, which
    no remediation of ours rewrites).

    An ACKNOWLEDGED writer gets the same neutral verb, for the mirror-image
    reason: the operator has recorded a decision to LEAVE it as it is, so a
    sentence promising it comes back when rebuilt implies a rebuild they have
    already declined. ("fixed" states the condition for restoration without
    promising a route, or that anyone will take it.) Acknowledgement is in any
    case the sanctioned exit from needing a person, so the two share a verb."""
    if _writer_state_of(m) in (_WRITER_STATE_NEEDS_PERSON,
                               _WRITER_STATE_ACKNOWLEDGED_RISK):
        return "fixed"
    return "rebuilt"


def _next_step_line(m: MechanismReport) -> str:
    """The one indented sentence saying how THIS file gets cleared. Exactly one
    place in the notice says that, so it cannot be state-correct in one branch
    and state-wrong in another."""
    ws = _writer_state_of(m)
    if ws == _WRITER_STATE_NEEDS_PERSON:
        return (
            "  - This one cannot be fixed automatically. It needs a person to look at "
            "what it does and decide what happens next. Tell your assistant you want "
            "to go through this one together, and it will explain what it found and "
            "what your choices are."
        )
    if ws == _WRITER_STATE_ACKNOWLEDGED_RISK:
        # ESTABLISHED BY EXECUTION, not by reading the docs: recording a decision
        # to leave a writer as it is does NOT restore its live external-write
        # path. Driven end to end (reconcile -> acknowledge -> re-evaluate), the
        # runtime pre-write gate refused the writer's operation BEFORE the
        # acknowledgement and refused it AFTER, with the byte-identical refusal
        # reason, and the pause marker's paused op kinds were unchanged. What the
        # acknowledgement changes is a DIFFERENT thing: the writer drops out of
        # the blocking set, so it stops holding back live-enable for the whole
        # project.
        #
        # So both facts are individually TRUE, which is why they cannot be left
        # sitting next to each other as bare prose -- read together they sound
        # like a contradiction ("switched off" / "not holding anything up"). This
        # sentence RECONCILES them out loud instead: the decision did not switch
        # anything back on, and what it did do is narrower than it sounds.
        line = (
            "  - You have already looked at this one and recorded a decision to leave "
            "it as it is. That decision did not switch anything back on: it only means "
            "this one is no longer holding up the rest of your system."
        )
        if m.paused or m.paused_op_kinds:
            # Only claim it stays off where something demonstrably IS holding it
            # off (a gated runner, or a runtime block on its specific changes).
            # Where neither exists, the line above this one has already told the
            # operator plainly not to rely on it being blocked, and repeating the
            # opposite here would contradict it.
            line += (
                " The part of it that changes things outside this project stays "
                "switched off."
            )
        line += (
            " Nothing more is expected from you, and it stays listed here so it does "
            "not quietly disappear."
        )
        return line
    return (
        "  - The fix has been queued, and it will be rebuilt through the same "
        "reviewed process used for any new capability before it runs live again."
    )


def _test_file_notice_lines(
    m: MechanismReport, *,
    call_shape_drift_relpaths: "frozenset[str]" = frozenset(),
) -> List[str]:
    """The whole bullet for a file the classifier established is ONLY a test: it
    is named like a test, it really contains test structure, and nothing in the
    running system invokes it (three independent signals, all required -- see
    ``_ext_write_state.classify_bespoke_writer_entry``).

    This replaces the bullet entirely rather than adding to it. Every sentence
    the normal bullet would have carried is false here: nothing of its was
    switched off, no runtime block was owed, and it is not queued for a rebuild.

    ``call_shape_drift_relpaths`` WITHHOLDS the no-action sentence, and only for a
    file that is really in that set. The classification answers "is this holding
    anything back"; the sentence it produced asserted the general "no action is
    needed for it" -- and on a real project it said that, in the same notice, about
    a file that did need a change. Two questions, one sentence. Keyed on the FILE
    rather than on there being any finding anywhere, or one file's problem would
    mute a true sentence about every other.

    The paused suffix is appended in BOTH branches, deliberately: whether a file
    needs a change and whether the script that runs it was gated are independent
    facts, and dropping the second under the first would lose the pause signal on
    exactly the file the operator is being asked to touch."""
    lines = [
        f"- **{m.writer_relpath}**: this is a test file. Nothing in your running "
        "system uses it, so nothing it does reaches anything outside this project. "
        "It only runs when someone is checking that the system works."
    ]
    if m.writer_relpath in call_shape_drift_relpaths:
        action = (
            "  - It is not holding anything back, but it does need one change: it "
            "keeps its own stand-in copy of a step in the safety system, and that "
            "copy no longer matches the real one. It is listed again further down, "
            "with what to do about it."
        )
    else:
        action = "  - No action is needed for this one, and it does not need to be rebuilt."
    if m.paused and m.entrypoint_relpath:
        action += (
            f" The script that runs it (`{m.entrypoint_relpath}`) was switched off as "
            "a precaution, which affects only that check."
        )
    lines.append(action)
    return lines


def _call_shape_drift_lines(
    drifts: Sequence["KernelCallShapeDrift"],
) -> List[str]:
    """The WHOLE affected population, named in one place, in the artifact the
    operator reads.

    THE SENTENCE THIS SECTION EXISTS FOR is the last one: fixing one of these does
    not fix the others. On the real project that produced this finding, a capable
    assistant found one such file by running a suite nobody asked it to run,
    repaired it correctly, and left an identical second one untouched -- not its
    failure, because nothing told it there were two. A list is what tells it.

    ★ WHAT THIS TEXT MAY NOT SAY, and two earlier drafts of it did. It may not say
    an UPDATE caused this: nothing this check reads establishes that. The same
    verdict is produced by the standalone re-check, where no version changed at
    all, and a stand-in can have been wrong since the day it was written. And it
    may not say the listed files are only tests, or that nothing runs them: the
    population is every file naming the kernel, which can include one that runs.
    What is established is what the text now states -- the copy does not match,
    and a call that uses what the real one now takes will stop at the copy.

    Empty when nothing was detected, so it adds no section to a notice that has
    nothing of this kind to report."""
    if not drifts:
        return []
    out = [
        # LEADING BLANK for the same reason the refusal section carries one: this
        # heading must terminate whatever list precedes it rather than rendering
        # inside its last bullet.
        "",
        "**One more thing, about files that keep their own copy of a safety step.**",
        "",
        "Part of the safety system is called in a particular way, and the file(s) "
        "below keep their own stand-in copy of that step. Those copies no longer "
        "match the real one, so anything that calls a copy the way the real one is "
        "now called will stop with an error at that point:",
        "",
    ]
    for drift in drifts:
        missing = _human_join(list(drift.missing_keyword_parameters))
        out.append(
            f"  - {drift.relpath} (line {drift.lineno}): its stand-in for "
            f"`{drift.symbol}` does not accept {missing}.")
    out += [
        "",
        "Ask your assistant to bring each of these into line with the real one. "
        "Every file listed above needs its own change -- fixing one does not fix "
        "the others.",
        "",
    ]
    return out


def _human_join(items: Sequence[str]) -> str:
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _pause_notice_lines(m: MechanismReport) -> List[str]:
    """The per-mechanism notice line(s) for a PAUSED mechanism (F-43 fix).

    Deny-by-default honesty: a continuity promise (the "keeps running exactly
    as before" line) is emitted ONLY when ``m.carries_read_outputs is False``
    AND a verified ``m.separate_readonly_entrypoint`` exists. Every other case
    -- entangled (``True``) or unknown/unverified (``None``) -- tells the
    operator the read-only outputs are paused too, names what is going dark
    when that is known, and says it stays dark until this mechanism is rebuilt
    and re-migrated. An uncertain case never fails toward false reassurance.
    """
    paused_line = (
        f"  - It has been paused (`{m.entrypoint_relpath}` will not make that "
        "change until this is fixed)."
    )
    if m.carries_read_outputs is False and m.separate_readonly_entrypoint:
        return [
            paused_line + " A separate part that only reads and reports to you "
            f"(`{m.separate_readonly_entrypoint}`) was checked and confirmed "
            "untouched by this — that keeps running exactly as before."
        ]
    if m.carries_read_outputs:
        what = _human_join(m.entangled_read_outputs) or "reads and reports to you"
        return [
            paused_line + f" This is the same place that produces your {what} for "
            f"you, so your {what} is paused too, not just the change it was making "
            f"-- it stays dark until this is {_restored_when(m)} and reviewed again."
        ]
    # Unknown / unverified: fail toward "paused too", never toward reassurance.
    return [
        paused_line + " It has not been confirmed whether this same place also "
        "reads and reports to you (a summary, an alert, a backup). Until that is "
        "checked, treat anything it reports to you as paused too, not running as "
        f"before -- it comes back once this is {_restored_when(m)} and reviewed again."
    ]


# ----- A PROMISE THIS PRODUCT WITHDREW, AND THE COPIES ALREADY DELIVERED -------
#
# Two spellings of one unconditional continuity promise were emitted before the
# promise was made conditional: the impact-notice line (rendered for EVERY paused
# mechanism) and the comment written into the operator's own entrypoint wrapper. The
# notice half told a real operator that anything which only reads and reports to them
# was untouched while the pause was in fact stopping their daily summary, their phone
# alert and their backup -- for nine days, discovered by accident.
#
# The generator was fixed for the notice first and for the wrapper comment later
# (see ``_guard_block``). NEITHER FIX REACHES A COPY ALREADY ON DISK. Both live in the operator's own
# files -- their record of what they were told, and a managed block this toolkit
# writes into but does not rewrite -- so the correction cannot be an edit:
#
#   * a released bundle is never retro-edited, and
#   * silently rewriting an operator's own record of a false claim destroys the
#     evidence that they were misled, which is worse than the original error.
#
# So the correction is EMITTED. The next upgrade's notice names the files that still
# carry the sentence and says plainly that nothing had checked it. That is all it
# does; it changes nothing and asks for nothing.
#
# THE KEYS BELOW ARE SEARCH KEYS ONLY. Nothing emits either of them, and each is the
# longest fragment contiguous in EVERY historical spelling: the first release wrapped
# the wrapper comment across two comment lines after "A genuinely", so a key spelled
# from the one-line form would match none of those wrappers -- a false negative that
# reads exactly like "no operator was ever told this". Verified against this file's
# own history: one notice spelling and two wrapper wrappings have ever existed.
#: Where the fact "we have already named this file in a correction" lives. Inside the
#: upgrade-review area because that is where this pass's operator-facing output already
#: goes; the notice scan above skips non-directories so this file is never mistaken for
#: a notice folder.
WITHDRAWN_CLAIM_CORRECTION_RECORD_REL = (
    f"{UPGRADE_REVIEW_DIR_REL}/withdrawn-claim-correction.json")
#: v2 keys each named file to the NOTICE THAT CARRIES IT, so "already said" can be
#: checked against what is still on disk rather than believed from the past tense. A v1
#: record (a bare list, no carrier) suppresses nothing.
WITHDRAWN_CLAIM_CORRECTION_SCHEMA = "withdrawn-continuity-correction-v2"

_WITHDRAWN_CONTINUITY_CLAIMS: Tuple[str, ...] = (
    "Anything that only reads and reports to you was not touched",
    "separate read-only entrypoint is not affected by this guard",
)


def _withdrawn_continuity_claim_files(operator_project_dir: Path) -> List[str]:
    """Project-relative paths of the operator's OWN files that still carry one of
    those sentences. Read-only; nothing here writes anything.

    The candidate set is bounded and declared, and has THREE parts:

      * every impact notice this project was given by an earlier upgrade;
      * **every ``.sh`` file carrying a managed pause guard** (``_discover_guarded_wrappers``
        — ``.sh`` because that is the extension the pause writer produces; the limit is
        stated here too rather than only at the producer, so the two surfaces cannot
        disagree about what "every guarded file" means) — the part that actually reaches
        the real population. Measured on a copy of a real operator project: the pause
        records there declare ``entrypoint_relpath: null``, so the third part alone finds
        NOTHING, while the wrapper whose guard caused a nine-day outage carries the
        sentence in the two-line historical wrapping;
      * the wrapper each pause record does name, when it names one.

    IT MAKES NO JUDGEMENT ABOUT A PAUSE RECORD. It takes one field and refuses to
    have an opinion on the rest, so it is not a second implementation of the pause
    record's contract (``upgrade_paused_entrypoint_guards`` owns that, and refuses a
    record whose declared id disagrees with its filename -- whose WRAPPER can still be
    carrying the sentence, which is why the two traversals are separate rather than
    shared). No identity question arises here at all: a file either holds the sentence
    or it does not.

    DECLARED EXCLUSIONS, because an undeclared one is how a count becomes a surprise:
    `.wizard/backups/` snapshots (pruned by the discovery walk, and outside the
    notice glob) hold ten further copies on the real project — frozen records of past
    state, which an operator must not edit and cannot act on. And the operator's own
    prose (an audit log, a work queue) is not scanned: a quotation someone else wrote
    is a different fact from a sentence this system wrote, and this cannot tell them
    apart. A path that is absolute, that climbs out of the project, or that resolves
    outside it through a symlink is skipped: an operator's own notice must never name a
    file outside their project.

    WHAT A NEGATIVE ANSWER MEANS, exactly: nothing was FOUND. A file that cannot be
    read or decoded is skipped, so an empty result is never a statement that no copy
    exists -- and that is the safe direction, because the cost is a correction not
    made, not a false all-clear. Nothing here can raise: it runs on the ordinary
    upgrade path, ahead of the notice, and an escaping error would replace an
    operator's upgrade with a traceback over a sentence in a comment.

    It reports every file it finds, every time. Whether a file has already been NAMED
    in an emitted correction is a separate question with a separate answer on disk
    (``_corrections_already_emitted``) -- kept separate so this function stays a plain
    statement of what is on disk now.
    """
    root = Path(operator_project_dir)
    candidates: List[Path] = []

    review_dir = root / UPGRADE_REVIEW_DIR_REL
    try:
        folders = sorted(os.listdir(str(review_dir)))
    except OSError:
        folders = []
    for folder in folders:
        # DIRECTORIES only. The emission record lives in this folder too, and a file
        # here would otherwise produce a nonsense candidate path.
        if not (review_dir / folder).is_dir():
            continue
        candidates.append(review_dir / folder / IMPACT_NOTICE_BASENAME)

    for relpath in _discover_guarded_wrappers(root):
        candidates.append(root / relpath)

    paused_dir = root / PAUSED_MECHANISMS_DIR_REL
    try:
        records = sorted(os.listdir(str(paused_dir)))
    except OSError:
        records = []
    for name in records:
        if not name.endswith(".json"):
            continue
        try:
            state = json.loads((paused_dir / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        entrypoint = state.get("entrypoint_relpath")
        if not (isinstance(entrypoint, str) and entrypoint.strip()):
            continue
        if os.path.isabs(entrypoint) or ".." in Path(entrypoint).parts:
            continue
        candidates.append(root / entrypoint)

    found: List[str] = []
    for path in candidates:
        if path.is_symlink() or not _within_project(root, path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not any(claim in text for claim in _WITHDRAWN_CONTINUITY_CLAIMS):
            continue
        try:
            relpath = Path(path).relative_to(root).as_posix()
        except ValueError:  # pragma: no cover - candidates are built under root
            continue
        if relpath not in found:
            found.append(relpath)
    return sorted(found)


def _corrections_already_emitted(operator_project_dir: Path) -> List[str]:
    """The files a correction has already named **and can still be read about** -- i.e.
    named in a notice that is still on disk.

    WHY A BOUND AT ALL. Without one the section renders on every future reconcile of any
    project that ever had one of these pauses, permanently -- and it tells the operator
    there is nothing to repair, so nothing they can do ever clears it. An alert that
    always fires on the surface whose whole meaning is "something to review" trains the
    reader to skip that surface, which is the failure mode this project has recorded
    before.

    WHY THE BOUND IS NOT "WE EMITTED IT". Emission is a fact about the past; the notice
    it was emitted into is an ordinary file that can be overwritten (by this same pass,
    on the fixed ``reconcile`` path) or deleted (by anyone). Both routes reach the same
    end state -- **no carrier on disk while the sentence is still in the operator's
    file** -- and a past-tense bound suppresses the re-emission that would fix it. So
    the record names WHICH notice carried each file, and this asks whether that notice
    still exists. If nothing carries it, suppression has nothing to protect anyone from.

    IT IS A FILE-EXISTENCE QUESTION, deliberately, and that is what makes it safe: no
    parsing, no second reader of the correction's own wording, and nothing that can
    false-suppress because a sentence was reworded. It does NOT establish that the
    operator read it -- nothing here can, and nothing claims it.

    Fail-safe direction throughout: absent, unreadable, unparseable, wrong shape, or a
    legacy record that names no carrier all answer "nothing is known to be readable", so
    the correction is made again. The cost of being wrong here is a repeat, never a
    silence.
    """
    root = Path(operator_project_dir)
    path = root / WITHDRAWN_CLAIM_CORRECTION_RECORD_REL
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not isinstance(record, dict):
        return []
    named = record.get("named")
    if not isinstance(named, dict):
        # A legacy record (a bare list, before carriers were recorded) cannot establish
        # that any carrier exists. It suppresses nothing, and the next emission replaces
        # it with a record that can be checked.
        return []
    still_readable = []
    for relpath, carrier in named.items():
        if not (isinstance(relpath, str) and relpath.strip()):
            continue
        if not (isinstance(carrier, str) and carrier.strip()):
            continue
        if os.path.isabs(carrier) or ".." in Path(carrier).parts:
            continue
        if (root / carrier).is_file():
            still_readable.append(relpath)
    return sorted(still_readable)


def _record_corrections_emitted(operator_project_dir: Path,
                                relpaths: Sequence[str],
                                carrier_relpath: str) -> None:
    """Record that ``carrier_relpath`` is the notice naming ``relpaths``.

    Called only after that notice has actually been written, so the record never claims
    a carrier that does not exist. Entries for files named in an EARLIER notice are kept
    with their own carrier, so deleting one notice does not un-record the others.

    A failure to record leaves the correction to be made again on the next reconcile,
    which is the right side to fail on -- so nothing here raises, and a write failure is
    not allowed to take the upgrade with it.
    """
    if not relpaths or not carrier_relpath:
        return
    root = Path(operator_project_dir)
    path = root / WITHDRAWN_CLAIM_CORRECTION_RECORD_REL
    named: Dict[str, str] = {}
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(existing, dict) and isinstance(existing.get("named"), dict):
            named = {k: v for k, v in existing["named"].items()
                     if isinstance(k, str) and isinstance(v, str)}
    except (OSError, UnicodeDecodeError, ValueError):
        named = {}
    for relpath in relpaths:
        named[relpath] = carrier_relpath
    try:
        _atomic_write(path, json.dumps(
            {"schema": WITHDRAWN_CLAIM_CORRECTION_SCHEMA,
             "named": named,
             "last_emitted_at": _utcnow_iso()},
            indent=2, sort_keys=True) + "\n")
    except OSError:
        return


def _withdrawn_continuity_correction_lines(relpaths: Sequence[str]) -> List[str]:
    """The correction, as an operator reads it. Empty when nothing carries the
    sentence, so an ordinary upgrade's notice gains no section.

    It states four things, and each is what was established rather than what would
    be reassuring: the sentence is in these named files of theirs; it was written
    every time a job was paused and nothing checked it; pausing one entrypoint stops
    everything that entrypoint did; and this product now says nothing of the kind
    without a verified separate read-only path. It asks the operator to do nothing --
    there is nothing here for them to repair.

    IT CLAIMS NOTHING ABOUT THE FILE BEING UNCHANGED, and that is a correction to this
    section's first version. It said *"Those files are left exactly as they are …
    Nothing here changes them"* -- false about a paused wrapper on the very run where
    the reach pass adds the record-keeping lines to its guard (measured: nine lines
    inserted, file hash changed, sentence untouched). What the mechanism establishes is
    narrower and is the part that matters to a reader: the SENTENCE is not rewritten or
    removed, so their own record of what they were told survives.

    It deliberately does NOT quote the sentence. The notice it is written into lands
    inside the very tree the scan above reads, so a quotation would make every later
    upgrade correct its own output. The files are left in place for anyone who wants
    to read the original.
    """
    if not relpaths:
        return []
    out = [
        # LEADING BLANK: a markdown list runs on until one, so without it this
        # headline renders inside the preceding bullet's paragraph.
        "",
        "**A correction to something an earlier update told you.**",
        "",
        "These files of your own still hold a sentence this system used to write, "
        "telling you that a part which only reads and reports to you -- a summary, an "
        "alert, a backup -- was not affected when a job was paused:",
        "",
    ]
    out += [f"  - {relpath}" for relpath in relpaths]
    out += [
        "",
        "It was written every time a job was paused, and nothing had checked whether "
        "that was true. When one job both changes something outside your project and "
        "produces something you read, pausing that job stops both of them. This "
        "system no longer says anything of that kind unless a separate part that only "
        "reads has been checked and confirmed untouched by the pause.",
        "",
        "Nothing here rewrites that sentence or removes it, so you can still see what "
        "you were told. (If one of the files above is a paused job, this update may "
        "have added a few record-keeping lines inside its safety block, so that a "
        "skipped run gets written down where you can see it. That does not touch the "
        "sentence.)",
        "",
    ]
    return out


def render_impact_notice(
    mechanisms: List[MechanismReport], from_version: str, to_version: str,
    *,
    adapter_source_edits: Sequence[str] = (),
    tripwire_refusals: Sequence[Dict[str, Any]] = (),
    withdrawn_continuity_claim_files: Sequence[str] = (),
    kernel_call_shape_drift: Sequence["KernelCallShapeDrift"] = (),
) -> str:
    """A plain-language, non-technical impact notice: what changed, which
    capability is affected, what happens next. No jargon.

    ``adapter_source_edits`` (Cut 1.9 Task 1b) names the operator adapter modules
    THIS pass rewrote, and is what makes the notice state the re-acceptance
    consequence. It is a separate argument rather than something derived from
    ``mechanisms`` because the two are independent: a fully gate-conformant
    project with nothing scanner-flagged can still have an adapter rewritten by a
    contract-change migration, which is exactly the case that previously produced
    no notice at all.

    F-43 fix: there is no unconditional "keeps running exactly as before" line
    any more (see ``_pause_notice_lines``) — a continuity claim is only ever
    made when a separate read-only entrypoint was positively verified to
    survive the pause.

    Kind-aware per file. Each bullet is named by the file's own PATH (never its
    bare filename, which collides: two different projects' directories can each
    hold a ``runner.py``, and on a real project both rendered as the same bold
    ``runner`` with the path relegated to parentheses), and each bullet's
    what-happens-next sentence is chosen from that file's ``writer_state`` --
    so a test module is never told its external writes were switched off and
    will be rebuilt, and a writer that needs a person is never offered a rebuild
    that cannot clear it. See this section's header comment for why the state
    comes from the emitted classifier rather than being re-derived here.

    The single worked example in "What happens next" is DERIVED from the first
    file the example's own advice actually fits, and is omitted entirely when no
    such file is present. It used to be hardcoded, naming one specific writer in
    every project -- including projects with no such file, and including the one
    real project where it named precisely the writer that advice cannot help.

    ``kernel_call_shape_drift`` names the operator's own files carrying a stale
    copy of how a kernel function is called. It does TWO things here, and the
    second matters more than the section it adds: it also WITHHOLDS the
    no-action-needed sentences this notice would otherwise say about those exact
    files. A notice that lists a file as needing a change and, six lines above,
    tells the operator that same file needs nothing is worse than one that says
    neither.

    Pure function of its arguments: no filesystem, no imports, no classification
    work. ``reconcile_upgrade`` stamps ``writer_state`` before calling this.
    """
    call_shape_drift_relpaths = frozenset(
        d.relpath for d in (kernel_call_shape_drift or ()))
    if from_version == to_version:
        # (review fix, F-55 D) `wizard reconcile` re-checks the CURRENTLY
        # installed version against today's safety rules -- from_version ==
        # to_version by construction (no upgrade happened). The upgrade-
        # wording opener would misleadingly read as "upgraded from v0.13.1
        # to v0.13.1", so this path gets an honest re-check framing instead.
        opener = (
            f"Your system (version {to_version}) was checked against the current "
            "safety rules for anything that changes information outside this project "
            "(a spreadsheet, an inbox, a file store, and so on)."
        )
    else:
        opener = (
            f"Your system was upgraded from {from_version} to {to_version}. That upgrade adds "
            "a stronger check on anything that changes information outside this project "
            "(a spreadsheet, an inbox, a file store, and so on)."
        )
    lines = [
        "# Upgrade safety notice",
        "",
        opener,
        "",
    ]
    if mechanisms:
        lines += [
            "While applying that check, it found something built before this rule "
            "existed that does not yet follow it.",
            "",
            "## What's affected",
            "",
        ]
    else:
        # Nothing was scanner-flagged. Saying "it found something that does not
        # follow the rule" would be false here -- the only thing that happened is
        # that this upgrade updated an adapter file, which is what the section
        # below is about.
        lines += ["Nothing in your project was found to be breaking that check."]
    for m in mechanisms:
        if _writer_state_of(m) == _WRITER_STATE_NON_LIVE:
            # Replaces the bullet outright -- every sentence below would be
            # false about a file nothing in the running system invokes.
            lines.extend(_test_file_notice_lines(
                m, call_shape_drift_relpaths=call_shape_drift_relpaths))
            continue
        lines.append(
            f"- **{m.writer_relpath}**: this changes information "
            "outside the project directly, without going through the safety check."
        )
        if m.paused:
            lines.extend(_pause_notice_lines(m))
        elif m.orchestrator_routed:
            lines.append(
                "  - This runs on a schedule through your assistant (the Orchestrator), "
                "so it could not be automatically switched off the way a direct "
                "scheduled script can be. Until it is reviewed by hand, treat anything "
                "it reads and reports to you the same as its change to your "
                "information: not verified safe, not confirmed to still be running."
            )
        elif m.state == "broken_requires_migration":
            # (F-55 B1; reworded by xvendor Finding-1) Honest state: this was
            # built against a safety interface that has since changed. The
            # OLD wording here ("it cannot run as-is right now") was an
            # overclaim for a capability that references the raw kernel
            # write primitive directly (the scanner-red shape that lands a
            # mechanism here) but may still be importable -- import-broken
            # was never verified before this text was written. The TRUE
            # statement, whether or not it can still import, is that its
            # ability to make changes outside this project has been switched
            # off until it is rebuilt: when an op_kind could be resolved
            # (m.paused_op_kinds non-empty), a runtime block was actually
            # installed via the write_gate's paused-op_kind deny-branch --
            # closing the real safety gap (a previously-ACCEPTED capability
            # in this shape was otherwise not runtime-blocked at all). It was
            # not on any automatic schedule, so there was nothing to switch
            # off there; NO continuity/"keeps running as before" claim, and
            # entanglement does not apply to something built against a
            # changed safety interface.
            #
            # The "how it gets fixed" half of this sentence MOVED OUT to
            # ``_next_step_line`` -- it was the wrong promise for a writer that
            # needs a person, and leaving it here made the correct sentence
            # unreachable for that case. What stays here is only what is true
            # regardless of who or what clears it.
            # The no-runtime-block caveat is deliberately spelled out in FULL,
            # per state, as ONE contiguous string literal each -- never assembled
            # around an interpolated verb. ``notice_fidelity_lint`` pins this exact
            # text as a printed string literal, and a caveat split across an
            # f-string placeholder is a caveat that a verbatim check can no longer
            # see. Both variants are pinned there; see
            # ``notice_fidelity_lint.REQUIRED_CAVEAT_SUBSTRINGS``.
            if m.paused_op_kinds:
                caveat = ""
            elif _restored_when(m) == "fixed":
                caveat = (
                    " A runtime block could not be automatically installed for it, so "
                    "do not rely on it being blocked until it is fixed."
                )
            else:
                caveat = (
                    " A runtime block could not be automatically installed for it, so "
                    "do not rely on it being blocked until it is rebuilt."
                )
            lines.append(
                "  - This was built against a safety check that has since changed, so "
                "its ability to make changes outside your project has been switched "
                f"off until it is {_restored_when(m)}. It was not on any automatic "
                "schedule, so there was nothing to switch off there."
                + caveat
            )
        elif m.state == "paused_live_write":
            # (F-55 B2) Honest state: distinct from BOTH "paused" (an entrypoint
            # was switched off) and "broken_requires_migration" (it cannot run at
            # all) -- this one still runs, but its specific external-write
            # action(s) are blocked every time it tries them until it is rebuilt.
            # Deliberately no internal identifiers (op_kind strings) in operator-
            # facing text -- plain language only, matching every other branch here.
            lines.append(
                "  - It keeps running, but the specific change(s) it makes outside this "
                "project have been switched off every time it tries them -- until it is "
                f"{_restored_when(m)}."
            )
        else:
            lines.append(
                "  - No automatic schedule was found for it, so nothing could be paused "
                "automatically — please review it by hand before relying on it."
            )
        lines.append(_next_step_line(m))

    # "What happens next" is assembled from what is actually in this
    # notice, never from a fixed template: a bullet that names a file, or offers
    # a route, must be true of a file that is really present.
    if adapter_source_edits:
        # THE RE-ACCEPTANCE CONSEQUENCE, stated rather than left to be discovered.
        # `adapters_*.py` is UNIONED into its op_kind's hashed dependency set
        # (`effects_manifest.resolve_dependency_files`), so rewriting one moves
        # that capability's `implementation_hash` and every acceptance record
        # bound to the old value stops matching. That is CORRECT and DESIRED for a
        # contract change -- a changed contract should re-require proof -- but an
        # operator who finds their approved capability switched off with no
        # explanation has been failed by this notice, not protected by it.
        #
        # The timing claim is deliberately precise. The staleness pass that
        # actually flips the approval back off runs earlier in this same
        # reconcile, so it has not seen the edit made below it; the health surface
        # recomputes the hash on every read and will report the change
        # immediately, and the approval is withdrawn by the next run of this
        # check. Saying "has been switched off" here would be an overclaim about
        # this exact moment, which is the class of thing this notice keeps getting
        # corrected for.
        #
        # The consequence sentence is ONE contiguous string literal, with no
        # interpolated placeholder inside it, because `notice_fidelity_lint` pins
        # it verbatim -- a sentence split across an f-string placeholder is a
        # sentence a verbatim check can no longer see.
        #
        # AND IT MUST NOT READ AS "DONE". What the upgrade added is the PLACE to
        # record the answer, set to the safe value; the safety rule needs the
        # ANSWER, which only a person who has read this adapter's undo step may
        # give. Because the conformance post-condition is satisfied by the place
        # existing, the block CLEARS -- so this notice is the operator's only
        # signal. An earlier draft said the upgrade "added what the new safety rule
        # needs" and told them to approve it again: a non-technical operator would
        # have re-approved and been refused at the trial preflight with no idea
        # why. That is the false-continuity-promise shape, and the outage it caused
        # is part of why this cut exists. State what happened, and state that
        # re-approval is not on its own sufficient.
        #
        # M-1: the shared consequence is emitted as TOP-LEVEL bullets AFTER the
        # per-file loop, never indented under it. Indented, it read as a
        # sub-bullet of whichever file happened to be last.
        lines += ["", "## Files this upgrade updated for you", ""]
        for relpath in adapter_source_edits:
            lines.append(
                f"- **{relpath}**: this is the part that actually talks to the "
                "outside system for one of your capabilities. This upgrade added "
                "the place where someone has to record whether undoing a change "
                "puts things back exactly as they were, and left it set to the "
                "safe answer: not yet checked.")
        lines.append(
            "- That answer is still owed, and nothing automatic can give it. "
            "Someone who can read the undo step for the file(s) above has to work "
            "out whether it really does put things back exactly as they were, and "
            "record that. Until it is recorded, the capability cannot be tried out "
            "under supervision, so it cannot be approved for live use -- approving "
            "it again on its own is not enough.")
        lines.append(
            "- Your approval is also tied to the exact contents of those file(s), "
            "so an approval you already gave no longer covers what is now on disk. "
            "Your system will report that capability as changed since you approved "
            "it, and it will be switched off again the next time this check runs. "
            "That is deliberate: the safety rule it was approved against changed, "
            "so the proof has to be earned again.")
        lines.append(
            "- Nothing was deleted and no saved access (credentials) was touched.")

    non_live = [m for m in mechanisms
                if _writer_state_of(m) == _WRITER_STATE_NON_LIVE]
    needs_person = [m for m in mechanisms
                    if _writer_state_of(m) == _WRITER_STATE_NEEDS_PERSON]
    rebuildable = [m for m in mechanisms
                   if _writer_state_of(m) == _WRITER_STATE_BLOCKING_LIVE_ENABLE]
    lines += ["", "## What happens next", ""]
    if not mechanisms and adapter_source_edits:
        # Adapter-edit-only notice. The "only the part that changes things was
        # switched off" line below is about a scanner-flagged writer being paused,
        # and nothing was paused here -- claiming it was would be a false alarm on
        # the surface that exists to prevent them.
        #
        # GATED ON THE ADAPTER EDIT, not merely on there being no mechanisms. This
        # branch describes an outstanding undo-step answer, and a notice written
        # ONLY because a paused wrapper could not be given its record-keeping lines
        # reaches here with no adapter edited, no undo step and no capability
        # awaiting approval -- so every clause of it would be about something that
        # did not happen. The refusal section says what actually happened.
        lines.append(
            "- Nothing was paused and nothing was deleted. What is outstanding is "
            "the answer described above, recorded in the file by someone who can "
            "read that undo step -- and only after that can the capability be "
            "tried out and approved again.")
    elif not mechanisms:
        lines.append(
            "- Nothing in your project was paused by this upgrade, and nothing was "
            "deleted.")
    elif len(non_live) == len(mechanisms):
        # Nothing was switched off, so the reassurance below would be describing
        # something that never happened.
        #
        # AND IT IS ONLY THE SECOND HALF THAT IS ESTABLISHED. "None of them changes
        # anything outside this project" is what the classifier decided. "Nothing
        # here needs anything from you" is a different claim, and it was made in a
        # notice about files a release had just broken. So it is withheld the moment
        # any file in this list is one of them -- and only then; with none, the
        # sentence is unchanged, because it is true.
        if any(m.writer_relpath in call_shape_drift_relpaths for m in non_live):
            lines.append(
                "- None of the items above changes anything outside this project -- "
                "every one of them is a test file. Some of them do need a change, "
                "though, and it is described below.")
        else:
            lines.append(
                "- Nothing here needs anything from you. Every item above is a test file, "
                "and none of them changes anything outside this project.")
    else:
        lines.append(
            "- Nothing was deleted, and no saved access (credentials) was removed — only "
            "the part that changes things was switched off, until it is put right the "
            "safe way.")
    if rebuildable:
        # DERIVED, never hardcoded: the first file this advice actually fits.
        lines.append(
            "- To fix this, just tell your assistant (for example: \"let's fix "
            f"{rebuildable[0].writer_relpath}\") and it will walk through the same "
            "careful, reviewed process used for any new capability, so the paused part "
            "gets rebuilt onto the safety check and you approve it again before it runs "
            "live.")
    if len(needs_person) == 1:
        lines.append(
            "- One of the items above cannot be fixed automatically and needs a person "
            "to look at it. Tell your assistant you want to go through it together. It "
            "will explain what it found and what your choices are, and nothing changes "
            "until you decide.")
    elif needs_person:
        lines.append(
            "- Some of the items above cannot be fixed automatically and need a person "
            "to look at them. Tell your assistant you want to go through them together. "
            "It will explain what it found and what your choices are, and nothing "
            "changes until you decide.")
    if mechanisms or adapter_source_edits:
        # GATED, not unconditional. On a notice written ONLY because a paused
        # wrapper could not be given its record-keeping lines, nothing was queued --
        # measured: that file does not exist and `migration_queue_path` is None -- so
        # this pointed a non-technical operator at a file they cannot open. Two lines
        # from the branch above, and the same class.
        lines += [
            f"- This has also been written down in this project's pending-work list "
            f"(`{MIGRATION_QUEUE_REL}`) so it isn't forgotten.",
            "",
        ]
    lines += _tripwire_refusal_lines(tripwire_refusals)
    lines += _call_shape_drift_lines(kernel_call_shape_drift)
    # The correction to an already-delivered promise this product withdrew. Passed in
    # rather than derived here, like every other input: this function does no
    # filesystem work (see its docstring), and the scan that finds those files is
    # ``reconcile_upgrade``'s, run against the end state.
    lines += _withdrawn_continuity_correction_lines(withdrawn_continuity_claim_files)
    # WHEN THIS WAS WORKED OUT. The notice carried no date anywhere, and on the
    # standalone `reconcile` entry point `upgrade_id` is "" -- so the artifact is a
    # single fixed path that each run OVERWRITES. Everything above is a statement
    # about the project as it was at one moment; without a timestamp a reader cannot
    # tell a fresh line from one left by a run days ago, on precisely the entry point
    # the already-upgraded estates this pass targets use.
    lines += ["", f"_Worked out at {_utcnow_iso()}. Anything above describes the "
                  "project as it was at that moment._", ""]
    return "\n".join(lines) + "\n"


def _tripwire_refusal_lines(refusals: Sequence[Dict[str, Any]]) -> List[str]:
    """The paused wrappers that will NOT be able to tell the operator when they skip
    a run, and why -- in the notice, because that is the only surface an operator
    reads.

    WHY THIS IS IN THE NOTICE AT ALL. The reach pass computes a reason for every
    wrapper it refuses, and those reasons were returned to a caller that discarded
    them. That is not merely a missing feature: a comment in this module claimed the
    id refusal was "visible where the other refusals are", which was false, and the
    round that added it also routed ORDINARY conditions into the same discarded
    channel with operator-addressed sentences no operator could receive -- including
    one saying a wrapper "needs a person to look at it before it is relied on again".
    Operator-addressed prose written into a channel with no reader is worse than
    silence, because it reads as delivered.

    And the mechanism reason: "the suppressed-run tripwire reaches every paused
    wrapper" is untrue for a refused one. If nobody can learn WHICH wrappers were
    refused, the operator cannot know their tripwire has a hole -- which is the same
    class of invisible gap this whole mechanism exists to close, one level up.

    Empty for the overwhelmingly common case (nothing refused), so this adds no
    section to an ordinary upgrade's notice.
    """
    entries = [r for r in (refusals or ()) if isinstance(r, dict) and r.get("reason")]
    if not entries:
        return []
    out = [
        # LEADING BLANK, so this section terminates whatever list precedes it rather
        # than relying on that list's last bullet to leave a trailing one. Gating the
        # pending-work bullet removed the blank that had been doing that, and the
        # headline below then rendered INSIDE the preceding bullet's paragraph.
        "",
        "**One more thing, about being told when something is skipped.**",
        "",
        "When a scheduled job is paused, we add a few lines to it so that each time "
        "it is skipped, that gets written down where you can see it -- otherwise a "
        "job can quietly not happen for days. We could not add those lines to the "
        "following, so if one of these is skipped you will not be told:",
        "",
    ]
    for entry in entries:
        note = entry.get("operator_note") or _REFUSAL_OPERATOR_NOTES[_REFUSED]
        subject = entry.get("entrypoint_relpath") or entry.get("mechanism_id") or ""
        if entry.get("outcome") == _REFUSED_PASS_NOT_RUN or not subject:
            # A pass-wide failure is not one job. Naming a subject here presented
            # "nothing was examined" as a single unnamed job with a reporting gap.
            out.append(f"  - {note}.")
        else:
            out.append(f"  - {subject}: {note}.")
    out += [
        "",
        # Worded to avoid the affirmative phrasings themselves, so a test can ban
        # those outright without this paragraph tripping its own guard.
        "WHAT THIS DOES NOT TELL YOU, and it matters: nothing above says whether "
        "any of those jobs has actually been halted. Looking in the file for the "
        "right words cannot establish that it will really halt anything -- so "
        "nothing here claims that either way. Tell your assistant you want to go "
        "through these together; reading the file is what can answer it.",
        "",
    ]
    return out


def write_impact_notice(operator_project_dir: Path, upgrade_id: str, text: str) -> Path:
    """Write the notice to the same upgrade-review area the apply engine already
    uses for per-upgrade review artifacts (or a dedicated ``reconcile`` folder when
    no ``upgrade_id`` is available)."""
    base = Path(operator_project_dir) / UPGRADE_REVIEW_DIR_REL / (upgrade_id or "reconcile")
    path = base / IMPACT_NOTICE_BASENAME
    _atomic_write(path, text)
    return path


# ===== The orchestrator ==========================================================

def reconcile_upgrade(
    operator_project_dir: Path,
    build_repo_root: Path,
    *,
    from_version: str,
    to_version: str,
    upgrade_id: str = "",
    operator_code_dirs: Sequence[str] = OPERATOR_CODE_DIRS,
) -> ReconcileResult:
    """The upgrade impact-review + reconcile step.

    Run by the emitted upgrade-apply flow AFTER ``upgrade_apply.apply_upgrade`` has
    delivered the new layer, and BEFORE control returns to the operator. See the
    module docstring for the full DETECT / NOTICE / SAFE-PAUSE / GUIDE-MIGRATE
    contract. Never touches the flagged operator Python file; only its
    conventional entrypoint wrapper (when one exists) is gated."""
    operator_project_dir = Path(operator_project_dir).resolve()
    by_relpath = scan_operator_mechanisms(
        operator_project_dir, build_repo_root, operator_code_dirs=operator_code_dirs)

    flagged_relpaths = list(by_relpath)
    # (F-3A, build-lead decision) Relpath-keying is a real cost -- it degrades a
    # clean id like "estate_upkeep" to "agents_cron_estate_upkeep" -- so pay it
    # ONLY for a bespoke (non-agents/capabilities/) writer whose bare stem
    # actually collides with another bespoke writer discovered in THIS SAME
    # pass. A one-off bespoke writer (no collision) keeps its bare-stem id,
    # unchanged from pre-F-3A behavior. See `_migration_identity`'s docstring.
    _bespoke_stem_counts: Dict[str, int] = {}
    for _r in by_relpath:
        if not _is_under_capability_dir(_r):
            _stem = Path(_r).stem
            _bespoke_stem_counts[_stem] = _bespoke_stem_counts.get(_stem, 0) + 1
    colliding_bespoke_stems = frozenset(
        stem for stem, count in _bespoke_stem_counts.items() if count > 1)

    mechanisms: List[MechanismReport] = []
    for relpath in sorted(by_relpath):
        violations = by_relpath[relpath]
        mechanism_id = _capability_mechanism_id(relpath)
        # (F-3A fix) The identity used ONLY for the migration-queue dedup/entry
        # and the pause-marker/state FILENAME -- see `_migration_identity`'s
        # own docstring for why this must stay separate from `mechanism_id`
        # above (which keeps its legacy stem/capability_id value for the
        # Orchestrator cron-route match, the descriptor-id join, and the
        # capability_identity resolve, below).
        migration_id = _migration_identity(relpath, colliding_bespoke_stems)
        _migrate_legacy_bespoke_identity(
            operator_project_dir, relpath, mechanism_id, migration_id)
        entrypoint = _find_entrypoint(operator_project_dir, relpath)
        carries_read_outputs: Optional[bool] = None
        separate_readonly_entrypoint: Optional[str] = None
        entangled_read_outputs: List[str] = []
        orchestrator_routed = False
        paused_op_kinds: List[str] = []
        # (Phase 3 Cut 1, Task B2) Set below, only for a capability-dir mechanism whose
        # identity resolves -- the canonical_id to run lifecycle_state.reconcile_state
        # against AFTER _append_migration_request has queued its migration entry (so
        # reconcile_state's own migration-queue check sees it and ensures the paused
        # marker, rather than seeing "nothing queued yet").
        lifecycle_canonical_id: Optional[str] = None
        if entrypoint:
            _safe_pause_entrypoint(
                operator_project_dir, migration_id, relpath, entrypoint,
                violations, from_version, to_version,
            )
            paused = True
            note = f"entrypoint {entrypoint} safe-paused"
            state = "entrypoint_paused"
            carries_read_outputs, separate_readonly_entrypoint, entangled_read_outputs = (
                _classify_read_output_entanglement(
                    operator_project_dir, relpath, flagged_relpaths)
            )
            # Threaded onto the pause-state record the fired guard's recorder
            # reads, so a suppressed run can name which of the operator's read-only
            # outputs went dark with it. Runs AFTER the classification (which is
            # itself after the pause, unchanged: the classifier inspects whether a
            # COMPANION wrapper is already gated, and reordering it around the
            # pause would change an input it reads).
            _record_pause_entanglement(
                operator_project_dir, migration_id, carries_read_outputs,
                entangled_read_outputs, separate_readonly_entrypoint)
        else:
            orchestrator_entry = _orchestrator_routed_entrypoint(
                operator_project_dir, mechanism_id)
            paused = False
            if orchestrator_entry:
                orchestrator_routed = True
                state = "orchestrator_routed"
                note = (
                    "scheduled through your assistant (the Orchestrator) via "
                    f"{orchestrator_entry}; no dedicated wrapper file exists to "
                    "safe-pause automatically -- review by hand"
                )
            else:
                orchestrator_routed = False
                # (F-55 B1; V15-3 generalization) No wrapper, not orchestrator-
                # routed. This module's ONLY detection channel is the AST
                # scanner (scan_operator_mechanisms above), which returns ONLY
                # scanner-red files -- so `violations` is NEVER empty for a
                # relpath that reached this loop through the real scanner-
                # driven path. A scanner-red writer with no structural
                # entrypoint to safe-pause has no honest "keeps running as
                # before" story -- it is queued for migration regardless of
                # WHICH directory it happens to live under (the estate's
                # hand-rolled bulk runner at agents/inbox/runner.py, well
                # outside the operator-capability directory, is exactly this
                # shape). Routes generically on "any violation present" -- not
                # on the specific violation `kind` (e.g. sealed_kernel_import)
                # and not on `_is_under_capability_dir` -- so every future
                # scanner-red kind and every writer location inherits the
                # same honest handling automatically. The `else` branch below
                # (`manual_review`) is retained as fail-safe scaffolding for a
                # hypothetical writer that reaches this loop with NO
                # violations at all -- unreachable through the real scanner-
                # driven flow today (mirrors the existing `scan_clean=True`
                # scaffolding just below), never a live path in practice.
                if violations:
                    # (F-55 B2 general primitive; xvendor Finding-1 fix) A
                    # scan_clean=True capability classifies as
                    # paused_live_write (still runnable; deny writes at
                    # RUNTIME via write_gate's op_kind marker). This module's
                    # ONLY detection channel is the AST scanner
                    # (scan_operator_mechanisms above), which returns ONLY
                    # scanner-red files, so `violations` is NEVER empty for a
                    # relpath that reached this loop -- `scan_clean` below is
                    # always False through the REAL scanner-driven path
                    # today. `scan_clean=True` remains honest scaffolding for
                    # a FUTURE non-scanner detection signal (see
                    # MechanismReport.state's docstring); it is the
                    # `scan_clean=False` branch below that is the REAL path.
                    #
                    # xvendor Finding-1 (the safety gap this closes): a
                    # scanner-red-but-IMPORTABLE capability that was
                    # PREVIOUSLY ACCEPTED (its descriptor still carries
                    # accepted:true) was classified broken_requires_migration
                    # and migration-queued, but -- because no paused_op_kinds
                    # marker was ever written for it -- write_gate's
                    # PAUSED-op_kind deny-branch had nothing to key on, so
                    # the write_gate's ACCEPTED-descriptor branch still
                    # permitted its live writes: not runtime-blocked despite
                    # the impact notice implying otherwise. So op_kind
                    # resolution + marker-writing now run for EVERY detected
                    # capability-dir scanner-red writer, regardless of
                    # `scan_clean` -- not only the (currently unreachable)
                    # scan_clean=True case above. The STATE NAME
                    # ("broken_requires_migration") is unchanged; only
                    # whether a runtime block got installed varies with
                    # whether an op_kind could be resolved.
                    scan_clean = not violations
                    descriptor_set = _load_capability_descriptor_set(operator_project_dir)
                    resolved_paused_op_kinds = resolve_paused_op_kinds(
                        operator_project_dir, mechanism_id, relpath, descriptor_set)
                    # (Phase 3 Cut 1, Task B2 -- F-62 fix) This capability's code is
                    # scanner-red under agents/capabilities/: it was rebuilt, migrated,
                    # or never brought onto the current gate. A prior accepted:true
                    # must NEVER be inherited onto that rewritten, un-retrialed write
                    # path -- force it back to accepted:false now, regardless of
                    # whether an op_kind could also be resolved for a runtime block.
                    # The acceptance ceremony remains the sole writer of accepted:true;
                    # this is the one place acceptance is REVOKED on a code change.
                    lifecycle_canonical_id = _reset_accepted_for_scanner_red_capability(
                        operator_project_dir, build_repo_root, mechanism_id, descriptor_set)
                    if resolved_paused_op_kinds:
                        paused_op_kinds = resolved_paused_op_kinds
                        _write_paused_live_write_state(
                            operator_project_dir, migration_id, relpath, violations,
                            from_version, to_version, resolved_paused_op_kinds,
                        )
                    if scan_clean and resolved_paused_op_kinds:
                        state = "paused_live_write"
                        note = (
                            "still runs, but its live write(s) for "
                            f"{_human_join(sorted(resolved_paused_op_kinds))} are denied "
                            "at runtime pending migration"
                        )
                    else:
                        state = "broken_requires_migration"
                        if resolved_paused_op_kinds:
                            note = (
                                "no wrapper and not orchestrator-scheduled; this "
                                "capability was built against a safety interface that "
                                "changed -- a runtime block on its live write(s) for "
                                f"{_human_join(sorted(resolved_paused_op_kinds))} has "
                                "been installed; migration queued"
                            )
                        else:
                            note = (
                                "no wrapper and not orchestrator-scheduled; this "
                                "capability was built against a safety interface that "
                                "changed and a runtime block could not be "
                                "auto-installed (no resolvable op_kind) -- migration "
                                "queued; do not rely on it until rebuilt"
                            )
                else:
                    state = "manual_review"
                    note = (
                        "no conventional schedule/entrypoint file was found for "
                        "this mechanism -- it could not be paused automatically; "
                        "review it by hand"
                    )
        _append_migration_request(
            operator_project_dir, migration_id, relpath, entrypoint, violations,
            from_version, to_version,
        )
        # (Phase 3 Cut 1, Task B2) Run AFTER _append_migration_request (just above) so
        # the pending-migration queue already carries this mechanism's entry when
        # reconcile_state checks it -- otherwise its "not accepted, nothing queued yet"
        # branch would see no migration open and skip ensuring the paused marker this
        # same pass just wrote. See _reconcile_lifecycle_state_best_effort's docstring.
        if lifecycle_canonical_id:
            _reconcile_lifecycle_state_best_effort(
                operator_project_dir, build_repo_root, lifecycle_canonical_id)
        mechanisms.append(MechanismReport(
            mechanism_id=mechanism_id,
            writer_relpath=relpath,
            violation_summaries=[f"{v.kind}:{v.lineno}" for v in violations],
            entrypoint_relpath=entrypoint,
            paused=paused,
            pause_note=note,
            carries_read_outputs=carries_read_outputs,
            separate_readonly_entrypoint=separate_readonly_entrypoint,
            entangled_read_outputs=entangled_read_outputs,
            orchestrator_routed=orchestrator_routed,
            state=state,
            paused_op_kinds=paused_op_kinds,
        ))

    # THE REACH PASS, and it runs on EVERY reconcile rather than only when
    # something was flagged. A wrapper paused by an earlier version -- including
    # one whose writer has since been deleted or quarantined, so the scanner loop
    # above never reaches it -- is exactly the population whose suppressed runs went
    # unreported nine days running. Driven by the declared pause records, not by
    # this pass's findings. See ``upgrade_paused_entrypoint_guards``.
    #
    # The REPORT IS KEPT, not discarded. Every wrapper this pass refuses is one that
    # will not report being skipped, and the reason was previously computed and
    # thrown away -- so nobody could learn their tripwire had a hole. It is rendered
    # into the impact notice below.
    tripwire_sweep = upgrade_paused_entrypoint_guards(
        operator_project_dir, build_repo_root)
    tripwire_refusals = list(tripwire_sweep["refused"])
    if tripwire_sweep["scan_error"]:
        # The whole pass could not run. That is not a per-wrapper refusal, and it
        # must not be silent either: it means NOTHING was checked, so nothing can be
        # said about whether any paused wrapper can report being skipped.
        tripwire_refusals.append(_refusal_record(
            "", None, _REFUSED_PASS_NOT_RUN,
            "we could not check any of your paused scheduled jobs for this: "
            f"{tripwire_sweep['scan_error']}"))

    if mechanisms:
        # ONE classification pass, through the SAME classifier the
        # operator's health surface reads, so the notice and the health surface
        # can never disagree about the same file. Runs HERE -- not inside the
        # renderer, and not later alongside the render call below -- for three
        # reasons: every entry the scanner loop queued is already on disk
        # (``_append_migration_request``, in the loop above), which is what the
        # classifier reads; nothing queued AFTER this point is a bespoke writer
        # this classifier has an opinion about, so moving it later would change
        # nothing except the risk of it seeing half-written state; and it keeps
        # ``render_impact_notice`` a pure function of its arguments. Fail-safe --
        # an empty result leaves each ``writer_state`` unset, which renders the
        # pre-existing cautious wording. See ``_writer_states_by_relpath``.
        writer_states = _writer_states_by_relpath(operator_project_dir, build_repo_root)
        for m in mechanisms:
            m.writer_state = writer_states.get(m.writer_relpath, "")

    # (Task 4, F-2) Heal same-id descriptor twins FIRST, before any of the passes below read
    # the descriptor set again -- a corrupted registry (two rows sharing an id) is cleaned up
    # before other scanner-status-independent reconciliation runs against it, rather than after.
    same_id_twins_healed = _heal_same_id_descriptor_twins(operator_project_dir)

    # (Task B2b) Run AFTER the scanner-driven loop above (and its notice) so this pass's own
    # revocations never interfere with — or get shadowed by — the scanner-red handling; see
    # _reconcile_conformant_rebuild_staleness's own docstring for why re-checking an
    # already-scanner-red-reset capability here is a harmless no-op.
    stale_acceptance_reset = _reconcile_conformant_rebuild_staleness(
        operator_project_dir, build_repo_root)

    # (Task B2, F-75) ALSO scanner-status-independent, same reasoning as the pass just
    # above: a fully gate-conformant capability (never scanner-flagged, nothing in
    # `mechanisms`) can still be missing a newly-required adapter evidence predicate.
    # ONE pass over adapter modules, applying every DECLARED migration to each.
    # Membership in the declared set is the only way a migration runs, so a
    # migration nobody remembered to call cannot exist.
    (predicate_stubs_scaffolded,
     adapter_migration_outcomes,
     adapter_targets_blocking_reason) = reconcile_adapter_migrations(
        operator_project_dir, build_repo_root,
        from_version=from_version, to_version=to_version,
    )

    # Which operator adapter modules this pass actually REWROTE. Derived from the
    # migration outcomes rather than re-read off disk, so it names exactly what
    # changed. Load-bearing for the notice below: an edit here moves the
    # capability's implementation_hash and therefore stales any prior acceptance.
    adapter_source_edits = sorted({o.relpath for o in adapter_migration_outcomes
                                   if o.changed})

    # A completed run clears any marker a previous crashed run left behind --
    # otherwise a one-off failure would block the project permanently.
    _clear_reconcile_incomplete(operator_project_dir)

    # THE POST-CONDITIONS. Both run after the migrations, against the end state,
    # so a gap in what they enumerated cannot produce a green upgrade with a
    # broken read path or a capability that can never be proved. Their verdicts
    # are durable and blocking, never a printed note.
    read_provisioner_violations = check_read_provisioner_conformance(
        operator_project_dir)
    record_read_provisioner_conformance(
        operator_project_dir, read_provisioner_violations,
        from_version=from_version, to_version=to_version,
    )
    # (Cut 1.9 Task 1b) The clause-(c) post-condition. UNCONDITIONAL recording,
    # for the same set-reconciled reason as every recorder here: passing an empty
    # list is what clears a previously written entry once the adapter is fixed.
    undo_declaration_violations = check_undo_declaration_conformance(
        operator_project_dir)
    record_undo_declaration_conformance(
        operator_project_dir, undo_declaration_violations,
        from_version=from_version, to_version=to_version,
    )
    # UNCONDITIONAL call: passing None when there is no
    # problem is what CLEARS a previously written entry once the operator has
    # repaired the manifest -- see record_adapter_enrolment_state's own
    # docstring. Guarding this with `if adapter_targets_blocking_reason:` would
    # reintroduce the append-only permanent-block defect this replaces.
    record_adapter_enrolment_state(
        operator_project_dir, adapter_targets_blocking_reason,
        from_version=from_version, to_version=to_version,
    )
    # THE CONTRACT POST-CONDITION, and it is UNCONDITIONAL and outside every loop
    # in this function ON PURPOSE. The nearest pass with a population of its own,
    # `reconcile_adapter_migrations`, carries THREE `return`s before its first loop
    # (measured with `ast`: three Return nodes precede the first For), so a project
    # taking any of them never reaches per-adapter iteration -- while still holding
    # files that carry a stand-in for a kernel function a release just widened. A
    # detection hung off an iteration a project can skip is a detection that
    # silently does not run.
    #
    # AFTER the migration pass, like the two post-conditions above it, so it reads
    # the END STATE: the kernel modules it derives the contract from are the ones
    # now on disk, including any this pass rewrote.
    kernel_call_shape_drift = check_kernel_call_shape_conformance(
        operator_project_dir)

    # WRITE DOWN WHAT THE ONE CLASSIFIER DECIDED about every capability this
    # project declares, so the project's own pre-trial check can read it later.
    # Those two never share a process, so the answer travels on disk.
    #
    # THIS CALL IS WHAT MAKES A SENTENCE IN THAT CHECK TRUE. It refuses a
    # capability whose verdict is missing or no longer matches its code, and it
    # names ONE repair to the operator: have this project updated with the
    # wizard, which records this check. Take this call out and every one of those
    # refusals names a repair that cannot clear it -- a state the operator has no
    # way out of. Reached from both routes that sentence can mean: an
    # `upgrade --apply`, and the standalone `reconcile` command an operator runs
    # themselves after editing a capability, which is the ordinary case (editing
    # a capability invalidates its verdict immediately).
    #
    # UNCONDITIONAL, and not part of any per-file loop. The check it feeds is
    # never not-applicable -- it fires on every project that has no record yet --
    # so a project this pass skipped is a project where every capability is
    # refused. That rules out riding a loop with a population of its own: the
    # adapter-migration pass above returns before its per-adapter loop when the
    # enrolment manifest cannot be read, and a project in exactly that state
    # still declares capabilities that still need recording.
    #
    # AFTER the library files are in place, not before. A verdict is bound to the
    # bytes of the file that runs capabilities, so one recorded before an update
    # replaces that file is stale the moment the update finishes -- and stale
    # reads as refused. The apply delivers that file and returns before this
    # whole pass is called, and this sits after every pass above that rewrites
    # anything, so what is recorded is bound to the end state.
    #
    # The import is deferred into this function because the classifier this
    # reaches imports this module back; binding it at module scope would leave
    # whichever imported first holding a half-built copy of the other.
    from capability_compatibility_record import record_capability_compatibility
    compatibility_outcome = record_capability_compatibility(operator_project_dir)
    # `recorded=False` IS A FAILED PASS, NOT A QUIET SUCCESS: nothing raised, and
    # nothing was written either. Branch on it, or a silent no-op is reported as
    # a completed step. The classifier RAISES when it cannot read which
    # capabilities the project declares -- the recorder catches that and turns it
    # into this outcome, which is what keeps a damaged inventory from taking down
    # a pass whose whole job is to leave the project safe.
    #
    # BOUNDED to projects that declare capabilities, because the check this feeds
    # can only ever refuse a declared one. Unbounded, this reported a problem on
    # every project with no capability kernel -- see `_declares_capabilities` for
    # what that measured. The recorder above still RUNS for every project; what is
    # bounded is what counts as something to tell the operator about.
    capability_compatibility_not_recorded = (
        None if (compatibility_outcome.recorded
                 or not _declares_capabilities(operator_project_dir))
        else compatibility_outcome.operator_message)
    # UNCONDITIONAL for the same set-reconciled reason as the recorder above it:
    # passing None once the check records again is what clears the entry.
    record_capability_compatibility_state(
        operator_project_dir, capability_compatibility_not_recorded,
        from_version=from_version, to_version=to_version,
    )

    # The impact notice is written LAST, after the migration pass, so it can state
    # the re-acceptance consequence of an adapter edit this same pass made. It is
    # written whenever there is something to say -- a scanner-flagged mechanism OR
    # an adapter this pass rewrote. Gating it on `mechanisms` alone meant an
    # upgrade could rewrite an operator's adapter, stale their acceptance, and
    # leave no notice at all. `writer_state` was already stamped above, against
    # the queue state the classifier is meant to read.
    # RUN LAST, so it reads the END STATE: any wrapper this pass paused carries
    # today's guard comment (which makes no such promise), and any wrapper the reach
    # pass rewrote still carries the sentence it was written with, because that
    # rewrite is confined to the record-keeping lines.
    # TWO QUESTIONS, TWO ANSWERS, and conflating them erased a correction.
    #
    #   CONTENT is unconditional: any notice this pass writes names every file that
    #   still holds the sentence. On the standalone `reconcile` entry point the notice
    #   is ONE FIXED PATH that every run overwrites -- so filtering the content by
    #   "already emitted" meant run 2 rewrote the only carrier without it. Measured on
    #   a copy of a real operator project: after run 2, NO notice on disk carried the
    #   correction, the record does not prune, and nothing recovers it. "We emitted it
    #   once" is not "it is present", because the artifact emitted into is overwritable
    #   by this same code.
    #
    #   TRIGGER is bounded: only a file not already named may cause a notice to be
    #   written, or the terminal line to print, ON ITS OWN. That is what keeps an
    #   already-corrected project from reporting "something to review" forever.
    withdrawn_continuity_claim_files = _withdrawn_continuity_claim_files(
        operator_project_dir)
    _already_corrected = set(_corrections_already_emitted(operator_project_dir))
    withdrawn_continuity_claims_newly_named = [
        relpath for relpath in withdrawn_continuity_claim_files
        if relpath not in _already_corrected]

    notice_path: Optional[Path] = None
    # `tripwire_refusals` joins the condition, for the same reason
    # `adapter_source_edits` already did: a paused wrapper that cannot report being
    # skipped is something to say, and gating on `mechanisms` alone would leave a
    # project whose only finding this pass was a refused tripwire with no notice at
    # all -- the refusal reason computed and then dropped, which is what this fixes.
    #
    # A NEWLY-NAMED withdrawn claim joins it for the same reason again, and it is the
    # case that matters most: a project whose scheduled job was paused years ago and
    # has been scanner-quiet ever since has NOTHING else in this condition, and that is
    # exactly the project still holding the false sentence. The already-named ones
    # deliberately do NOT join it -- they ride along in whatever notice gets written,
    # and when none does, the notice that already carries them is the one still on disk.
    #
    # `kernel_call_shape_drift` joins the condition for the same reason again, and
    # its case is the sharpest one yet: a project whose check files carry a stale
    # stand-in can be scanner-quiet, have no adapter rewritten and no wrapper
    # refused, so without it here the ONE finding of the pass would be computed and
    # then dropped -- the identical shape as the refusal reasons that were computed
    # and discarded. It is not written to any durable queue, so this notice is the
    # only artifact that can carry it.
    if (mechanisms or adapter_source_edits or tripwire_refusals
            or withdrawn_continuity_claims_newly_named
            or kernel_call_shape_drift):
        text = render_impact_notice(
            mechanisms, from_version, to_version,
            adapter_source_edits=adapter_source_edits,
            tripwire_refusals=tripwire_refusals,
            withdrawn_continuity_claim_files=withdrawn_continuity_claim_files,
            kernel_call_shape_drift=kernel_call_shape_drift)
        notice_path = write_impact_notice(operator_project_dir, upgrade_id, text)
        # AFTER the notice exists, never before, and it records WHICH notice: the claim
        # the record makes is "this file is named in that notice", which stays checkable
        # if the notice is later deleted.
        try:
            _carrier = Path(notice_path).relative_to(operator_project_dir).as_posix()
        except ValueError:  # pragma: no cover - the notice is written under the project
            _carrier = ""
        _record_corrections_emitted(operator_project_dir,
                                    withdrawn_continuity_claim_files, _carrier)

    return ReconcileResult(
        operator_project_path=str(operator_project_dir),
        from_version=from_version,
        to_version=to_version,
        mechanisms=mechanisms,
        notice_path=str(notice_path) if notice_path else None,
        migration_queue_path=(
            str(operator_project_dir / MIGRATION_QUEUE_REL)
            # `same_id_twins_healed` is deliberately NOT in this condition: that
            # pass writes to security/capability_descriptors.json, never to the
            # migration queue, so pointing at the queue file for it would name
            # the wrong file.
            if (mechanisms or stale_acceptance_reset or predicate_stubs_scaffolded
                or read_provisioner_violations or adapter_targets_blocking_reason
                or undo_declaration_violations
                or capability_compatibility_not_recorded)
            else None
        ),
        stale_acceptance_reset=stale_acceptance_reset,
        predicate_stubs_scaffolded=predicate_stubs_scaffolded,
        same_id_twins_healed=same_id_twins_healed,
        read_provisioner_violations=read_provisioner_violations,
        adapter_enrolment_blocking_reason=adapter_targets_blocking_reason,
        undo_declaration_violations=undo_declaration_violations,
        adapter_source_edits=adapter_source_edits,
        tripwire_refusals=tripwire_refusals,
        withdrawn_continuity_claim_files=withdrawn_continuity_claim_files,
        withdrawn_continuity_claims_newly_named=withdrawn_continuity_claims_newly_named,
        capability_compatibility_not_recorded=capability_compatibility_not_recorded,
        kernel_call_shape_drift=kernel_call_shape_drift,
    )


def render_reconcile_result(result: ReconcileResult) -> str:
    """Short CLI-appended summary (plain language) — the full detail lives in the
    notice file this points at.

    (Task B2b-fix, Important) MUST NOT return "" just because ``result.mechanisms`` is empty:
    a capability can be revoked ONLY via ``stale_acceptance_reset`` (a conformant rebuild that
    stayed scanner-clean the whole time -- see ``_reconcile_conformant_rebuild_staleness``),
    never entering ``mechanisms`` at all. Returning "" in that case would be a SILENT
    switch-off -- the operator's own approved capability just lost its acceptance and nothing
    was ever printed about it. Both sections are rendered (whichever are non-empty); returns ""
    only when NEITHER carries anything to report.

    (This function renders EVERY section that carries something to report. It
    returns "" only when none of them do. A field that does real work to the
    operator's project and renders nothing is a silent switch-off; that has now
    happened three times in this function's history (most recently for
    ``adapter_enrolment_blocking_reason``, populated but never rendered), so the
    guard enumerates
    every field on ``ReconcileResult`` that can carry something to report,
    rather than naming a subset of them: ``mechanisms``, ``stale_acceptance_reset``,
    ``predicate_stubs_scaffolded``, ``read_provisioner_violations``,
    ``same_id_twins_healed``, ``adapter_enrolment_blocking_reason``,
    ``undo_declaration_violations``, ``adapter_source_edits``,
    ``tripwire_refusals``, and ``withdrawn_continuity_claim_files``. If a future field
    is added to ``ReconcileResult`` that a caller can observe, add it here too, in
    both the guard and the render loop below -- not just one.

    ``tripwire_refusals`` is the fourth field to arrive by way of this exact defect:
    it was written to a notice, and in the refusal-only case this function returned
    "" so nothing named the file. A durable record no surface points at is the
    defect the mechanism producing that record exists to close."""
    if not (result.mechanisms or result.stale_acceptance_reset
            or result.predicate_stubs_scaffolded
            or result.read_provisioner_violations
            or result.same_id_twins_healed
            or result.adapter_enrolment_blocking_reason
            or result.undo_declaration_violations
            or result.adapter_source_edits
            # A refused tripwire is observable and durable, so it belongs in this
            # guard. Without it the refusal-only case wrote a notice and returned
            # "" -- the CLI printed nothing, and the record on disk was named by no
            # surface. That is the same invisible-durable-record defect this task
            # exists to close, recurring inside the fix for it, and the FOURTH
            # instance of the class this docstring already enumerates.
            or result.tripwire_refusals
            # FIFTH instance of the same class, and the one where it would have been
            # hardest to notice: on a long-paused, scanner-quiet project this is the
            # ONLY field carrying anything, so without it here the notice would be
            # written and the terminal would print nothing at all.
            #
            # THE NEWLY-NAMED HALF, deliberately, and this is the one documented
            # exception to the enumerate-every-field rule above:
            # `withdrawn_continuity_claim_files` can be non-empty while this returns ""
            # -- that means a correction naming those files was already emitted and
            # nothing else happened this run, so there is nothing new to report and the
            # notice that names them is still on disk. Keying the guard on the wider
            # field instead would print "something to review" on every future reconcile,
            # forever, with nothing the operator can do to clear it.
            or result.withdrawn_continuity_claims_newly_named
            # SIXTH instance of the class this docstring enumerates, and it is
            # joined here BEFORE it can become one: a pass that recorded no
            # structural-compatibility verdict writes a durable blocking entry,
            # and on an otherwise quiet project that entry is the only thing this
            # run produced. Without it in this guard the terminal would print
            # nothing while every capability in the project sits refused.
            or result.capability_compatibility_not_recorded
            # SEVENTH instance of the class this docstring enumerates, and the
            # one with the least margin: this finding is written to NO durable
            # queue, so if it is missing from this guard on an otherwise quiet
            # project, the terminal prints nothing and there is no queue file to
            # fall back on either.
            or result.kernel_call_shape_drift):
        return ""
    call_shape_drift_relpaths = frozenset(
        d.relpath for d in result.kernel_call_shape_drift)
    lines = ["", "Upgrade safety check found something to review:"]
    for m in result.mechanisms:
        # Same two defects as the impact notice, on the surface the
        # operator reads FIRST (this prints at the terminal; the notice is a file
        # they open afterwards). Keeping only one of the two fixed would hand
        # them a contradictory pair. Named by PATH, because the bare filename
        # collides -- two directories can each hold a `runner.py`. And kind-aware,
        # because "queued for rebuild" is false about a test module and about a
        # writer a rebuild cannot clear. See ``_writer_state_of``.
        writer_state = _writer_state_of(m)
        if writer_state == _WRITER_STATE_NON_LIVE:
            # A test module is the ONE case where the mechanical claim below does
            # not apply: nothing of its was switched off and no rebuild is owed.
            # But if its runner wrapper WAS gated, saying "nothing switched off"
            # is a flat contradiction of what the notice tells the operator about
            # the same file -- so mirror the notice's own conditional exactly
            # (see ``_test_file_notice_lines``).
            #
            # And the no-action half is WITHHELD for a file this same pass found
            # a stale call-shape copy in -- mirroring the notice exactly, for the
            # same reason the paused conditional above mirrors it. This surface is
            # read FIRST; telling the operator here that a file needs nothing and
            # then listing it in the notice as needing a change is the
            # contradictory pair this branch already exists to avoid.
            if m.writer_relpath in call_shape_drift_relpaths:
                status = ("a test file -- nothing switched off, but it needs a "
                          "change (see below)")
                if m.paused:
                    status = ("a test file -- it needs a change (see below); the "
                              "script that runs it was switched off as a precaution")
            elif m.paused:
                status = ("a test file -- no action needed; the script that runs it "
                          "was switched off as a precaution")
            else:
                status = "a test file -- nothing switched off, no action needed"
            lines.append(f"  - {m.writer_relpath}: {status}")
            continue
        # For every other file, MECHANICAL and ROUTE are COMPOSED, never
        # substituted: the kind of file it is does not change what this upgrade
        # actually did to it. Letting the kind pre-empt the mechanical half
        # dropped the "paused" signal for an entrypoint-paused writer needing a
        # person -- so the operator lost, on the surface they read FIRST, the fact
        # that an entire scheduled job (its digest and alerts included) had gone
        # dark, while the notice for that same file still told them so.
        caveat = ""
        if m.paused:
            mechanical = "paused"
        elif m.state == "paused_live_write":
            mechanical = "paused (live-write blocked pending migration)"
        elif m.state == "broken_requires_migration":
            # "cannot run as-is" was the same overclaim
            # the impact-notice text already dropped for this state (see the
            # module docstring's note just above) -- import-broken
            # was never actually verified before this label was written. The
            # honest claim, matching the notice: its ability to write outside
            # this project was switched off, not a claim about importability.
            # The ROUTE ("queued for rebuild") used to be welded into this same
            # string, which is what made it impossible to state the mechanical
            # fact without also promising a rebuild.
            mechanical = "external writes switched off"
            # The impact notice carries a caveat for exactly this case: when
            # no op_kind could be resolved (empty paused_op_kinds) NO runtime
            # block was installed, so the switched-off claim is about intent,
            # not about something demonstrably holding the writes. This
            # surface is read FIRST and stated it flatly, so the two surfaces
            # disagreed on whether anything is actually blocking. The caveat
            # travels with the claim now.
            #
            # Spelled out in FULL per state as ONE contiguous string literal
            # each, never assembled around an interpolated verb -- the same
            # reason the notice does it that way (a caveat split across a
            # placeholder is a caveat a verbatim check can no longer see).
            if not m.paused_op_kinds:
                if _restored_when(m) == "fixed":
                    caveat = (
                        " (a runtime block could not be automatically installed "
                        "for it, so do not rely on it being blocked until it is "
                        "fixed)"
                    )
                else:
                    caveat = (
                        " (a runtime block could not be automatically installed "
                        "for it, so do not rely on it being blocked until it is "
                        "rebuilt)"
                    )
        else:
            mechanical = "needs manual review (no schedule found)"
        if writer_state == _WRITER_STATE_NEEDS_PERSON:
            route = "needs a person to look at it"
        elif writer_state == _WRITER_STATE_ACKNOWLEDGED_RISK:
            route = "left as it is, by your own recorded decision"
        else:
            route = "queued for rebuild"
        lines.append(f"  - {m.writer_relpath}: {mechanical} -- {route}{caveat}")
    for canonical_id in result.stale_acceptance_reset:
        lines.append(
            f"  - {canonical_id}: its code changed since you approved it, so its approval "
            "has been switched back off until you try it again and approve it again"
        )
    for remediation in result.predicate_stubs_scaffolded:
        lines.append(
            f"  - {remediation.canonical_id}: a check it was missing has been "
            f"added to {remediation.adapter_relpath} as a placeholder, so it "
            "stays switched off until someone writes the real check")
    for violation in result.read_provisioner_violations:
        if violation.kind == "no_registered_adapter":
            lines.append(
                f"  - {violation.capability_id}: nothing in this project is set "
                "up to talk to the outside system for it, so it cannot run")
        else:
            lines.append(
                f"  - {violation.capability_id}: it cannot look at the outside "
                f"system in read-only mode yet -- the adapter in "
                f"{violation.adapter_relpath} needs a read-only reader added to "
                "it (this is an adapter change, not a rebuild of the capability)")
    for violation in result.undo_declaration_violations:
        if violation.kind == _UNDO_DECLARATION_SUPERSEDED_KIND:
            lines.append(
                f"  - {violation.capability_id}: the note saying its undo puts "
                f"things back exactly as they were is attached to the wrong place "
                f"in {violation.adapter_relpath}, so it cannot be tried out safely "
                "yet (this is an adapter change, not a rebuild of the capability)")
        else:
            lines.append(
                f"  - {violation.capability_id}: nothing records whether its undo "
                f"puts things back exactly as they were, so it cannot be tried out "
                f"safely yet -- the adapter in {violation.adapter_relpath} needs "
                "that checked and recorded (this is an adapter change, not a "
                "rebuild of the capability)")
    for relpath in result.adapter_source_edits:
        # Read FIRST, before the notice file. It has to make the same honest claim
        # the notice does: what landed is the PLACE to record the answer, and the
        # answer is still owed by a person. Saying only "approve it again" here
        # while the notice says otherwise would hand the operator a contradictory
        # pair, which is the specific way this surface has gone wrong before.
        lines.append(
            f"  - {relpath}: this upgrade added the place to record whether undoing "
            "a change puts things back exactly as they were, left as not yet "
            "checked. Someone has to read that undo step and record the answer "
            "before this capability can be tried out or approved -- and any "
            "approval you had already given no longer covers this file")
    for capability_id in result.same_id_twins_healed:
        lines.append(
            f"  - {capability_id}: duplicate entries sharing this id were found "
            "and cleaned up automatically -- nothing for you to do")
    if result.adapter_enrolment_blocking_reason:
        lines.append(
            f"  - the list of adapters you have added "
            f"({_OPERATOR_ADAPTER_MANIFEST_REL}) could not be used this time: "
            f"{result.adapter_enrolment_blocking_reason}")
    if result.capability_compatibility_not_recorded:
        # The recorder's own sentence, repeated as it was written. Re-wording it
        # here would be a second voice on a question this function does not
        # answer, and the repair it names is specific to which of the three
        # things went wrong -- which this function does not know.
        lines.append(f"  - {result.capability_compatibility_not_recorded}")
    for _refusal in result.tripwire_refusals:
        # ONE line per refused wrapper on the surface the operator reads FIRST, so the
        # notice is not the only place this exists -- and it carries the SAME plain
        # sentence the notice does. It used to drop that sentence and keep a
        # reassurance instead, which left the terminal saying only the one thing that
        # was not established, and made the classes that exist BECAUSE they have
        # something specific to say indistinguishable from each other.
        _note = (_refusal.get("operator_note")
                 or _REFUSAL_OPERATOR_NOTES[_REFUSED])
        _subject = (_refusal.get("entrypoint_relpath")
                    or _refusal.get("mechanism_id") or "")
        if _refusal.get("outcome") == _REFUSED_PASS_NOT_RUN or not _subject:
            lines.append(f"  - {_note}")
        else:
            lines.append(f"  - {_subject}: {_note}")
    for _drift in result.kernel_call_shape_drift:
        # ONE line per file, naming the file -- never a count with the list left
        # to the notice. The whole finding is that a reader who is told about
        # "some files" repairs the one they can see; this surface is read first
        # and has to carry the population, not a summary of it.
        lines.append(
            f"  - {_drift.relpath}: this file keeps its own stand-in copy of a "
            "step in the safety system, and that copy no longer matches the real "
            "one. It needs bringing into line, and fixing one file like this does "
            "not fix the others")
    if result.withdrawn_continuity_claims_newly_named:
        # ONE line, not one per file: the notice lists the files. It says what was
        # established -- the sentence is in their files and nothing had checked it --
        # and asks for nothing, because there is nothing here for them to repair.
        #
        # TRIGGERED BY THE NEW ONES, COUNTING WHAT THE NOTICE LISTS. Those differ, and
        # counting the trigger said "one of your own files" while the notice below it
        # listed three. The sentence describes what the reader is about to find, so it
        # counts that; whether it prints at all is still decided by what is new.
        count = len(result.withdrawn_continuity_claim_files)
        where = "one of your own files" if count == 1 else f"{count} of your own files"
        lines.append(
            f"  - an earlier update left a sentence in {where} saying a part that only "
            "reads and reports to you was not affected when a job was paused; nothing "
            "had checked that, and the notice says where the sentence still is")
    if result.notice_path:
        lines.append(f"  See {result.notice_path} for what this means and what happens next.")
    elif result.migration_queue_path:
        # No impact notice was written this pass (nothing scanner-flagged), but a
        # repair task WAS queued (a scaffolded predicate stub, most often) -- point
        # at the durable queue file so this isn't the silent switch-off the
        # docstring above warns about.
        lines.append(f"  See {result.migration_queue_path} for what this means and what happens next.")
    return "\n".join(lines) + "\n"
