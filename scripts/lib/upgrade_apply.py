"""Foundation-bundle merge-apply mutator — turns the plan-only upgrade path into an
apply-capable transaction for the foundation documents.

This is the disk-mutating sibling of the plan-only engine in `upgrade.py`. It
consumes the existing plan-only records (`compute_upgrade_plan` /
`compute_drift_report`) plus the operator's `.wizard/replay-capsule.json`, and
applies a foundation-bundle version bump to an operator project.

Scope (verified, do NOT exceed): a foundation-BUNDLE version bump only changes the
foundation documents the versioned bundle carries (the six template-backed docs the
generator renders for a version). Corpus / scaffold / agent files come from the
shared infra bundle and are NOT changed by a foundation-bundle bump, so they are
left untouched. The merge surface is exactly the foundation docs that
`generator.render_foundation_docs(version, inputs, build_repo_root)` produces and
that the manifest declares as managed.

Safety model (operator is non-technical):
  - REPLAY-CONFORMANCE GATE (fail-closed). Before any write, re-render the CURRENT
    version from the capsule's foundation_doc_inputs and confirm each rendered doc
    hashes identically to the manifest base_hash. If ANY foundation doc fails, the
    whole upgrade is refused — the capsule/manifest/generator are out of sync and
    re-rendering "theirs" cannot be trusted.
  - PER-FILE merge by merge_strategy (no bespoke line-merge engine at v0):
      frozen          -> drift hard-blocks; clean adopts theirs.
      three_way       -> clean (ours==base) adopts theirs; drift writes an overlay
                         sidecar and LEAVES the live file = ours (no git markers).
      operator_review -> always routes theirs to a review sidecar; live file = ours.
      warn_on_drift   -> drift without ack refuses; ack (or no drift) adopts theirs.
    A target template referencing a placeholder KEY absent from the capsule refuses
    the whole upgrade (migration-required; never emit a raw `{{...}}`).
  - TRANSACTION. Snapshot-backup the touched files + the whole `.wizard/` to
    `.wizard/backups/pre-<target>/`; stage every write to a temp dir; re-hash the
    staged bytes (post-validation); per-file atomic os.replace into the live tree;
    touch ONLY declared managed + control files. On any staged-validation failure,
    restore from backup and refuse (no live writes survive).
  - Standing auto-approval stays fully disabled; every apply is operator-explicit.

Stdlib-only, pip-install-free (operator/runtime path). No PyYAML, no third-party
deps; the build-side render-contract validator (which imports PyYAML) is NOT on
this path — post-validation re-hashes the staged bytes instead.
"""

import difflib
import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from bundle_templates import (  # type: ignore
    PER_AGENT_FILES,
    contract_for_project,
    read_bundle_template,
    derive_scaffold_render_inputs,
    resolve_bundle_scoped_closure,
    wizard_subroot,
    _bundle_dir,
    BundleTemplateError,
)
from scaffold_emitter import _default_scaffold_inputs  # type: ignore
from generator import render_foundation_docs  # type: ignore
from replay_capsule import REPLAY_CAPSULE_REL, capsule_supports_operating_replay  # type: ignore
from section_merge import section_three_way_merge  # type: ignore
from upgrade import (  # type: ignore
    MERGE_STRATEGY_CONTROL_PLANE_REFRESH,
    MERGE_STRATEGY_FROZEN,
    MERGE_STRATEGY_OPERATOR_REVIEW,
    MERGE_STRATEGY_THREE_WAY,
    MERGE_STRATEGY_WARN_ON_DRIFT,
    TIER_MAJOR_BREAKING,
    EngineDirectoryBoundaryError,
    UpgradeError,
    check_engine_compatibility,
    classify_tier,
    find_bundle_entry,
    find_migration_entry,
    load_migration_manifest,
    normalize_for_content_hash,
    resolve_bundle_dir,
    resolve_merge_strategy,
    sha256_bytes,
    sha256_file,
    target_escapes_engine_dir,
)
from upgrade_ledger_epoch import (  # type: ignore
    ledger_epoch_refusal_sentence,
    survey_ledger_epoch,
)


def _content_hash(text: str) -> str:
    """`sha256:`-prefixed hash of the CONTENT-normalized text (write-only
    foundation_schema_version value blanked). Used for change-detection + drift, NOT
    for the replay-conformance gate (which stays on the full-file base_hash)."""
    return "sha256:" + sha256_bytes(normalize_for_content_hash(text).encode("utf-8"))


# ===== Result classification =====

APPLY_RESULT_APPLIED = "applied"      # all touched files adopted theirs cleanly
APPLY_RESULT_PARTIAL = "partial"      # some files routed to review (live left = ours)
APPLY_RESULT_REFUSED = "refused"      # no live writes (gate failed / rollback)

# Per-file dispositions.
FILE_ADOPTED = "adopted"              # live file replaced with theirs
FILE_MERGED = "merged"               # live replaced with a clean section-aware 3-way merge
FILE_UNCHANGED = "unchanged"          # theirs == base; nothing to do
FILE_REVIEW = "routed_to_review"      # theirs written to sidecar; live left = ours
FILE_LEFT_OUT = "left_out"            # an agent file the operator removed; stays removed

# Operator-manifest per-file field: the bundle version whose render the LIVE file
# descends from (set to target on clean adopt/merge; left unchanged on a route). The
# lineage guard merges a drifted three_way file ONLY when this == the current version.
LIVE_LINEAGE_VERSION_FIELD = "live_lineage_version"

UPGRADE_REVIEW_DIR_REL = ".wizard/upgrade-review"
BACKUPS_DIR_REL = ".wizard/backups"
UPGRADE_HISTORY_REL = ".wizard/upgrade-history.log"
MANIFEST_REL = ".wizard/manifest.json"

MIGRATION_MANIFEST_JSON_SIDECAR_FILENAME = "migration-manifest.json"


# ===== Control-plane refresh registry =====
# Wizard-authored guidance files whose body comes from a Python control-plane renderer
# (NOT a bundle template) — the contract marks them `source: control_plane` with no
# `template_path`. The copy-write path skips them (no bundle template to read); this
# registry gives the control-plane refresh step the renderer for each, so the operator's
# copy is brought current on upgrade under the drift-safe control_plane_refresh policy.
# One canonical body each; keyed by operator relpath.
def _render_control_plane_body(relpath: str) -> Optional[str]:
    """Return the freshly-rendered body for a control-plane file, or None if the relpath
    is not a known control-plane file (caller skips it)."""
    if relpath == ".wizard/UPGRADING.md":
        from upgrade_scaffold_emitter import render_command_surface  # type: ignore
        return render_command_surface()
    # NOTE: `.wizard/update-source.json` is intentionally NOT refreshed on upgrade. It is
    # delivered once at emit (`upgrade_scaffold_emitter.emit_update_source`) and is thereafter
    # operator/system runtime state: its static fields (origin owner/repo/branch) never change,
    # and its one dynamic field — `last_known_good_commit` — is written by the system on every
    # verified self-update. Re-rendering the default body (LKG unset) here made the live pin
    # look "drifted" against the recorded baseline on EVERY upgrade, routing it to review as
    # noise (and demoting the result to `partial`) even though nothing was wrong. Returning None
    # leaves it entirely to the operator/system, matching how the engine's other runtime-state
    # files (e.g. `.wizard/update-resolution.json`) are never upgrade-managed.
    return None


class UpgradeApplyError(UpgradeError):
    """Raised when the apply transaction cannot proceed for a reason the caller
    should surface verbatim (refusal). Carries an actionable, operator-readable
    message. The CLI translates this to a non-zero exit code."""


@dataclass
class FileDecision:
    """Per-file apply decision."""
    relpath: str
    merge_strategy: str
    disposition: str            # FILE_ADOPTED | FILE_UNCHANGED | FILE_REVIEW
    drifted: bool
    note: str = ""
    review_paths: List[str] = field(default_factory=list)


@dataclass
class UpgradeApplyResult:
    """Outcome of apply_upgrade."""
    operator_project_path: str
    from_version: str
    to_version: str
    classification: str         # applied | partial | refused
    decisions: List[FileDecision] = field(default_factory=list)
    refusal_reason: str = ""
    backup_dir: str = ""
    upgrade_id: str = ""
    files_written: List[str] = field(default_factory=list)
    files_in_review: List[str] = field(default_factory=list)
    files_merged: List[str] = field(default_factory=list)
    files_left_out: List[str] = field(default_factory=list)
    # The classified merge surface sourced from the TARGET contract. Carries the
    # new/collision/dropped/needs-capsule files the foundation-doc loop alone never saw.
    # The copy-write path for `new` files is a follow-on task.
    surface: List["SurfaceEntry"] = field(default_factory=list)

    @property
    def applied(self) -> bool:
        return self.classification == APPLY_RESULT_APPLIED

    @property
    def refused(self) -> bool:
        return self.classification == APPLY_RESULT_REFUSED


# ===== Capsule loading =====

def load_replay_capsule(operator_project_dir: Path) -> Dict[str, Any]:
    """Load + minimally validate the operator project's `.wizard/replay-capsule.json`.

    Fail-closed: the apply path cannot run a faithful replay without the capsule,
    so its absence / malformation is a refusal."""
    path = operator_project_dir / REPLAY_CAPSULE_REL
    if not path.exists():
        raise UpgradeApplyError(
            f"replay capsule not found at {path}; the upgrade cannot re-render this "
            "system's foundation documents without it. (It is written when the system "
            "is first set up and is local-only by default.) Cannot apply."
        )
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise UpgradeApplyError(f"replay capsule at {path} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise UpgradeApplyError(f"replay capsule at {path} must be a JSON object")
    inputs = data.get("foundation_doc_inputs")
    if not isinstance(inputs, dict):
        raise UpgradeApplyError(
            f"replay capsule at {path} missing a `foundation_doc_inputs` object; "
            "cannot re-render foundation documents. Cannot apply."
        )
    return data


# ===== Foundation-doc render surface =====

def _foundation_managed_entries(manifest: Dict[str, Any], relpaths: List[str]) -> Dict[str, Dict[str, Any]]:
    """Return the manifest managed_files entries for the given foundation-doc
    relpaths. A foundation doc the render surface produces but the manifest does
    not declare as managed is skipped (e.g. an operator-authored stub that carries
    no template). Returns {relpath: meta}."""
    files_block = manifest.get("managed_files") or manifest.get("files") or {}
    out: Dict[str, Dict[str, Any]] = {}
    for rel in relpaths:
        meta = files_block.get(rel)
        if isinstance(meta, dict):
            out[rel] = meta
    return out


def _render_version(version: str, inputs: Dict[str, Any], build_repo_root: Path,
                    *, asset_closure=None) -> Dict[str, str]:
    """Render the foundation docs for a version. Returns {operator_relpath: content}.

    A target template referencing a placeholder KEY absent from `inputs` raises a
    GeneratorError inside render_foundation_docs; the caller translates that to a
    fail-closed refusal (migration-required; never emit a raw placeholder).

    `asset_closure=None` resolves from the VERSION rather than staying ambient: a bundle
    that carries its own maintained assets is read from its own tree, and one that does
    not falls back exactly as before. An explicitly-passed closure WINS -- historical
    recovery hands one in deliberately, and letting the version's own copies replace it
    would render the wrong bytes while still reporting a verified reconstruction."""
    if asset_closure is None:
        asset_closure = resolve_bundle_scoped_closure(version, build_repo_root)
    records = render_foundation_docs(version, inputs, build_repo_root,
                                     asset_closure=asset_closure)
    return {rec.operator_relpath: rec.content for rec in records}


_OL_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")


def _render_operating_layer(
    version: str,
    relpaths: List[str],
    *,
    capsule: Dict[str, Any],
    capsule_inputs: Dict[str, Any],
    project_name: str,
    build_repo_root: Path,
    asset_closure=None,
) -> Dict[str, str]:
    """Render the operating-layer `render_kind:render` files (NOT the classic foundation
    docs) for `version`, byte-faithfully reproducing what the emitter produced.

    This is the CANONICAL operating-layer render used both for the conformance-gate
    "reproduce CURRENT" check and step 4c's "render THEIRS". It assembles the FULL input
    set the emitter used:

      - scaffold/root render files: re-derived DERIVED inputs (defaults + corpus block +
        autonomy body + resolved model tiers + rules-library body) from the relevant
        bundle/corpus/registry, overlaid with the capsule's PERSISTED inputs
        (foundation_doc_inputs + operating.resolved_scaffold_inputs). Then the bundle's
        deterministic target-hook injection post-pass is replayed over the rendered tree —
        exactly the emitter's step-5 transform.
      - agent-layer render files: the capsule's `operating.by_relpath[rel]` map, used as
        recorded, except that a bundle whose tier file opts in has each agent's MODEL
        re-resolved from its recorded tier (`refresh_agent_models`).

    Fail-closed: a placeholder key that resolves nowhere raises UpgradeApplyError (the
    capsule/bundle are out of sync; never emit a raw `{{...}}`). The capsule-only
    substitution this replaces is the operating-layer-upgrade delivery gap — persisted
    inputs alone leave DERIVED placeholders unresolved.

    Returns {relpath: rendered content}. Stdlib-only / pip-free.
    """
    from corpus_emitter import inject_target_hooks  # type: ignore

    # Same rule as the foundation leg, and deliberately the SAME function: the version is
    # the key, so the two legs cannot drift apart the way a separately-passed closure
    # argument could across this module's several base-render call sites.
    if asset_closure is None:
        asset_closure = resolve_bundle_scoped_closure(version, build_repo_root)
    operating_block = capsule.get("operating") if isinstance(capsule, dict) else None
    by_relpath: Dict[str, Dict[str, str]] = {}
    persisted_scaffold: Dict[str, str] = {}
    if isinstance(operating_block, dict):
        _rsi = operating_block.get("resolved_scaffold_inputs") or {}
        if isinstance(_rsi, dict):
            persisted_scaffold = {k: str(v) for k, v in _rsi.items()}
        _byr = operating_block.get("by_relpath") or {}
        if isinstance(_byr, dict):
            by_relpath = {
                k: {kk: str(vv) for kk, vv in v.items()}
                for k, v in _byr.items()
                if isinstance(v, dict)
            }

    system_shape = str(capsule.get("system_shape", "")) if isinstance(capsule, dict) else ""
    # Keyed on the VERSION being rendered, like everything else here: a bundle released
    # before the opt-in still reproduces the recorded model strings.
    from agent_emitter import refresh_agent_models  # type: ignore
    from bundle_templates import _closure_path  # type: ignore
    from model_tiers import agent_models_follow_tiers, load_model_tiers  # type: ignore
    _tiers_dir = _closure_path(asset_closure, "model_tiers_dir")
    if by_relpath and agent_models_follow_tiers(system_shape, registry_dir=_tiers_dir):
        by_relpath = refresh_agent_models(
            by_relpath, load_model_tiers(system_shape, registry_dir=_tiers_dir))
    # Re-derived base map for the scaffold/root render files (NOT agent files), assembled
    # from the TARGET bundle's deterministic derivations + the capsule's persisted inputs.
    scaffold_base = derive_scaffold_render_inputs(
        system_shape=system_shape,
        foundation_doc_inputs=dict(capsule_inputs),
        project_name=project_name,
        target_version=version,
        build_repo_root=build_repo_root,
        asset_closure=asset_closure,
    )
    # Persisted scaffold inputs are layered on top (they are persisted, not derived).
    scaffold_inputs = dict(scaffold_base)
    scaffold_inputs.update(persisted_scaffold)

    import tempfile
    out: Dict[str, str] = {}
    with tempfile.TemporaryDirectory() as _td:
        staging = Path(_td)
        # The shim carries only what inject_target_hooks reads (system_shape).
        from bundle_templates import _DerivationShim  # type: ignore
        shim = _DerivationShim(system_shape, dict(capsule_inputs))
        scaffold_relpaths: List[str] = []
        for rel in relpaths:
            try:
                template_text = read_bundle_template(version, rel, build_repo_root)
            except BundleTemplateError as e:
                raise UpgradeApplyError(
                    f"cannot read the target bundle template for operating-layer file "
                    f"{rel!r}: {e}. No files were changed."
                ) from e
            if rel in by_relpath:
                # Agent-layer file: the capsule's resolved dict carries the persisted
                # per-agent substitutions.  New template placeholders added by later
                # bundle versions are not in old capsules; supplement with scaffold
                # defaults so the upgrade does not refuse on a missing key that has a
                # safe empty default (e.g. OPERATOR_OUTPUT_POINTER, added in v0.7.0).
                # Capsule-stored values always win over the defaults.
                sub_inputs = dict(_default_scaffold_inputs())
                sub_inputs.update(by_relpath[rel])
            else:
                sub_inputs = scaffold_inputs
            missing_keys: List[str] = []

            def _replace(m: "re.Match", _sub=sub_inputs, _missing=missing_keys) -> str:
                key = m.group(1)
                if key not in _sub:
                    _missing.append(key)
                    return m.group(0)
                return _sub[key]

            rendered = _OL_PLACEHOLDER_RE.sub(_replace, template_text)
            if missing_keys:
                raise UpgradeApplyError(
                    f"the target bundle template for {rel!r} references placeholder(s) "
                    f"{sorted(set(missing_keys))} that could not be resolved from the "
                    f"recorded setup values or the target bundle. A setup-record (capsule) "
                    f"upgrade may be required. No files were changed."
                )
            sp = staging / rel
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(rendered, encoding="utf-8")
            if rel not in by_relpath:
                scaffold_relpaths.append(rel)

        # Replay the emitter's deterministic target-hook injection post-pass over the
        # staged tree (the hooks are corpus-derived from the bundle, not operator input).
        # This is the same transform the emitter runs at step 5, so the re-rendered bytes
        # match the emitted file exactly.
        inject_target_hooks(shim, staging)

        for rel in relpaths:
            out[rel] = (staging / rel).read_text(encoding="utf-8")
    return out


def _inject_hooks_for_copy_file(
    relpath: str, content: str, capsule: Dict[str, Any], build_repo_root: Path
) -> str:
    """Replay the bundle's deterministic target-hook injection for a single copy-kind
    file. The emitter injects corpus hooks (OP-… cross-reference regions) into hook-target
    files AFTER copying them, so the emitted bytes = template + hook region. Reproduce that
    here so a hook-target copy file's `theirs` matches what was emitted (otherwise drift
    detection false-positives on an unchanged file).

    Non-hook-target files are returned unchanged (inject_target_hooks skips them).
    Stdlib-only / pip-free; corpus hooks are bundle-derived, not operator input."""
    from corpus_emitter import inject_target_hooks  # type: ignore
    from bundle_templates import _DerivationShim  # type: ignore

    system_shape = str(capsule.get("system_shape", "")) if isinstance(capsule, dict) else ""
    fdi = capsule.get("foundation_doc_inputs") if isinstance(capsule, dict) else {}
    shim = _DerivationShim(system_shape, dict(fdi) if isinstance(fdi, dict) else {})
    import tempfile
    with tempfile.TemporaryDirectory() as _td:
        staging = Path(_td)
        sp = staging / relpath
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(content, encoding="utf-8")
        inject_target_hooks(shim, staging)
        return sp.read_text(encoding="utf-8")


# ===== Merge-surface computation + classification =====
#
# The merge surface MUST be sourced from the TARGET bundle's
# managed-artifacts contract (system-artifacts.json, delivery=="wizard"), NOT from
# what the CURRENT version happens to render. A system whose current bundle predates
# the operating layer (e.g. estate on v0.4.0) renders only foundation docs; sourcing
# the surface from that render silently drops every operating-layer file the target
# adds, so the upgrade reports `applied` while delivering nothing. Sourcing from the
# target contract is what lets a `new` file in the target be seen + staged.

# Surface entry classification.
SURFACE_NEW = "new"                  # in target, not in operator manifest/disk -> stage for create
SURFACE_MODIFIED = "modified"        # in both; content or render differs
SURFACE_UNCHANGED = "unchanged"      # in both; identical
SURFACE_DROPPED = "dropped"          # in manifest, not in target contract
SURFACE_COLLISION = "collision"      # `new` target path, but an UNMANAGED file already on disk
SURFACE_NEEDS_CAPSULE = "needs_capsule_upgrade"  # render-kind operating file, v1 capsule can't replay

# Render kinds (from the contract).
RENDER_KIND_RENDER = "render"
RENDER_KIND_COPY = "copy"

CONTRACT_BASENAME = "system-artifacts.json"


@dataclass
class SurfaceEntry:
    """One file on the computed merge surface."""
    relpath: str
    classification: str          # SURFACE_* above
    render_kind: str             # render | copy | "" (foundation-doc-from-render / dropped)
    merge_strategy: str
    in_manifest: bool
    on_disk: bool
    reason: str = ""             # operator-facing note (collision / needs-capsule / dropped)


def _load_target_contract(target_bundle_dir: Path) -> Optional[Dict[str, Any]]:
    """Load the target bundle's managed-artifacts contract, or None if the target is a
    foundation-only bundle (no system-artifacts.json). Stdlib-only; this is the
    operator/runtime path so it does NOT import the PyYAML-backed build validator."""
    contract_path = target_bundle_dir / CONTRACT_BASENAME
    if not contract_path.is_file():
        return None
    try:
        return json.loads(contract_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise UpgradeApplyError(
            f"the target version's managed-artifacts contract at {contract_path} is not "
            f"valid JSON: {e}. Cannot apply."
        ) from e


def _manifest_managed_relpaths(manifest: Dict[str, Any]) -> set:
    block = manifest.get("managed_files") or manifest.get("files") or {}
    return set(block.keys()) if isinstance(block, dict) else set()


def _capability_descriptor_backfill_relpath(
    current_version: str, build_repo_root: Path, manifest: Dict[str, Any],
) -> Optional[str]:
    """The managed relpath of the CURRENT bundle's `render_kind:render` wizard-delivery
    artifact whose persisted inputs include CAPABILITY_DESCRIPTORS_JSON, if the current
    bundle's contract declares one AND the manifest already manages it. None if the
    current bundle predates the descriptor contract (no such contract entry) or the
    manifest does not (yet) manage that relpath (nothing recorded to conform against)."""
    contract = _load_target_contract(_bundle_dir(current_version, build_repo_root).resolve())
    if not contract:
        return None
    managed = _manifest_managed_relpaths(manifest)
    import capability_descriptor_registry as cdr  # type: ignore  # sibling under lib/
    for entry in contract.get("artifacts", []):
        if entry.get("delivery") != "wizard" or entry.get("render_kind") != RENDER_KIND_RENDER:
            continue
        persisted = (entry.get("inputs") or {}).get("persisted") or []
        if cdr.EMIT_FIELD not in persisted:
            continue
        rel = entry.get("relpath")
        if rel and rel in managed:
            return rel
    return None


def _backfill_capsule_capability_descriptors(
    capsule: Dict[str, Any],
    capsule_inputs: Dict[str, Any],
    current_version: str,
    build_repo_root: Path,
    manifest: Dict[str, Any],
) -> None:
    """Read-side JIT repair for a capsule emitted before the upstream-hydration fix
    (agent_emitter.ensure_capability_descriptor_emit_field) landed: a v0.10.0..v0.13.1
    -era v2 capsule's foundation_doc_inputs never carried CAPABILITY_DESCRIPTORS_JSON
    (nothing had ever computed it INTO the capsule — only the descriptor emitter
    computed it inline, for its own output only), so its FIRST apply refused at the
    replay-conformance gate re-rendering security/capability_descriptors.json. This is
    the durable general fix for the estate of ALREADY-emitted projects; a fresh emit
    from the fixed engine never needs it (the key is already hydrated at emit time, so
    the "already present" gate below makes this a true no-op for it).

    Precisely gated (never fires outside its narrow lane): a v2 (operating-replay
    -capable) capsule, the CURRENT bundle's contract carries a `render_kind:render`
    wizard artifact whose persisted inputs list the key, the manifest manages that
    relpath, AND the key is absent/blank in `capsule_inputs`.

    Mutates `capsule_inputs` IN PLACE, IN MEMORY ONLY — this never rewrites the
    on-disk capsule (a capsule migration write is a separate, deliberate flow; see
    upgrade_migrate.py). The derived value is NOT trusted blindly: callers run the
    EXISTING replay-conformance base_hash check immediately after this, so a
    producer-drifted old capsule (the descriptor producer's engine-side
    OPERATION_CONTRACTS registry changed since the capsule's original bundle was cut)
    still fails closed with the gate's own plain-language refusal. This function only
    makes the attempt — it never itself decides pass/fail."""
    if not capsule_supports_operating_replay(capsule):
        return  # v1 capsule: operating-layer replay is never attempted at all (existing behavior)
    import capability_descriptor_registry as cdr  # type: ignore  # sibling under lib/
    from dependency_projection import IDENTITY_FIELD  # type: ignore
    existing = capsule_inputs.get(cdr.EMIT_FIELD)
    if existing is not None and str(existing).strip():
        return  # already present (a freshly-hydrated capsule, or a prior backfill) -- no-op
    rel = _capability_descriptor_backfill_relpath(current_version, build_repo_root, manifest)
    if rel is None:
        return  # current bundle predates the descriptor contract, or not (yet) managed
    identity_json = capsule_inputs.get(IDENTITY_FIELD) or "[]"
    capsule_inputs[cdr.EMIT_FIELD] = cdr.render_initial_descriptor_set_json(str(identity_json))


def compute_merge_surface(
    manifest: Dict[str, Any],
    target_contract: Optional[Dict[str, Any]],
    base_rendered: Dict[str, str],
    theirs_rendered: Dict[str, str],
    operator_project_dir: Path,
    capsule: Dict[str, Any],
) -> List[SurfaceEntry]:
    """Compute the upgrade merge surface from the TARGET bundle's contract.

    Surface = union(base_rendered keys, theirs_rendered keys, target wizard-delivery
    relpaths). Foundation docs flow through base/theirs render; copy-artifacts +
    operating-layer render files come from the contract. Each file is classified:

      new        -> in target contract, not in the operator manifest AND not on disk.
                    UNLESS an UNMANAGED file already exists at that path -> collision
                    (refuse/sidecar, never silently adopt/overwrite).
      modified   -> in both manifest and target; content/render differs (best-effort
                    for render-from-foundation files where we have theirs text).
      unchanged  -> in both; identical (or no signal to call it modified).
      dropped    -> in the manifest, not in the target contract / not rendered by target.
      needs_capsule_upgrade -> a render-kind operating-layer file whose `theirs` needs
                    the capsule's operating block, but the capsule is v1 (no operating
                    block). Surfaced + skipped with a reason; NOT a crash (a follow-on task upgrades
                    the capsule; this is graceful handling only).

    This function does NOT write anything. The actual copy-write path for new/copy
    files is a follow-on task; this is surface + classification only.
    """
    managed = _manifest_managed_relpaths(manifest)

    # Target wizard-delivery contract entries (relpath -> entry). Foundation-only
    # target (no contract) => empty; the surface then reduces to the rendered docs,
    # i.e. the pre-existing behavior (graceful).
    target_entries: Dict[str, Dict[str, Any]] = {}
    if target_contract:
        for entry in target_contract.get("artifacts", []):
            if entry.get("delivery") != "wizard":
                continue
            rel = entry.get("relpath")
            if rel:
                target_entries[rel] = entry

    operating_replay_ok = capsule_supports_operating_replay(capsule)

    # Foundation-doc render files (those produced by render_foundation_docs) are the
    # set we have rendered text for. The contract may mark a foundation doc render-kind
    # "render" too; we treat any relpath present in theirs_rendered/base_rendered as a
    # foundation-doc render file (replay handled by the existing engine, no operating
    # block needed).
    rendered_relpaths = set(base_rendered) | set(theirs_rendered)

    surface_relpaths = rendered_relpaths | set(target_entries) | managed
    out: List[SurfaceEntry] = []

    for rel in sorted(surface_relpaths):
        entry = target_entries.get(rel)
        in_target = rel in target_entries or rel in theirs_rendered
        in_manifest = rel in managed
        disk_path = operator_project_dir / rel
        on_disk = disk_path.exists()
        render_kind = str(entry.get("render_kind", "")) if entry else ""
        # Shared resolver (Fork 1(c)): target-contract precedence, then the manifest's
        # recorded strategy — the SAME function the plan/drift-report uses, so the apply
        # and the operator-facing plan can never diverge on what will happen to a file.
        _meta_strategy = ""
        if in_manifest:
            meta = (manifest.get("managed_files") or manifest.get("files") or {}).get(rel, {})
            _meta_strategy = str(meta.get("merge_strategy", ""))
        strategy = resolve_merge_strategy(entry, _meta_strategy, default="")

        # DROPPED: managed by the operator, but the target no longer carries it.
        if in_manifest and not in_target:
            out.append(SurfaceEntry(
                rel, SURFACE_DROPPED, render_kind, strategy, in_manifest, on_disk,
                reason="the new version no longer carries this file; left in place"))
            continue

        # In target. Decide new vs modified/unchanged.
        is_foundation_render = rel in rendered_relpaths
        if not in_manifest:
            # The operator does not manage this file yet -> NEW (or a collision).
            if on_disk:
                # An unmanaged file already exists here -> never silently overwrite.
                out.append(SurfaceEntry(
                    rel, SURFACE_COLLISION, render_kind, strategy, in_manifest, on_disk,
                    reason="a file already exists at this path that the system does not "
                           "manage; the new version was NOT applied over it"))
                continue
            # Render-kind operating-layer file needing the capsule operating block, but
            # the capsule is v1 -> surface as needing a capsule upgrade, do not crash.
            if (render_kind == RENDER_KIND_RENDER
                    and not is_foundation_render
                    and not operating_replay_ok):
                out.append(SurfaceEntry(
                    rel, SURFACE_NEEDS_CAPSULE, render_kind, strategy, in_manifest, on_disk,
                    reason="this new file is built from recorded setup values that this "
                           "system's setup record does not yet carry; it will be available "
                           "after the setup record is upgraded"))
                continue
            out.append(SurfaceEntry(
                rel, SURFACE_NEW, render_kind, strategy, in_manifest, on_disk))
            continue

        # In both manifest and target. For foundation-doc render files we have theirs
        # text and can detect modification by content hash; for contract-only files we
        # lack rendered theirs here (produced by a follow-on task), so default to unchanged-with-signal.
        if is_foundation_render and rel in theirs_rendered and rel in base_rendered:
            differs = (_content_hash(theirs_rendered[rel]) != _content_hash(base_rendered[rel]))
            out.append(SurfaceEntry(
                rel,
                SURFACE_MODIFIED if differs else SURFACE_UNCHANGED,
                render_kind, strategy, in_manifest, on_disk))
        else:
            out.append(SurfaceEntry(
                rel, SURFACE_UNCHANGED, render_kind, strategy, in_manifest, on_disk,
                reason="copy/operating-layer file; disposition computed by the per-file "
                       "engine (write path is a follow-on task)"))
    return out


# ===== Target-change set (READ-ONLY; consumed by the plan path) =====
#
# The upgrade PLAN must show the operator what the TARGET version changes — the
# artifacts the target bundle ADDS or MODIFIES versus the operator's current
# installed version — NOT the operator's local drift. This is the complement of the
# drift report ("your local changes"): the change set is "what the new version
# changes for you, and why".
#
# It is computed by REUSING the apply engine's surface computation read-only:
#   - render the CURRENT version (base) and the TARGET version (theirs) for the
#     classic foundation docs (_render_version);
#   - render the CURRENT + TARGET operating-layer render-kind files
#     (_render_operating_layer) so a modified operating doc (e.g.
#     operating_discipline.md) is detected by content hash, not silently dropped;
#   - read the TARGET bundle template for each copy-kind file (+ replay the
#     deterministic hook injection) so a modified/new copy file (e.g. a new
#     health-check skill) is detected;
#   - classify each surface entry new / modified / unchanged.
#
# It performs NO writes and mutates nothing on disk. It is fail-soft: a v1 capsule
# that cannot replay the operating layer degrades to "" (the caller treats that as
# an empty change set + the drift report still shows) rather than refusing.


@dataclass
class TargetChangeEntry:
    """One artifact the target version adds or modifies vs the current version.

    Read-only planning record; the plan path joins these with the migration-manifest
    benefit text + the operator's drift state to build the operator-facing analysis.

    Fields:
        relpath        -- artifact path inside the operator project
        what           -- "new" | "modified"
        render_kind    -- "render" | "copy"
        merge_strategy -- the file's merge strategy (drives the at-risk label)
        drift_status   -- the operator's local drift on this file (DRIFT_NONE for a
                          new file, or the manifest-derived drift state for a modified
                          one). Drives whether applying touches an operator-edited file.
    """
    relpath: str
    what: str            # "new" | "modified"
    render_kind: str     # render | copy
    merge_strategy: str
    drift_status: str


def _drift_status_for(
    operator_project_dir: Path,
    manifest: Dict[str, Any],
    relpath: str,
) -> str:
    """Operator-local drift status for one managed file (content-hash based), used to
    label whether applying a target change touches a file the operator has edited.
    Returns DRIFT_NONE / DRIFT_DETECTED / DRIFT_MISSING_FILE. A file not in the
    manifest (a brand-new target file) has no recorded baseline -> DRIFT_NONE."""
    from upgrade import DRIFT_NONE, DRIFT_DETECTED, DRIFT_MISSING_FILE  # type: ignore

    files_block = manifest.get("managed_files") or manifest.get("files") or {}
    meta = files_block.get(relpath)
    if not isinstance(meta, dict):
        return DRIFT_NONE
    abs_path = operator_project_dir / relpath
    if not abs_path.exists():
        return DRIFT_MISSING_FILE
    base_content = str(meta.get("base_content_hash", "")) or str(meta.get("base_hash", ""))
    if not base_content.startswith("sha256:"):
        return DRIFT_NONE
    live = abs_path.read_text(encoding="utf-8")
    return DRIFT_NONE if _content_hash(live) == base_content else DRIFT_DETECTED


def compute_target_change_set(
    operator_project_dir: Path,
    target_version: str,
    build_repo_root: Path,
    *,
    registry: Dict[str, Any],
    manifest: Dict[str, Any],
) -> List[TargetChangeEntry]:
    """Compute the read-only set of artifacts the TARGET version adds/modifies vs the
    operator's current version. NO disk writes; mutates nothing.

    Reuses the apply engine's render + surface computation:
      _render_version (foundation docs), _render_operating_layer (operating-layer
      render files), read_bundle_template + _inject_hooks_for_copy_file (copy files),
      compute_merge_surface (new/modified/unchanged classification).

    Fail-soft: if the change set cannot be computed (e.g. a legacy v1 capsule that
    cannot replay the operating layer, or a missing capsule/contract), returns [] so
    the plan still renders (the drift report remains the complementary view). For a
    v2-capsule system this populates the full new+modified set.

    Returns the NEW + MODIFIED entries only (unchanged + dropped are excluded — the
    operator reviews only what changes).
    """
    current_version = str(manifest.get("foundation_bundle_version", ""))
    target_entry = find_bundle_entry(registry, target_version)
    if target_entry is None:
        return []

    try:
        capsule = load_replay_capsule(operator_project_dir)
        capsule_inputs = capsule["foundation_doc_inputs"]
    except UpgradeApplyError:
        # No / malformed capsule -> cannot re-render -> empty change set (fail-soft).
        return []
    # Read-side JIT backfill (in-memory only): repair an already-emitted legacy capsule
    # missing CAPABILITY_DESCRIPTORS_JSON before rendering, so the preview surface
    # matches what apply_upgrade itself will compute. See _backfill_capsule_capability_
    # descriptors for the precise gating + the fail-closed verification that follows
    # (this preview path re-renders below; a bad derivation shows up as a render
    # failure here, same fail-soft handling as any other unresolvable placeholder).
    _backfill_capsule_capability_descriptors(
        capsule, capsule_inputs, current_version, build_repo_root, manifest)

    target_bundle_dir = _bundle_dir(target_version, build_repo_root).resolve()

    # 1. Foundation-doc base + theirs (the classic 6 docs render_foundation_docs produces).
    try:
        base_rendered = _render_version(current_version, capsule_inputs, build_repo_root)
        theirs_rendered = _render_version(target_version, capsule_inputs, build_repo_root)
    except Exception:
        # A placeholder the capsule cannot resolve (e.g. the target adds a question this
        # system never answered) -> degrade to empty (the plan + drift report still show).
        return []

    target_contract = contract_for_project(_load_target_contract(target_bundle_dir), capsule)

    # 2. Compute the surface (new/modified/unchanged per artifact) from the TARGET
    #    contract — the same read-only classification the apply path uses.
    try:
        surface = compute_merge_surface(
            manifest, target_contract, base_rendered, theirs_rendered,
            operator_project_dir, capsule,
        )
    except UpgradeApplyError:
        return []

    foundation_relpaths = set(base_rendered) | set(theirs_rendered)

    # 3. For operating-layer render-kind files + copy-kind files, compute_merge_surface
    #    lacks `theirs` text and defaults them to UNCHANGED-with-signal. Render those
    #    `theirs` here so a genuine modification is detected by content hash. This mirrors
    #    the apply path's step-4b (copy) + step-4c (operating render) `theirs` computation,
    #    but read-only.
    files_block = manifest.get("managed_files") or manifest.get("files") or {}

    # Operating-layer render files that are managed + surviving.
    ol_render_rels = [
        se.relpath for se in surface
        if se.render_kind == RENDER_KIND_RENDER
        and se.relpath not in foundation_relpaths
        and se.classification not in (SURFACE_DROPPED, SURFACE_COLLISION, SURFACE_NEEDS_CAPSULE)
        and se.in_manifest
    ]
    project_name = str(manifest.get("project_name", "")) or str(
        capsule_inputs.get("PROJECT_NAME", "")
    )
    theirs_ol: Dict[str, str] = {}
    if ol_render_rels:
        try:
            theirs_ol = _render_operating_layer(
                target_version, ol_render_rels,
                capsule=capsule, capsule_inputs=capsule_inputs,
                project_name=project_name, build_repo_root=build_repo_root,
            )
        except UpgradeApplyError:
            # Operating layer not replayable (v1 capsule) -> those files stay unclassified
            # for modification (fail-soft); foundation + copy deltas still surface.
            theirs_ol = {}

    # Copy-kind files (with a real bundle template) that are managed + surviving.
    contract_entries_map: Dict[str, Dict[str, Any]] = {}
    if target_contract:
        for _art in target_contract.get("artifacts", []):
            if _art.get("relpath"):
                contract_entries_map[_art["relpath"]] = _art

    from upgrade import DRIFT_NONE  # type: ignore

    out: List[TargetChangeEntry] = []
    for se in surface:
        rel = se.relpath
        cls = se.classification
        if cls in (SURFACE_DROPPED, SURFACE_COLLISION, SURFACE_NEEDS_CAPSULE):
            # Not a clean target add/modify the operator can simply review-and-apply.
            continue

        is_foundation = rel in foundation_relpaths

        if cls == SURFACE_NEW:
            out.append(TargetChangeEntry(
                relpath=rel, what="new",
                render_kind=se.render_kind or RENDER_KIND_COPY,
                merge_strategy=se.merge_strategy,
                drift_status=DRIFT_NONE,
            ))
            continue

        # MODIFIED / UNCHANGED in-manifest entry: decide modified vs unchanged by
        # comparing target `theirs` to the manifest's recorded base_content_hash.
        meta = files_block.get(rel, {}) if isinstance(files_block, dict) else {}
        base_content = str(meta.get("base_content_hash", "")) or str(meta.get("base_hash", ""))

        theirs_text: Optional[str] = None
        if is_foundation and rel in theirs_rendered:
            theirs_text = theirs_rendered[rel]
        elif rel in theirs_ol:
            theirs_text = theirs_ol[rel]
        elif se.render_kind == RENDER_KIND_COPY and rel in contract_entries_map \
                and contract_entries_map[rel].get("template_path") is not None:
            try:
                copy_text = read_bundle_template(target_version, rel, build_repo_root)
                theirs_text = _inject_hooks_for_copy_file(
                    rel, copy_text, capsule, build_repo_root
                )
            except (BundleTemplateError, UpgradeApplyError):
                theirs_text = None

        if theirs_text is None:
            # No `theirs` signal (e.g. control-plane-emitted file, or unrenderable) ->
            # cannot assert a modification; fall back on the surface classification.
            if cls == SURFACE_MODIFIED:
                out.append(TargetChangeEntry(
                    relpath=rel, what="modified",
                    render_kind=se.render_kind or RENDER_KIND_COPY,
                    merge_strategy=se.merge_strategy,
                    drift_status=_drift_status_for(operator_project_dir, manifest, rel),
                ))
            continue

        if base_content.startswith("sha256:") and _content_hash(theirs_text) == base_content:
            continue  # unchanged — not part of the change set

        out.append(TargetChangeEntry(
            relpath=rel, what="modified",
            render_kind=se.render_kind or RENDER_KIND_COPY,
            merge_strategy=se.merge_strategy,
            drift_status=_drift_status_for(operator_project_dir, manifest, rel),
        ))

    out.sort(key=lambda e: e.relpath)
    return out


# ===== Replay-conformance gate =====

def _operating_render_relpaths(
    current_version: str,
    build_repo_root: Path,
    manifest: Dict[str, Any],
    foundation_entries: Dict[str, Dict[str, Any]],
    capsule: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """The managed operating-layer `render_kind:render` relpaths to verify at the
    CURRENT bundle (NOT the classic foundation docs, which the foundation leg covers).
    Identified from the CURRENT bundle's contract (the manifest carries no render_kind),
    intersected with the manifest's managed entries.

    ABSENT CONTRACT -> `[]`, AND THAT IS A DECLARED LEGITIMATE STATE, NOT A FAIL-OPEN. A
    foundation-only bundle has no contract and genuinely has no operating layer to verify.
    Measured over the real registry: 33 of 36 registered bundles carry the contract and 3 do
    NOT (v0.3.0, v0.4.0, v0.5.0). Refusing here would refuse every upgrade for a project
    sitting on one of those three -- a fail-closed check bricking everything because its input
    set was widened by reflex instead of scoped.

    UNREADABLE OR MALFORMED CONTRACT -> REFUSE. That is a different fact: not "there is no
    operating layer" but "we could not establish what it is". Returning `[]` there made the
    conformance gate verify the foundation leg, find nothing to check, and PASS -- silently
    skipping the entire operating layer, against this codebase's own rule that nothing may
    pass by default and silence must refuse. It matters more now than when it was filed: the
    gate's verified render is frozen into the artifact an upgrade merges against, so a silent
    skip yields a base set covering a fraction of the managed surface while reporting a
    complete reconstruction. Safe to refuse, measured: all 33 existing contracts parse, so
    this refuses zero registered versions."""
    contract_path = (wizard_subroot(build_repo_root) / "foundation-bundles"
                     / current_version / CONTRACT_BASENAME)
    if not contract_path.is_file():
        return []
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise UpgradeApplyError(
            f"the current bundle's artifact contract cannot be read: "
            f"{CONTRACT_BASENAME} for {current_version} is present but is not valid JSON "
            f"({exc}). Refusing rather than treating it as a bundle with no operating layer "
            "-- that would skip every operating-layer file silently and report success."
        ) from exc
    except OSError as exc:
        raise UpgradeApplyError(
            f"the current bundle's artifact contract cannot be read: "
            f"{CONTRACT_BASENAME} for {current_version} exists but could not be opened "
            f"({exc}). Refusing rather than treating it as a bundle with no operating layer."
        ) from exc
    contract = contract_for_project(contract, capsule or {})
    managed = _manifest_managed_relpaths(manifest)
    out: List[str] = []
    for entry in contract.get("artifacts", []):
        if entry.get("delivery") != "wizard" or entry.get("render_kind") != RENDER_KIND_RENDER:
            continue
        rel = entry.get("relpath")
        if rel and rel not in foundation_entries and rel in managed:
            out.append(rel)
    return sorted(out)


class ReplayConformanceError(UpgradeApplyError):
    """The replay-conformance gate refused: the recorded build inputs no longer reproduce the
    documents this system was set up with.

    WHY THIS TYPE EXISTS, measured. `UpgradeApplyError` is raised at THIRTY-FOUR distinct sites
    in this module -- migration failures, missing files, engine incompatibility, replay
    mismatches -- and the apply path catches all of them in ONE `except` clause. So "was this
    the conformance refusal?" could not be answered from the type, and the build-side preflight
    answered it by matching the literal string "replay-conformance gate FAILED".

    That was a SECOND SPELLING of this module's own wording, in another file, and it would have
    broken silently the moment the wording moved. `render_closure_recovery.gate_verdict` had
    already declined to become the THIRD, saying so in its own docstring. This type is what lets
    every consumer stop guessing.

    A SUBCLASS, deliberately: every one of those 34 catch sites must keep behaving exactly as
    before. A sibling type would turn a clean refusal into an uncaught exception on the
    operator's own upgrade path -- which is why the additive property has its own test.

    `mismatched_relpaths` carries the failing entries as DATA. A consumer that has to re-parse
    the message to learn which entries failed has re-implemented the message format, which is
    the same second-spelling defect one layer down. Sorted, so the order is deterministic for a
    consumer rather than an artifact of which leg ran first."""

    def __init__(self, message: str, mismatched_relpaths: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.mismatched_relpaths: Tuple[str, ...] = tuple(sorted(mismatched_relpaths))


class ReplayConformanceRender(NamedTuple):
    """The bytes the replay-conformance gate ACTUALLY verified, surfaced rather than discarded.

    WHY THIS EXISTS. The gate re-renders the current version and confirms every managed entry
    reproduces the hash the manifest already recorded -- and then used to throw that render
    away. So whoever needed the merge ancestor produced it a SECOND time, and a second
    production of the ancestor is this family's most-repeated defect shape: there are several
    current-version renders on the apply path, one of them a second merge base whose own
    comment justifies itself by citing THIS gate. Under a recovered closure the gate verifies
    one thing and that render produces another, and the comment stays readable while becoming
    false.

    A DECLARED TYPED RECORD, never a bare tuple: positional access is one refactor away from a
    caller reading the hashes as the content.

    `rendered` is the RAW string per relpath -- deliberately NOT the canonical form the hash is
    taken over. The section-aware merge consumes raw, so surfacing canonical bytes would hand
    every consumer something that agrees with the hash and was never what got verified.

    `recorded_hashes` are the manifest's values AS ALREADY RECORDED. They are carried, never
    recomputed on the way out: the record is the oracle here, and a second derivation of it is
    a second copy of the one decision this gate owns.

    `covered` names exactly what was COMPARED. A relpath that was not compared is absent
    rather than present-and-unverified, because "not compared" must never read as "verified"."""
    rendered: Mapping[str, str]
    recorded_hashes: Mapping[str, str]
    covered: Tuple[str, ...]


def _replay_conformance_check(
    current_version: str,
    capsule_inputs: Dict[str, Any],
    build_repo_root: Path,
    foundation_entries: Dict[str, Dict[str, Any]],
    *,
    capsule: Optional[Dict[str, Any]] = None,
    manifest: Optional[Dict[str, Any]] = None,
    project_name: str = "",
    asset_closure=None,
) -> ReplayConformanceRender:
    """Fail-closed gate: re-render the CURRENT version from the capsule inputs and
    confirm each foundation doc hashes identically to the manifest base_hash.

    Operating-layer leg (when `capsule` + `manifest` are supplied): ALSO re-render the
    current bundle's managed operating-layer `render_kind:render` files through the
    CANONICAL render (capsule persisted inputs + current-bundle-DERIVED inputs +
    target-hook injection) and confirm each reproduces the manifest base_hash. This is the
    symmetric counterpart to step 4c's TARGET render: if the canonical render cannot
    reproduce CURRENT, the merge base it computes for a drifted three_way file is untrusted,
    so the upgrade is refused. (Proven a no-false-fail leg: all current operating render
    files reproduce their recorded base_hash.)

    Uses the SAME hashing scheme the manifest base_hash was produced with:
    `sha256:` + sha256_bytes(rendered.encode("utf-8")). sha256_bytes applies the
    canonical (LF/UTF-8/no-BOM/no-trailing-ws) transform — identical to
    upgrade_scaffold_emitter.build_operator_manifest, which does
    `f"sha256:{sha256_file(...)}"` and sha256_file = sha256 over canonicalize_bytes.

    On ANY mismatch the whole upgrade is refused: the capsule no longer faithfully
    reproduces what was emitted, so re-rendering 'theirs' cannot be trusted."""
    # The closure reaches the FOUNDATION leg here. It is the same object the
    # operating-layer leg receives below, because a base render that used historical
    # assets for one leg and ambient assets for the other would be reproducing a state
    # that never existed.
    #
    # ★ AN INVARIANT FOR WHOEVER WIRES A CLOSURE INTO `apply_upgrade`, written here
    # rather than left to be discovered. This gate's base render and EVERY OTHER
    # current-version render the apply performs must use the SAME closure. Today they
    # cannot disagree, because `apply_upgrade` passes no closure to this gate at all and
    # so all of them run ambient -- verified, not assumed. The instant an apply passes one
    # HERE and not THERE, this gate certifies a merge base the apply will not use, which
    # is this codebase's most-repeated defect shape wearing a new hat.
    #
    # ★★ THE FIRST VERSION OF THIS COMMENT SAID "the apply's OWN base render (step 2)",
    # AND IT WAS ONE CALL SITE SHORT -- found by a cross-vendor round, not by this file.
    # There is a SECOND merge base: the OPERATING-LAYER one, which the section-aware merge
    # uses for a drifted three_way file, and whose own comment justifies itself by saying
    # THIS gate verified it. Under a recovered closure that justification silently becomes
    # false. Enumerate the current-version renders before threading anything:
    #     /usr/bin/grep -n "_render_version(\|_render_operating_layer(" upgrade_apply.py
    # PASS ALL OR NONE. A count is deliberately not written here -- it rots.
    #
    # ★★★ AND THE BETTER ANSWER IS NOT TO NEED THIS INVARIANT AT ALL. Two vendors
    # independently proposed the same replacement: recovery should return the VERIFIED
    # BASE CONTENT rather than a closure path, so every merge-base consumer reads ONE
    # artifact and there is no second render to keep in sync. A shape with no failure mode
    # beats a guard against one. This comment is the bridge until that lands.
    base_rendered = _render_version(current_version, capsule_inputs, build_repo_root,
                                    asset_closure=asset_closure)
    mismatches: List[str] = []
    # What was COMPARED, collected as it happens. Not derived afterwards from the entry set:
    # a relpath that was skipped above would then be reported as verified, which is the one
    # direction that must never happen.
    verified_content: Dict[str, str] = {}
    verified_hashes: Dict[str, str] = {}
    # The failing relpaths as DATA, collected beside the human strings rather than parsed back
    # out of them. `mismatches` carries entries that are NOT relpaths (a whole-leg render
    # failure), which is exactly why the two lists are kept apart.
    mismatched_rels: List[str] = []
    for rel, meta in foundation_entries.items():
        if rel not in base_rendered:
            mismatches.append(f"{rel} (not produced by the current-version render surface)")
            mismatched_rels.append(rel)
            continue
        expected = str(meta.get("base_hash", ""))
        actual = "sha256:" + sha256_bytes(base_rendered[rel].encode("utf-8"))
        if actual != expected:
            mismatches.append(f"{rel} (manifest base_hash != re-rendered hash)")
            mismatched_rels.append(rel)
        else:
            verified_content[rel] = base_rendered[rel]
            verified_hashes[rel] = expected

    # Operating-layer leg: verify the canonical CURRENT render of the managed operating
    # render files reproduces their recorded base_hash (symmetric to step 4c).
    if capsule is not None and manifest is not None:
        ol_rels = _operating_render_relpaths(
            current_version, build_repo_root, manifest, foundation_entries, capsule
        )
        if ol_rels:
            files_block = manifest.get("managed_files") or manifest.get("files") or {}
            try:
                ol_rendered = _render_operating_layer(
                    current_version, ol_rels,
                    capsule=capsule, capsule_inputs=capsule_inputs,
                    project_name=project_name, build_repo_root=build_repo_root,
                    asset_closure=asset_closure,
                )
            except UpgradeApplyError as e:
                mismatches.append(f"operating layer (render failed: {e})")
                ol_rendered = {}
            for rel in ol_rels:
                if rel not in ol_rendered:
                    # Measured unreachable in practice: `_render_operating_layer` assigns a
                    # key for EVERY requested relpath and raises if a staged file is missing,
                    # so the only way here is the `except` above, which has already recorded a
                    # mismatch. Kept as a belt, and it contributes nothing to `covered` --
                    # a relpath that was not compared must not be reported as verified.
                    continue
                expected = str(files_block.get(rel, {}).get("base_hash", ""))
                actual = "sha256:" + sha256_bytes(ol_rendered[rel].encode("utf-8"))
                if actual != expected:
                    mismatches.append(f"{rel} (manifest base_hash != re-rendered hash)")
                    mismatched_rels.append(rel)
                else:
                    verified_content[rel] = ol_rendered[rel]
                    verified_hashes[rel] = expected
    if mismatches:
        raise ReplayConformanceError(
            "replay-conformance gate FAILED: the recorded build inputs no longer "
            "reproduce the foundation documents this system was set up with "
            f"({'; '.join(sorted(mismatches))}). The replay capsule, the manifest, "
            "and the document generator are out of sync, so an upgrade cannot be "
            "applied safely. No files were changed. (This usually means the capsule "
            "or manifest was edited by hand, or the generator changed.)",
            mismatched_relpaths=mismatched_rels,
        )
    # Every relpath below was compared AND matched -- a mismatch raises above, so there is
    # no partial surface to salvage from a failed gate.
    return ReplayConformanceRender(
        rendered=verified_content,
        recorded_hashes=verified_hashes,
        covered=tuple(sorted(verified_content)),
    )


# ===== Diff (plain-language, no git markers) =====

def _unified_diff(ours: str, theirs: str, relpath: str) -> str:
    """A simple unified diff of ours vs theirs. Uses difflib (stdlib). Never emits
    git conflict markers — this is a side-by-side review aid, not a merge result."""
    diff = difflib.unified_diff(
        ours.splitlines(keepends=True),
        theirs.splitlines(keepends=True),
        fromfile=f"{relpath} (your current version)",
        tofile=f"{relpath} (new version)",
    )
    return "".join(diff)


#: The advice about a review folder, in one file beside the copies it is about. It used to be
#: written INTO the saved new version, so taking that version put the advice in the operator's own
#: document -- and the result still did not match the hash the upgrade had recorded for it.
REVIEW_GUIDE_NAME = "READ_ME_FIRST.md"

_REVIEW_GUIDE_INTRO = (
    "# Files this update left for you to look at\n"
    "\n"
    "Your own version of each file below was kept exactly as it was. Nothing in this folder has\n"
    "been applied, and nothing here will be unless you ask for it. Leaving them all alone is fine.\n"
    "\n"
    "For each file there are three copies: `.new` is the new version and nothing else, `.ours` is\n"
    "yours as it was when you updated, and `.diff` shows the differences line by line.\n"
    "\n"
)


def _what_taking_it_whole_would_cost(ours: str, theirs: str) -> str:
    """One sentence per file, counted from the two versions rather than assumed.

    The same advice cannot serve every file: one new version only adds lines, and another resets
    settings its owner had filled in. Blank lines are not counted, since nobody wrote anything in
    them.
    """
    mine, new = ours.splitlines(), theirs.splitlines()
    lost = gained = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, mine, new, autojunk=False).get_opcodes():
        if tag != "equal":
            lost += sum(1 for line in mine[i1:i2] if line.strip())
            gained += sum(1 for line in new[j1:j2] if line.strip())
    if lost:
        lines = "1 line" if lost == 1 else f"{lost} lines"
        return (f"the new version would remove or change {lines} of yours, which may include "
                "settings you filled in. Do not replace your file with it. Copy across only what "
                "you want, or ask your assistant to go through it with you.")
    if gained:
        return ("the new version only adds to yours. Nothing you have would be removed, so you can "
                "take all of it or any part.")
    return "only blank lines differ, so there is nothing here you need."


def _write_review_guide(review_dir: Path, files: Sequence[tuple]) -> str:
    """Write the folder's guide for ``files`` (``(relpath, ours, theirs)``). Returns its relpath."""
    path = review_dir / REVIEW_GUIDE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _REVIEW_GUIDE_INTRO
        + "".join(f"- `{rel}`: {_what_taking_it_whole_would_cost(ours, theirs)}\n"
                  for rel, ours, theirs in files),
        encoding="utf-8")
    return str(path.relative_to(review_dir.parents[2]))


def _write_review_sidecar(
    review_dir: Path,
    relpath: str,
    ours: str,
    theirs: str,
) -> List[str]:
    """Write the review sidecar files for one file. Returns the relpaths written
    (relative to the operator project). Writes:
      <relpath>.new   — theirs, byte for byte and nothing else (see REVIEW_GUIDE_NAME)
      <relpath>.ours  — the operator's current version (for side-by-side)
      <relpath>.diff  — unified diff ours -> theirs
    Never writes git conflict markers into anything."""
    base = review_dir / relpath
    base.parent.mkdir(parents=True, exist_ok=True)
    new_path = base.with_name(base.name + ".new")
    ours_path = base.with_name(base.name + ".ours")
    diff_path = base.with_name(base.name + ".diff")
    new_path.write_text(theirs, encoding="utf-8")
    ours_path.write_text(ours, encoding="utf-8")
    diff_path.write_text(_unified_diff(ours, theirs, relpath), encoding="utf-8")
    proj_root = review_dir.parents[2]  # <proj>/.wizard/upgrade-review/<id> -> <proj>
    return [str(p.relative_to(proj_root)) for p in (new_path, ours_path, diff_path)]


# ===== The transaction =====

def _read_live(operator_project_dir: Path, relpath: str) -> Optional[str]:
    p = operator_project_dir / relpath
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8")


def _snapshot_backup(
    operator_project_dir: Path,
    target_version: str,
    touched_relpaths: List[str],
) -> Path:
    """Snapshot the files that will be touched + the whole `.wizard/` control plane
    into `.wizard/backups/pre-<target>/`. Returns the backup dir.

    `.wizard/` is copied wholesale so the manifest/history/capsule can be restored;
    the touched managed files (foundation docs) are copied under the same relpath."""
    backup_dir = operator_project_dir / BACKUPS_DIR_REL / f"pre-{target_version}"
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    # Back up the whole .wizard/ EXCEPT the backups subtree itself (no recursion).
    wizard_dir = operator_project_dir / ".wizard"
    if wizard_dir.exists():
        dest_wizard = backup_dir / ".wizard"
        shutil.copytree(
            wizard_dir,
            dest_wizard,
            ignore=shutil.ignore_patterns("backups"),
        )
    for rel in touched_relpaths:
        src = operator_project_dir / rel
        if src.exists():
            dest = backup_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    return backup_dir


def _restore_backup(operator_project_dir: Path, backup_dir: Path, touched_relpaths: List[str]) -> None:
    """Restore the touched files + `.wizard/` from a snapshot backup."""
    backup_wizard = backup_dir / ".wizard"
    if backup_wizard.exists():
        live_wizard = operator_project_dir / ".wizard"
        # Restore each backed-up control file in place (do not blow away backups/).
        for p in backup_wizard.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(backup_wizard)
            dest = live_wizard / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    for rel in touched_relpaths:
        bsrc = backup_dir / rel
        if bsrc.exists():
            dest = operator_project_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bsrc, dest)


def apply_upgrade(
    operator_project_dir: Path,
    target_version: str,
    build_repo_root: Path,
    *,
    registry: Dict[str, Any],
    registry_path: Path,
    manifest: Dict[str, Any],
    manifest_path: Path,
    ack: bool = False,
    backup: bool = True,
) -> UpgradeApplyResult:
    """Apply a foundation-bundle version bump to an operator project.

    Returns an UpgradeApplyResult classified applied / partial / refused. A refusal
    performs NO live writes (a failed staged-validation rolls back from the backup).
    A partial (some files routed to review) is NOT success.

    The caller (CLI) loads + validates the manifest + registry; this function takes
    them in so the loaders' fail-closed validation is the single source of truth.
    """
    operator_project_dir = Path(operator_project_dir)
    current_version = str(manifest.get("foundation_bundle_version", ""))

    # --- 1. Target + migration gate -------------------------------------------
    target_entry = find_bundle_entry(registry, target_version)
    if target_entry is None:
        raise UpgradeApplyError(
            f"target version {target_version!r} is not in the registry; cannot apply."
        )
    if target_version == current_version:
        raise UpgradeApplyError(
            f"this system is already on {current_version!r}; nothing to apply."
        )

    # Resolve the target bundle through the canonical registry-anchored resolver (V1/V2-aware),
    # NOT the build-layout _bundle_dir, so this APPLY reads exactly the bundle dir the content
    # gate (verify_fetched_against_resolution) verified — verify-path == apply-path by construction.
    target_bundle_dir = resolve_bundle_dir(registry_path, registry, target_entry).resolve()
    migration_json = target_bundle_dir / MIGRATION_MANIFEST_JSON_SIDECAR_FILENAME
    if not migration_json.exists():
        raise UpgradeApplyError(
            f"target version {target_version!r} has no migration manifest at "
            f"{migration_json}; cannot apply (migration metadata is required)."
        )
    migration_manifest = load_migration_manifest(migration_json)
    migration = find_migration_entry(migration_manifest, current_version)
    if migration is None:
        raise UpgradeApplyError(
            f"target version {target_version!r} declares no migration path FROM this "
            f"system's current version {current_version!r}; cannot apply. (A migration "
            "entry with a matching `from:` is required.)"
        )
    stop_condition = str(migration.get("stop_condition", "")).strip()
    if stop_condition and stop_condition.lower() not in ("", "none", "not_applicable", "n/a"):
        raise UpgradeApplyError(
            f"this upgrade declares a stop condition that must be handled before it can "
            f"be applied automatically: {stop_condition}. No files were changed."
        )

    # --- 1b. Engine-compatibility gate (MF-2) ----------------------------------
    # Refuse (ENGINE_TOO_OLD) rather than best-effort apply when the installed engine is
    # older than the target bundle's declared min_engine_version (a stale engine would
    # apply a pre-clobber-fix version). A new-schema bundle missing the field fails
    # closed; a legacy bundle (no bundle_manifest_schema_version) is exempt.
    compat = check_engine_compatibility(registry_path, registry, target_entry)
    if not compat.compatible:
        raise UpgradeApplyError(
            "this update cannot be applied because the update tool on this machine is "
            f"too old (or its compatibility could not be confirmed): {compat.reason} "
            "Refresh the update tool first, then try again. No files were changed."
        )

    # --- 1c. Open-run fence (pre-apply, fail-closed, writes nothing) ----------
    # An apply replaces this project's copy of the external-write kernel, including
    # the reader for the blast-radius records. A newer reader REFUSES an earlier-
    # format record instead of reading it as a count — correct, and a behaviour
    # change underneath any run that is still open. Refuse here, BEFORE the first
    # staged write, so the operator can close that run under the library they still
    # have. Both apply paths (the operator's bundle apply and the self-update's
    # apply) reach this one function, so this is the only place it needs to sit.
    #
    # Scoped so it cannot brick an upgrade it has no business in: a project with no
    # run-state directories at all — every freshly emitted system — returns an empty
    # survey with nothing imported and nothing checked. See survey_ledger_epoch.
    epoch = survey_ledger_epoch(operator_project_dir, build_repo_root)
    if epoch.refuses:
        raise UpgradeApplyError(ledger_epoch_refusal_sentence(epoch))

    capsule = load_replay_capsule(operator_project_dir)
    capsule_inputs = capsule["foundation_doc_inputs"]
    # --- 1d. Read-side JIT backfill (Cut-1 upgrade-path fix) ------------------
    # Repair an already-emitted (pre-fix) capsule missing CAPABILITY_DESCRIPTORS_JSON,
    # IN MEMORY ONLY, before the replay-conformance gate re-renders below. A fresh
    # (post-fix) capsule already carries the key, so this is a no-op for it. A
    # derivation that does not actually reproduce the recorded base_hash (producer
    # drift) still fails closed at the gate immediately below -- this call never
    # itself decides pass/fail. See _backfill_capsule_capability_descriptors.
    _backfill_capsule_capability_descriptors(
        capsule, capsule_inputs, current_version, build_repo_root, manifest)

    # --- 2. Determine the foundation-doc merge surface ------------------------
    # Render the current version once to learn which foundation docs the version
    # carries; intersect with the manifest's managed entries (the merge surface).
    base_rendered = _render_version(current_version, capsule_inputs, build_repo_root)
    foundation_entries = _foundation_managed_entries(manifest, list(base_rendered.keys()))
    if not foundation_entries:
        raise UpgradeApplyError(
            "no foundation documents are declared managed in this system's manifest; "
            "there is nothing for a foundation-bundle upgrade to apply."
        )

    # --- 2b. Replay-conformance gate (fail-closed) ----------------------------
    # Includes the operating-layer leg: the canonical CURRENT render of managed operating
    # render files must reproduce their recorded base_hash (symmetric to step 4c's TARGET
    # render). project_name (structural; the project's directory-derived name) is the
    # PROJECT_NAME the emitter substituted — sourced from the manifest, not foundation_doc_inputs.
    project_name = str(manifest.get("project_name", "")) or str(
        capsule_inputs.get("PROJECT_NAME", "")
    )
    _replay_conformance_check(
        current_version, capsule_inputs, build_repo_root, foundation_entries,
        capsule=capsule, manifest=manifest, project_name=project_name,
    )

    # --- 3. Render theirs (fail-closed on missing placeholder) ----------------
    target_generator_version = _read_target_generator_version(target_bundle_dir)
    try:
        theirs_rendered = _render_version(target_version, capsule_inputs, build_repo_root)
    except Exception as e:  # GeneratorError on undefined placeholder, etc.
        raise UpgradeApplyError(
            f"the target version {target_version!r} could not be rendered from the "
            f"recorded build inputs: {e}. This usually means the new version adds a "
            "question this system never answered; an upgrade for it is not available "
            "yet. No files were changed."
        ) from e

    # Auto-merge is permitted for this release unless the migration opts out (e.g. a
    # major/structural release that renames/reorders sections). Wired in Phase 4.
    auto_merge_enabled = _auto_merge_enabled(migration, current_version, target_version)

    # --- 3b. Compute the merge surface from the TARGET contract -----
    # Source-of-truth = the target bundle's system-artifacts.json (delivery=="wizard"),
    # NOT _render_version(current).keys(). This is what surfaces operating-layer + copy
    # files the current bundle never rendered, so a system upgrading FROM a
    # pre-operating-layer bundle (e.g. estate on v0.4.0) actually sees them instead of
    # silently delivering nothing. This classifies the surface; the write path
    # for new/copy/operating-layer files.
    target_contract = contract_for_project(_load_target_contract(target_bundle_dir), capsule)

    # --- 3b(i). Engine-directory boundary (MF-4) ------------------------------
    # A data bundle may modify ONLY operator-estate files (foundation docs +
    # operating-layer render/copy files), NEVER the engine's own code area. Reject the
    # WHOLE upgrade fail-closed (no writes) if any wizard-delivery contract entry resolves
    # into `scripts/` / `scripts/lib/` / `wizard_upgrade.py` or escapes the project root.
    if target_contract:
        for entry in target_contract.get("artifacts", []):
            if entry.get("delivery") != "wizard":
                continue
            rel = entry.get("relpath")
            if rel and target_escapes_engine_dir(rel):
                raise EngineDirectoryBoundaryError(
                    f"the update tried to modify a protected engine file ({rel!r}); a "
                    "data update may only change your system's own documents and "
                    "operating files, never the update engine itself. The update was "
                    "refused and no files were changed."
                )

    surface = compute_merge_surface(
        manifest, target_contract, base_rendered, theirs_rendered,
        operator_project_dir, capsule,
    )

    # --- 4. Per-file decisions ------------------------------------------------
    decisions: List[FileDecision] = []
    # Edited files this upgrade would replace, as (relpath, installed text or None, live text).
    # Collected across every step below so the operator is asked ONCE, about all of them.
    needs_ok: List[Tuple[str, Optional[str], str]] = []
    upgrade_id = f"{current_version}-to-{target_version}"

    # Plan the staged writes: relpath -> bytes-to-write-into-live.
    staged_writes: Dict[str, str] = {}
    review_writes: List[tuple] = []  # (relpath, ours, theirs)
    frozen_blocks: List[str] = []

    for rel, meta in sorted(foundation_entries.items()):
        strategy = str(meta.get("merge_strategy", MERGE_STRATEGY_OPERATOR_REVIEW))
        live = _read_live(operator_project_dir, rel)
        if live is None:
            # A declared managed foundation doc missing on disk is a refusal — we
            # cannot determine drift, and silently re-creating it could clobber an
            # operator-intended deletion.
            raise UpgradeApplyError(
                f"managed foundation document {rel!r} is missing on disk; cannot "
                "apply an upgrade over a missing file. Restore it (or run an upgrade "
                "check) first. No files were changed."
            )
        # Change-detection + drift use CONTENT hashes (write-only schema-version field
        # blanked) so a pure foundation_schema_version bump is not a content change.
        # base_content = manifest base_content_hash, OR back-compat backfill from the
        # current-version re-render (SAFE: the replay-conformance gate just verified
        # base_rendered reproduces the full-file base_hash).
        base_content = str(meta.get("base_content_hash", "")) or _content_hash(base_rendered[rel])
        ours_content = _content_hash(live)
        drifted = (ours_content != base_content)
        theirs = theirs_rendered.get(rel)
        if theirs is None:
            # Target version dropped this doc from its render surface. v0 leaves it
            # in place (no destructive removal); treat as unchanged.
            decisions.append(FileDecision(rel, strategy, FILE_UNCHANGED, drifted,
                                          note="target version no longer renders this doc; left in place"))
            continue

        theirs_content = _content_hash(theirs)
        target_changed = (theirs_content != base_content)

        if not target_changed:
            decisions.append(FileDecision(rel, strategy, FILE_UNCHANGED, drifted,
                                          note="target version is identical to the installed version"))
            continue

        if strategy == MERGE_STRATEGY_FROZEN:
            if drifted:
                frozen_blocks.append(rel)
                continue
            staged_writes[rel] = theirs
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                          note="frozen file, no operator edits; adopted the new version"))
        elif strategy == MERGE_STRATEGY_THREE_WAY:
            if not drifted:
                staged_writes[rel] = theirs
                decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                              note="no operator edits; adopted the new version"))
            else:
                # Drifted three_way: attempt a SECTION-AWARE 3-way merge, but ONLY when
                # the live file descends from the current render (lineage guard) AND the
                # release permits auto-merge. base = the current-version re-render the
                # replay-conformance gate already verified (base_rendered[rel]); ours =
                # live; theirs = the target render. A clean merge writes the merged
                # content live (adopt-like); a conflict / structural ambiguity, an
                # ineligible lineage, or a disabled release falls back to the review
                # sidecar with the live file left exactly as the operator left it
                # (NEVER git conflict markers).
                eligible = str(meta.get(LIVE_LINEAGE_VERSION_FIELD, "")) == current_version
                merge = (section_three_way_merge(base_rendered[rel], live, theirs)
                         if (eligible and auto_merge_enabled) else None)
                if merge is not None and merge.clean:
                    staged_writes[rel] = merge.merged
                    decisions.append(FileDecision(rel, strategy, FILE_MERGED, drifted,
                                                  note="your edits were merged with the new version"))
                else:
                    if merge is not None and not merge.clean:
                        note = ("your edits overlap with the new version, so they could not "
                                "be merged automatically; your version was kept and the new "
                                "version was saved for review")
                    else:
                        note = ("you edited this file; your version was kept and the new "
                                "version was saved for review")
                    review_writes.append((rel, live, theirs))
                    decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted, note=note))
        elif strategy == MERGE_STRATEGY_OPERATOR_REVIEW:
            review_writes.append((rel, live, theirs))
            decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted,
                                          note="this file is operator-reviewed; the new version was saved for review and your version kept"))
        elif strategy == MERGE_STRATEGY_WARN_ON_DRIFT:
            if drifted and not ack and live != theirs:
                needs_ok.append((rel, base_rendered[rel], live))
                continue
            staged_writes[rel] = theirs
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                          note=("acknowledged; adopted the new version" if drifted
                                                else "no operator edits; adopted the new version")))
        else:
            raise UpgradeApplyError(
                f"{rel!r} has an unrecognized merge strategy {strategy!r}; refusing to "
                "apply rather than guess. No files were changed."
            )

    if frozen_blocks:
        raise UpgradeApplyError(
            "this upgrade is blocked because protected file(s) have local edits: "
            f"{', '.join(sorted(frozen_blocks))}. These files are not meant to be edited "
            "and cannot be upgraded while they differ from their original. Restore them "
            "to continue. No files were changed."
        )

    # --- 4b. Copy-kind + new-in-target write path --------------------------------
    # Walk the surface entries for copy-kind wizard-delivery files. Foundation-doc
    # render files are already handled above (steps 4a); skip them here. Also skip
    # needs_capsule_upgrade (deferred to the capsule-upgrade task), dropped, and collision entries.
    #
    # For each copy-kind entry:
    #   - Read theirs from the frozen bundle template (NOT from live templates/).
    #   - Detect drift (live hash vs manifest base_content_hash / base_hash).
    #   - Apply merge_strategy (warn_on_drift / operator_review / three_way / frozen).
    #     Copy-kind files skip ONLY the replay-conformance gate (no operator-specific
    #     content to reproduce); all other transaction stages apply.
    #   - Track file mode from the contract (0755 for .sh, else 0644).
    #   - new-in-target: create additively; add to manifest.

    # new_copy_manifest_entries: relpath -> manifest entry dict for newly created files.
    new_copy_manifest_entries: Dict[str, Dict[str, Any]] = {}

    # Build the contract entries map once for mode resolution.
    _contract_entries_map: Dict[str, Dict[str, Any]] = {}
    if target_contract:
        for _art in target_contract.get("artifacts", []):
            if _art.get("relpath"):
                _contract_entries_map[_art["relpath"]] = _art

    for se in surface:
        rel = se.relpath
        rk = se.render_kind
        strategy = se.merge_strategy
        cls = se.classification

        # Only process copy-kind wizard-delivery files on this path.
        if rk != RENDER_KIND_COPY:
            continue
        # Foundation-doc render files that happen to be copy-kind are handled above.
        if rel in foundation_entries:
            continue
        # Skipped classifications.
        if cls in (SURFACE_DROPPED, SURFACE_COLLISION, SURFACE_NEEDS_CAPSULE):
            continue
        # Only new + modified/unchanged (in-manifest) processed here.
        if cls not in (SURFACE_NEW, SURFACE_MODIFIED, SURFACE_UNCHANGED):
            continue
        # Control-plane-emitted entries (contract `source: control_plane`, no
        # `template_path`) are produced by the Python emitter at setup time, NOT from a
        # bundle template. They are not bundle-sourced and must never be read from the
        # bundle here — doing so fails closed on a missing template and refuses the WHOLE
        # upgrade (e.g. `.wizard/UPGRADING.md`). They are runtime control-plane files; the
        # copy-write path leaves them to the control plane and skips them.
        if _contract_entries_map.get(rel, {}).get("template_path") is None:
            continue

        # Read the frozen template (fail-closed; BundleTemplateError -> refusal).
        try:
            theirs_copy = read_bundle_template(target_version, rel, build_repo_root)
        except BundleTemplateError as e:
            raise UpgradeApplyError(
                f"cannot read the bundle template for {rel!r}: {e}. No files were changed."
            ) from e

        # Replay the emitter's deterministic target-hook injection over copy files that
        # are corpus hook targets (e.g. logs/audit_log.md carries the OP-06 hook). The
        # emitted file = template + injected hook region, so comparing the RAW template
        # against the hook-injected base would spuriously flag an unchanged file as
        # changed and route it to review. Non-hook-target copy files pass through
        # unchanged. (The same transform the render-kind path replays in
        # _render_operating_layer.)
        theirs_copy = _inject_hooks_for_copy_file(
            rel, theirs_copy, capsule, build_repo_root
        )

        # Resolve mode from the contract entry (default 0644) -- for the manifest's
        # `mode` field only. The actual on-disk chmod is a single centralized reconcile
        # pass over the full contract at commit time (`_reconcile_managed_modes`), not
        # tracked per-staging-region here (see that function's docstring for why).
        mode_str = str(_contract_entries_map.get(rel, {}).get("mode", "0644"))

        theirs_hash = "sha256:" + sha256_bytes(theirs_copy.encode("utf-8"))

        if cls == SURFACE_NEW:
            # Additive creation — no existing managed entry, no existing disk file.
            staged_writes[rel] = theirs_copy
            new_copy_manifest_entries[rel] = {
                "managed": "true",
                "managed_by": "shared",
                "base_hash": theirs_hash,
                "base_content_hash": theirs_hash,
                "current_hash_last_seen": theirs_hash,
                "local_modifications": "expected",
                "merge_strategy": strategy,
                "mode": mode_str,
                "render_kind": rk,
                "source_refs": [],
                "live_lineage_version": target_version,
            }
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, False,
                                          note="new file in target; created additively"))
            continue

        # In-manifest copy-kind file: detect drift, apply strategy.
        files_block = manifest.get("managed_files") or manifest.get("files") or {}
        meta = files_block.get(rel, {})
        base_content_hash = str(meta.get("base_content_hash", "")) or str(meta.get("base_hash", ""))
        live = _read_live(operator_project_dir, rel)
        if live is None:
            # Managed copy file missing on disk — refuse (same as foundation docs).
            raise UpgradeApplyError(
                f"managed copy file {rel!r} is missing on disk; cannot apply an upgrade "
                "over a missing file. No files were changed."
            )
        live_hash = "sha256:" + sha256_bytes(live.encode("utf-8"))
        drifted = (live_hash != base_content_hash)
        target_changed = (theirs_hash != base_content_hash)

        if not target_changed:
            decisions.append(FileDecision(rel, strategy, FILE_UNCHANGED, drifted,
                                          note="target copy is identical to the installed version"))
            # Advance manifest base hashes even if content unchanged (lineage/version bump).
            new_copy_manifest_entries[rel] = dict(meta)
            new_copy_manifest_entries[rel]["base_hash"] = theirs_hash
            new_copy_manifest_entries[rel]["base_content_hash"] = theirs_hash
            new_copy_manifest_entries[rel]["live_lineage_version"] = target_version
            continue

        if strategy == MERGE_STRATEGY_FROZEN:
            if drifted:
                frozen_blocks.append(rel)
                continue
            staged_writes[rel] = theirs_copy
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                          note="frozen copy file, no operator edits; adopted the new version"))
        elif strategy == MERGE_STRATEGY_THREE_WAY:
            if not drifted:
                staged_writes[rel] = theirs_copy
                decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                              note="no operator edits; adopted the new version"))
            else:
                # Copy-kind files have no section-merge semantics; route drifted three_way
                # to the review sidecar (no text structure to auto-merge).
                review_writes.append((rel, live, theirs_copy))
                decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted,
                                              note="you edited this file; your version was kept and the new version was saved for review"))
        elif strategy == MERGE_STRATEGY_OPERATOR_REVIEW:
            review_writes.append((rel, live, theirs_copy))
            decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted,
                                          note="this file is operator-reviewed; the new version was saved for review and your version kept"))
        elif strategy == MERGE_STRATEGY_WARN_ON_DRIFT:
            if drifted and not ack and live != theirs_copy:
                needs_ok.append((rel, _installed_copy_text(
                    rel, base_content_hash, current_version, capsule, build_repo_root), live))
                continue
            staged_writes[rel] = theirs_copy
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted,
                                          note=("acknowledged; adopted the new version" if drifted
                                                else "no operator edits; adopted the new version")))
        else:
            raise UpgradeApplyError(
                f"{rel!r} has an unrecognized merge strategy {strategy!r}; refusing to "
                "apply rather than guess. No files were changed."
            )

        # For every completed in-manifest copy-kind branch (not frozen-blocked, not raised),
        # advance the manifest base_hash + base_content_hash + lineage to the target. The
        # current_hash_last_seen advances only for adopted files (via staged_writes check in
        # _recompute_manifest). Routed files keep their prior merge-ancestor pointer.
        copy_entry_update: Dict[str, Any] = dict(meta)
        copy_entry_update["base_hash"] = theirs_hash
        copy_entry_update["base_content_hash"] = theirs_hash
        if rel not in {d.relpath for d in decisions if d.disposition == FILE_REVIEW}:
            copy_entry_update[LIVE_LINEAGE_VERSION_FIELD] = target_version
        new_copy_manifest_entries[rel] = copy_entry_update

    # Re-check frozen_blocks in case copy-kind files added to it.
    if frozen_blocks:
        raise UpgradeApplyError(
            "this upgrade is blocked because protected file(s) have local edits: "
            f"{', '.join(sorted(frozen_blocks))}. These files are not meant to be edited "
            "and cannot be upgraded while they differ from their original. Restore them "
            "to continue. No files were changed."
        )

    # --- 4c. Operating-layer render-kind files (already managed) -------------
    # These are `render_kind="render"` files whose content is built from capsule inputs
    # (not from the foundation-doc render surface) and that are ALREADY tracked in the
    # manifest. Examples: CLAUDE.md, operating_discipline.md, project_instructions.md,
    # per-agent prompt files. They are NOT in foundation_entries (render_foundation_docs
    # only produces the 6 classic foundation docs), so the step-4a loop skips them.
    # They are NOT copy-kind, so the step-4b loop skips them.
    #
    # Render "theirs" by substituting the capsule's operating block inputs into the
    # frozen target-bundle template:
    #   - `operating.resolved_scaffold_inputs` covers root-level files
    #     (CLAUDE.md, operating_discipline.md, etc.) — combined with
    #     `foundation_doc_inputs` (PROJECT_NAME etc.) into one lookup dict.
    #   - `operating.by_relpath[rel]` covers per-agent render files (if present).
    # Capsule must be v2 (operating_replay_ok); if not, the surface already marks these
    # as SURFACE_NEEDS_CAPSULE and they never appear as in-manifest here.
    #
    # Merge strategy applied identically to the foundation-doc three_way path:
    #   three_way + no drift      -> adopt theirs
    #   three_way + drift + elig  -> section_merge; clean -> FILE_MERGED; conflict -> sidecar
    #   three_way + drift + inelig -> sidecar
    #   operator_review           -> always sidecar
    #   warn_on_drift             -> ack-or-refuse
    #   frozen                    -> block on drift; adopt clean

    # Canonical operating-layer render (closes the delivery gap). The capsule stores only
    # PERSISTED inputs; the DERIVED inputs (scaffold defaults, corpus inherited-principles
    # block, autonomy-derived actions, resolved model tiers, rules-library body) are
    # re-derived from the TARGET bundle and the persisted inputs overlaid, then the bundle's
    # target-hook injection post-pass is replayed. The earlier capsule-only substitution
    # left DERIVED placeholders unresolved and refused the whole upgrade.
    # (project_name computed at step 2b — the structural PROJECT_NAME the emitter used.)
    files_block_ol = manifest.get("managed_files") or manifest.get("files") or {}
    # Track manifest entry updates for operating-layer render files.
    new_ol_manifest_entries: Dict[str, Dict[str, Any]] = {}

    # Eligible operating-layer render relpaths: render-kind, not a classic foundation doc,
    # already managed, and surviving (not dropped/collision/needs-capsule).
    ol_relpaths = [
        se.relpath for se in surface
        if se.render_kind == RENDER_KIND_RENDER
        and se.relpath not in foundation_entries
        and se.in_manifest
        and se.classification not in (SURFACE_DROPPED, SURFACE_COLLISION, SURFACE_NEEDS_CAPSULE)
    ]
    theirs_ol_map = _render_operating_layer(
        target_version, ol_relpaths,
        capsule=capsule, capsule_inputs=capsule_inputs,
        project_name=project_name, build_repo_root=build_repo_root,
    ) if ol_relpaths else {}
    # Base = the CURRENT-version render of the SAME files (same canonical assembly). The
    # section-aware 3-way merge for a drifted three_way file needs this as its merge base;
    # the replay-conformance gate (step 2b operating leg) verified it reproduces the manifest
    # base_hash, so it is a trustworthy merge ancestor.
    base_ol_map = _render_operating_layer(
        current_version, ol_relpaths,
        capsule=capsule, capsule_inputs=capsule_inputs,
        project_name=project_name, build_repo_root=build_repo_root,
    ) if ol_relpaths else {}

    for se in surface:
        rel = se.relpath
        rk = se.render_kind
        strategy = se.merge_strategy
        cls = se.classification

        # Only render-kind operating-layer files not in foundation_entries.
        if rk != RENDER_KIND_RENDER:
            continue
        if rel in foundation_entries:
            continue
        # Skip non-managed / non-surviving surface entries (new files are a
        # separate follow-on task; needs_capsule / dropped / collision are no-ops here).
        if not se.in_manifest:
            continue
        if cls in (SURFACE_DROPPED, SURFACE_COLLISION, SURFACE_NEEDS_CAPSULE):
            continue

        theirs_ol = theirs_ol_map[rel]

        # Read the live file.
        live_ol = _read_live(operator_project_dir, rel)
        if live_ol is None and (
                _contract_entries_map.get(rel, {}).get("template_path") in PER_AGENT_FILES):
            # An operator may retire one of their own agents. Its files stay gone, and the
            # recorded baseline still advances: the replay check compares it with a render of
            # the version the project is on, so leaving it behind would refuse the NEXT upgrade.
            new_ol_manifest_entries[rel] = dict(
                files_block_ol.get(rel, {}),
                base_hash="sha256:" + sha256_bytes(theirs_ol.encode("utf-8")),
                base_content_hash=_content_hash(theirs_ol))
            decisions.append(FileDecision(rel, strategy, FILE_LEFT_OUT, False,
                                          note="this agent's file is no longer in the project"))
            continue
        if live_ol is None:
            raise UpgradeApplyError(
                f"managed operating-layer file {rel!r} is missing on disk; cannot "
                "apply an upgrade over a missing file. No files were changed."
            )

        # Drift detection uses content hashes (same as the foundation-doc path).
        meta_ol = files_block_ol.get(rel, {})
        base_content_ol = str(meta_ol.get("base_content_hash", "")) or \
                          str(meta_ol.get("base_hash", ""))
        ours_content_ol = _content_hash(live_ol)
        drifted_ol = (ours_content_ol != base_content_ol)
        theirs_content_ol = _content_hash(theirs_ol)
        target_changed_ol = (theirs_content_ol != base_content_ol)

        if not target_changed_ol:
            decisions.append(FileDecision(rel, strategy, FILE_UNCHANGED, drifted_ol,
                                          note="target version is identical to the installed version"))
            # Advance lineage even for content-unchanged files.
            upd = dict(meta_ol)
            upd["live_lineage_version"] = target_version
            new_ol_manifest_entries[rel] = upd
            continue

        if strategy == MERGE_STRATEGY_FROZEN:
            if drifted_ol:
                frozen_blocks.append(rel)
                continue
            staged_writes[rel] = theirs_ol
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted_ol,
                                          note="frozen file, no operator edits; adopted the new version"))
        elif strategy == MERGE_STRATEGY_THREE_WAY:
            if not drifted_ol:
                staged_writes[rel] = theirs_ol
                decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted_ol,
                                              note="no operator edits; adopted the new version"))
            else:
                # Section-aware merge: same logic as the foundation-doc three_way path.
                # Base = the canonical CURRENT-version render (same full input assembly as
                # theirs), which the conformance gate verified reproduces the recorded
                # base_hash — a trustworthy merge ancestor. Fall back to live (no-op merge
                # base -> sidecar) only if the file was not renderable at the base version.
                base_ol_rendered = base_ol_map.get(rel, live_ol)

                eligible = str(meta_ol.get(LIVE_LINEAGE_VERSION_FIELD, "")) == current_version
                merge = (section_three_way_merge(base_ol_rendered, live_ol, theirs_ol)
                         if (eligible and auto_merge_enabled) else None)
                if merge is not None and merge.clean:
                    staged_writes[rel] = merge.merged
                    decisions.append(FileDecision(rel, strategy, FILE_MERGED, drifted_ol,
                                                  note="your edits were merged with the new version"))
                else:
                    if merge is not None and not merge.clean:
                        note = ("your edits overlap with the new version, so they could not "
                                "be merged automatically; your version was kept and the new "
                                "version was saved for review")
                    else:
                        note = ("you edited this file; your version was kept and the new "
                                "version was saved for review")
                    review_writes.append((rel, live_ol, theirs_ol))
                    decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted_ol, note=note))
        elif strategy == MERGE_STRATEGY_OPERATOR_REVIEW:
            review_writes.append((rel, live_ol, theirs_ol))
            decisions.append(FileDecision(rel, strategy, FILE_REVIEW, drifted_ol,
                                          note="this file is operator-reviewed; the new version was saved for review and your version kept"))
        elif strategy == MERGE_STRATEGY_WARN_ON_DRIFT:
            if drifted_ol and not ack and live_ol != theirs_ol:
                # An agent file that missed earlier updates is not what this version installs.
                base_ol = base_ol_map.get(rel, "")
                needs_ok.append((rel, base_ol if _content_hash(base_ol) == base_content_ol
                                 else None, live_ol))
                continue
            staged_writes[rel] = theirs_ol
            decisions.append(FileDecision(rel, strategy, FILE_ADOPTED, drifted_ol,
                                          note=("acknowledged; adopted the new version" if drifted_ol
                                                else "no operator edits; adopted the new version")))
        else:
            raise UpgradeApplyError(
                f"{rel!r} has an unrecognized merge strategy {strategy!r}; refusing to "
                "apply rather than guess. No files were changed."
            )

        # Advance manifest base hashes for this operating-layer file.
        theirs_hash_ol = "sha256:" + sha256_bytes(theirs_ol.encode("utf-8"))
        ol_entry_update: Dict[str, Any] = dict(meta_ol)
        ol_entry_update["base_hash"] = theirs_hash_ol
        ol_entry_update["base_content_hash"] = theirs_content_ol
        if rel in staged_writes:
            ol_entry_update["current_hash_last_seen"] = "sha256:" + sha256_bytes(
                staged_writes[rel].encode("utf-8")
            )
        if rel not in {d.relpath for d in decisions if d.disposition == FILE_REVIEW}:
            ol_entry_update[LIVE_LINEAGE_VERSION_FIELD] = target_version
        new_ol_manifest_entries[rel] = ol_entry_update

    # Final frozen-blocks check (operating-layer files may have added to it).
    if frozen_blocks:
        raise UpgradeApplyError(
            "this upgrade is blocked because protected file(s) have local edits: "
            f"{', '.join(sorted(frozen_blocks))}. These files are not meant to be edited "
            "and cannot be upgraded while they differ from their original. Restore them "
            "to continue. No files were changed."
        )

    if needs_ok:
        raise UpgradeApplyError(_needs_ok_message(needs_ok))

    # --- 4d. Control-plane refresh (wizard-authored guidance files) -----------
    # Files the contract marks `source: control_plane` (no bundle template) carry their
    # body from a Python control-plane renderer. The copy-write loop (4b) skips them; here
    # they are re-rendered for the target and refreshed under the drift-safe policy so a
    # stale operator copy (e.g. an old `.wizard/UPGRADING.md` naming a wrong version /
    # narrower scope) is brought current. Policy: unedited (live == prior baseline) ->
    # replace; drifted (operator annotated it) -> sidecar + leave local intact (never
    # clobber, never markers). base_hash advances in the manifest like a managed file.
    new_cp_manifest_entries: Dict[str, Dict[str, Any]] = {}
    if target_contract:
        files_block_cp = manifest.get("managed_files") or manifest.get("files") or {}
        for entry in target_contract.get("artifacts", []):
            if entry.get("delivery") != "wizard":
                continue
            if entry.get("source") != "control_plane":
                continue
            rel = entry.get("relpath")
            if not rel:
                continue
            theirs_cp = _render_control_plane_body(rel)
            if theirs_cp is None:
                # A control-plane entry with no known renderer: leave it to the control
                # plane (do not guess), exactly as before this step existed.
                continue

            meta_cp = files_block_cp.get(rel, {}) if isinstance(files_block_cp, dict) else {}
            theirs_hash_cp = "sha256:" + sha256_bytes(theirs_cp.encode("utf-8"))
            theirs_content_cp = _content_hash(theirs_cp)
            live_cp = _read_live(operator_project_dir, rel)

            if live_cp is None:
                # Not yet on disk (e.g. a system that predates this control-plane file):
                # create it additively under the refresh policy + record it managed.
                staged_writes[rel] = theirs_cp
                new_cp_manifest_entries[rel] = {
                    "managed": "true",
                    "managed_by": "wizard",
                    "base_hash": theirs_hash_cp,
                    "base_content_hash": theirs_content_cp,
                    "current_hash_last_seen": theirs_hash_cp,
                    "local_modifications": "not_recommended",
                    "merge_strategy": MERGE_STRATEGY_CONTROL_PLANE_REFRESH,
                    "render_kind": RENDER_KIND_COPY,
                    "source_refs": [],
                    "live_lineage_version": target_version,
                }
                decisions.append(FileDecision(
                    rel, MERGE_STRATEGY_CONTROL_PLANE_REFRESH, FILE_ADOPTED, False,
                    note="wizard guidance file created and refreshed to the current version"))
                continue

            # Drift = the live file differs from the prior emitted baseline. base_content
            # = recorded base_content_hash, falling back to base_hash (legacy manifest).
            base_content_cp = str(meta_cp.get("base_content_hash", "")) or str(
                meta_cp.get("base_hash", ""))
            ours_content_cp = _content_hash(live_cp)
            drifted_cp = (
                bool(base_content_cp) and ours_content_cp != base_content_cp
            )
            target_changed_cp = (theirs_content_cp != base_content_cp)

            if drifted_cp:
                # Operator/system annotated it: never clobber. Save the refreshed version to
                # the review sidecar and leave the live file exactly as-is. Lineage NOT
                # advanced (the live copy does not descend from the refreshed render).
                review_writes.append((rel, live_cp, theirs_cp))
                decisions.append(FileDecision(
                    rel, MERGE_STRATEGY_CONTROL_PLANE_REFRESH, FILE_REVIEW, True,
                    note=("you edited this guidance file; your version was kept and the "
                          "refreshed version was saved for review")))
                # Advance recorded base hashes to the target render so the NEXT cycle's
                # drift is measured against the current baseline (the file content the
                # operator's edits diverge from is still the prior baseline; base advances
                # to track the wizard's canonical body). Lineage left unchanged (routed).
                upd = dict(meta_cp)
                upd["base_hash"] = theirs_hash_cp
                upd["base_content_hash"] = theirs_content_cp
                upd["merge_strategy"] = MERGE_STRATEGY_CONTROL_PLANE_REFRESH
                new_cp_manifest_entries[rel] = upd
                continue

            if not target_changed_cp:
                # Unedited AND already current: nothing to write; keep manifest coherent.
                decisions.append(FileDecision(
                    rel, MERGE_STRATEGY_CONTROL_PLANE_REFRESH, FILE_UNCHANGED, False,
                    note="wizard guidance file already current"))
                upd = dict(meta_cp)
                upd["base_hash"] = theirs_hash_cp
                upd["base_content_hash"] = theirs_content_cp
                upd["merge_strategy"] = MERGE_STRATEGY_CONTROL_PLANE_REFRESH
                upd["live_lineage_version"] = target_version
                new_cp_manifest_entries[rel] = upd
                continue

            # Unedited and the wizard body changed: REFRESH (replace) with the new render.
            staged_writes[rel] = theirs_cp
            upd = dict(meta_cp)
            upd["base_hash"] = theirs_hash_cp
            upd["base_content_hash"] = theirs_content_cp
            upd["current_hash_last_seen"] = theirs_hash_cp
            upd["merge_strategy"] = MERGE_STRATEGY_CONTROL_PLANE_REFRESH
            upd["live_lineage_version"] = target_version
            new_cp_manifest_entries[rel] = upd
            decisions.append(FileDecision(
                rel, MERGE_STRATEGY_CONTROL_PLANE_REFRESH, FILE_ADOPTED, False,
                note="wizard guidance file refreshed to the current version"))

    # --- 5. Transaction: backup -> stage -> validate -> atomic replace --------
    touched_relpaths = sorted(set(staged_writes) | {MANIFEST_REL, UPGRADE_HISTORY_REL})
    backup_dir = ""
    if backup:
        backup_dir = str(_snapshot_backup(operator_project_dir, target_version,
                                          sorted(staged_writes)))

    # Stage all content writes + the new manifest + the history line into a temp dir,
    # then re-hash to confirm the staged bytes are exactly what we intend.
    import tempfile
    review_paths_written: List[str] = []
    try:
        with tempfile.TemporaryDirectory() as td:
            staging = Path(td)
            for rel, content in staged_writes.items():
                sp = staging / rel
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_text(content, encoding="utf-8")

            routed_relpaths = {d.relpath for d in decisions if d.disposition == FILE_REVIEW}
            new_manifest = _recompute_manifest(
                manifest, target_entry, target_version, staged_writes,
                foundation_entries, target_generator_version,
                theirs_rendered=theirs_rendered,
                routed_relpaths=routed_relpaths,
                new_copy_entries=new_copy_manifest_entries,
                new_ol_entries=new_ol_manifest_entries,
                new_cp_entries=new_cp_manifest_entries,
                target_contract_by_relpath={
                    e["relpath"]: e for e in (target_contract or {}).get("artifacts", [])
                    if e.get("delivery") == "wizard" and e.get("relpath")
                },
            )
            sm = staging / MANIFEST_REL
            sm.parent.mkdir(parents=True, exist_ok=True)
            sm.write_text(json.dumps(new_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            history_line = (
                f"{current_version} -> {target_version} "
                f"class={migration.get('class', 'unknown')} "
                f"applied={len(staged_writes)} review={len(review_writes)}\n"
            )

            # Post-validation: re-hash each staged content file == intended theirs hash.
            for rel, content in staged_writes.items():
                want = "sha256:" + sha256_bytes(content.encode("utf-8"))
                got = "sha256:" + sha256_file(staging / rel)
                if want != got:
                    raise UpgradeApplyError(
                        f"staged-validation failed for {rel!r} (the file written to the "
                        "staging area did not match what was intended). Rolling back; no "
                        "files were changed."
                    )

            # Stage the review sidecars into the temp tree too (hardening, design §5): a
            # sidecar write failure then happens in staging, never in the live tree. The
            # staged review dir mirrors the operator layout, so the returned relpaths are
            # the live relpaths to os.replace into place during commit.
            staging_review_dir = staging / UPGRADE_REVIEW_DIR_REL / upgrade_id
            review_rel_paths: List[str] = []
            for rel, ours, theirs in review_writes:
                review_rel_paths.extend(
                    _write_review_sidecar(staging_review_dir, rel, ours, theirs))
            if review_writes:
                review_rel_paths.append(_write_review_guide(staging_review_dir, review_writes))

            # All staged + validated. Commit: per-file atomic os.replace of content,
            # then the mode reconcile, THEN sidecars + manifest + history -- so the
            # manifest/history (the "this upgrade landed" record) are the LAST things
            # committed, after every file mode is already settled. Any OSError here
            # triggers the broadened rollback below.
            for rel in staged_writes:
                _atomic_replace(staging / rel, operator_project_dir / rel)

            # Mode reconcile (F-54): chmod EVERY managed (delivery=="wizard") file on
            # disk to its target-contract mode -- staged writes AND content-unchanged
            # files alike. A content-only commit loop (the per-region `staged_modes`
            # this replaces) silently strips `+x` on delivery and never heals an
            # already-stripped script; this single pass closes both gaps at once.
            _reconcile_managed_modes(target_contract, operator_project_dir)

            for rrel in review_rel_paths:
                _atomic_replace(staging / rrel, operator_project_dir / rrel)
                review_paths_written.append(rrel)
            _atomic_replace(staging / MANIFEST_REL, manifest_path)

            hist = operator_project_dir / UPGRADE_HISTORY_REL
            with hist.open("a", encoding="utf-8") as f:
                f.write(history_line)

    except (UpgradeApplyError, OSError) as e:
        if backup and backup_dir:
            _restore_backup(operator_project_dir, Path(backup_dir),
                            sorted(staged_writes))
        # Remove any review sidecars committed before the failure — they did not exist
        # before this upgrade and are not part of the backup snapshot.
        live_review = operator_project_dir / UPGRADE_REVIEW_DIR_REL / upgrade_id
        if live_review.exists():
            shutil.rmtree(live_review, ignore_errors=True)
        review_parent = operator_project_dir / UPGRADE_REVIEW_DIR_REL
        if review_parent.exists() and not any(review_parent.iterdir()):
            shutil.rmtree(review_parent, ignore_errors=True)
        if isinstance(e, UpgradeApplyError):
            raise
        raise UpgradeApplyError(
            f"the upgrade could not be completed due to a filesystem error: {e}. Your "
            "files were restored from the pre-upgrade backup; no changes were kept."
        ) from e

    # --- 6. Classify ----------------------------------------------------------
    files_written = sorted(staged_writes)
    files_in_review = sorted(d.relpath for d in decisions if d.disposition == FILE_REVIEW)
    files_merged = sorted(d.relpath for d in decisions if d.disposition == FILE_MERGED)
    files_left_out = sorted(d.relpath for d in decisions if d.disposition == FILE_LEFT_OUT)
    # A `needs_capsule_upgrade` surface entry is a target file the upgrade COULD NOT
    # deliver (a render-kind operating-layer file whose replay needs an operating block
    # this system's v1 capsule does not carry). It is surfaced, not written. Reporting
    # `applied` while such files went undelivered is a false-green: the operator would
    # believe the whole new version landed. Treat any undelivered surface entry the same
    # as a routed file -> partial. (Collisions are likewise undelivered.)
    undelivered = [
        se.relpath for se in surface
        if se.classification in (SURFACE_NEEDS_CAPSULE, SURFACE_COLLISION)
    ]
    classification = (
        APPLY_RESULT_PARTIAL if (files_in_review or undelivered) else APPLY_RESULT_APPLIED
    )

    return UpgradeApplyResult(
        operator_project_path=str(operator_project_dir),
        from_version=current_version,
        to_version=target_version,
        classification=classification,
        decisions=decisions,
        backup_dir=backup_dir,
        upgrade_id=upgrade_id,
        files_written=files_written,
        files_in_review=files_in_review,
        files_merged=files_merged,
        files_left_out=files_left_out,
        surface=surface,
    )


def render_apply_result(result: UpgradeApplyResult) -> str:
    """Human-readable CLI output for a completed apply (plain language for a
    non-technical operator)."""
    lines = [
        "Foundation upgrade applied",
        f"  project:      {result.operator_project_path}",
        f"  from version: {result.from_version}",
        f"  to version:   {result.to_version}",
        f"  result:       {result.classification}",
    ]
    if result.backup_dir:
        lines.append(f"  backup:       {result.backup_dir}")
    lines.append("")
    merged_set = set(result.files_merged)
    adopted = [rel for rel in result.files_written if rel not in merged_set]
    if adopted:
        lines.append("Updated to the new version:")
        for rel in adopted:
            lines.append(f"  - {rel}")
    if result.files_merged:
        if adopted:
            lines.append("")
        lines.append("Merged your edits with the new version (your changes were kept "
                     "and the new wording added around them):")
        for rel in result.files_merged:
            lines.append(f"  - {rel}")
    if result.files_in_review:
        lines.append("")
        lines.append(
            "Kept your version (the new version was saved for you to review under "
            f".wizard/upgrade-review/{result.upgrade_id}/):"
        )
        for rel in result.files_in_review:
            lines.append(f"  - {rel}  (see {rel}.new and {rel}.diff)")
        lines.append("")
        lines.append(
            f"Nothing in the review folder is applied automatically. Open {REVIEW_GUIDE_NAME} "
            "there first: for each file it says whether taking the new version would remove "
            "anything of yours. Then copy across only what you want, by hand."
        )
    if result.files_left_out:
        lines.append("")
        lines.append("Left out, because these agent files are no longer in your project. If you did "
                     "not remove them on purpose, ask your assistant to restore them from an "
                     "earlier save:")
        for rel in result.files_left_out:
            lines.append(f"  - {rel}")
    if not result.files_written and not result.files_in_review:
        lines.append("No files needed changing for this version.")
    return "\n".join(lines) + "\n"


def _installed_copy_text(rel: str, recorded_hash: str, version: str,
                         capsule: Dict[str, Any], build_repo_root: Path) -> Optional[str]:
    """The text `version` installed for a copied file, or None if that is not what was recorded."""
    try:
        text = _inject_hooks_for_copy_file(
            rel, read_bundle_template(version, rel, build_repo_root), capsule, build_repo_root)
    except (BundleTemplateError, UpgradeApplyError):
        return None
    return text if "sha256:" + sha256_bytes(text.encode("utf-8")) == recorded_hash else None


def _edits_shown(installed: Optional[str], live: str, limit: int = 5) -> List[str]:
    """The operator's own changes to one file, short enough to decide on."""
    if installed is None:
        return ["(what was changed cannot be shown for this file)"]
    old, new = installed.splitlines(), live.splitlines()
    added, removed = [], 0
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op != "equal":
            added += [line.strip()[:120] for line in new[b0:b1] if line.strip()]
            removed += a1 - a0 if op == "delete" else 0
    out = [f"changed to: {line}" for line in added[:limit]]
    if len(added) > limit:
        out.append(f"and {len(added) - limit} more changed line(s)")
    if removed:
        out.append(f"{removed} line(s) taken out")
    return out or ["only blank lines or spacing changed"]


def _needs_ok_message(needs_ok: List[Tuple[str, Optional[str], str]]) -> str:
    """Why the upgrade stopped, in a form the operator can answer.

    Names EVERY file and what was changed in it: a refusal that names one file at a time, or
    none of the edits, asks for a yes nobody can give knowingly."""
    lines = ["this update would replace file(s) that have been edited in this project. "
             "None of your files were changed.", ""]
    for rel, installed, live in sorted(needs_ok, key=lambda x: x[0]):
        lines.append(f"  - {rel}")
        lines += [f"      {line}" for line in _edits_shown(installed, live)]
    lines += ["", "Show this list to the person whose project it is and let them decide. If they "
                  "agree to replace all of these, run the same command again with --ack added. "
                  "Their versions are backed up first."]
    return "\n".join(lines)


def _auto_merge_enabled(migration: Dict[str, Any], current_version: str, target_version: str) -> bool:
    """Whether the section-aware text-merge driver may auto-merge drifted three_way docs
    for this release.

    An explicit migration `auto_merge` flag wins (a release can force sidecar-only with
    `auto_merge: false`, or force merging on with `auto_merge: true`). With no explicit
    flag, the default is ON for minor/patch releases and OFF for major-breaking releases —
    a major/structural release may rename/reorder/rewrite sections, where a section-keyed
    merge could silently combine content across a structural change; routing theirs to the
    review sidecar is the safe default there. The operator can still hand-apply from the
    sidecar."""
    flag = migration.get("auto_merge")
    if isinstance(flag, bool):
        return flag
    return classify_tier(current_version, target_version) != TIER_MAJOR_BREAKING


def _atomic_replace(src: Path, dest: Path) -> None:
    """Atomic per-file install from staging into the live tree."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(str(src), str(dest))


_GIT_SUBPROCESS_TIMEOUT = 5


def _persist_git_tracked_exec_mode(operator_project_dir: Path, rel: str) -> bool:
    """Persist the git INDEX mode for `rel` to executable (100755), independent of
    whatever the working-tree mode already is (F-57).

    F-54's working-tree chmod only fires when the on-disk mode differs from the
    contract mode. On an estate where F-54 has already healed the working tree once,
    a later re-run sees current_mode == mode_int and skips the chmod entirely -- yet
    git's TRACKED mode (what a fresh `git clone`/checkout restores) can still be
    100644, because working-tree mode and index mode are independent facts and only
    `git update-index --chmod` (or a `git add`) moves the index. So this must be
    called for every executable-mode managed file UNCONDITIONALLY, never gated on
    whether the working-tree chmod branch fired.

    Guarded + best-effort: if `operator_project_dir` is not a git repo, `rel` is not
    tracked, or any git invocation fails/raises/times out, this silently does
    nothing and returns False. A git failure must never raise, undo the working-tree
    chmod, or fail the upgrade -- the working-tree fix already stands on its own.
    Returns True only if `git update-index --chmod=+x` was actually run (idempotent;
    a no-op if the index is already 100755).
    """
    try:
        in_repo = subprocess.run(
            ["git", "-C", str(operator_project_dir), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, timeout=_GIT_SUBPROCESS_TIMEOUT,
        )
        if in_repo.returncode != 0:
            return False

        tracked = subprocess.run(
            ["git", "-C", str(operator_project_dir), "ls-files", "--error-unmatch", rel],
            capture_output=True, timeout=_GIT_SUBPROCESS_TIMEOUT,
        )
        if tracked.returncode != 0:
            return False

        chmod = subprocess.run(
            ["git", "-C", str(operator_project_dir), "update-index", "--chmod=+x", rel],
            capture_output=True, timeout=_GIT_SUBPROCESS_TIMEOUT,
        )
        return chmod.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _reconcile_managed_modes(
    target_contract: Optional[Dict[str, Any]], operator_project_dir: Path,
) -> List[str]:
    """Chmod every on-disk managed (`delivery=="wizard"`) file to its TARGET contract
    mode (F-54).

    Runs once at commit, over the FULL managed-artifacts set declared in the target
    bundle's system-artifacts.json -- not just the files staged for a content write.
    This is deliberately a single centralized pass rather than per-staging-region mode
    tracking (the prior `staged_modes` approach), because a scattered per-region
    tracker can silently forget a region (exactly what happened: the managed-artifacts
    staging region and the operating-layer render region both wrote content with no
    mode counterpart at all, so a script's `+x` was stripped on delivery and never
    self-healed on a later no-op upgrade).

    Covers BOTH cases in one mechanism:
      - delivery: a freshly staged/re-delivered file lands at its contract mode.
      - restore: a content-UNCHANGED managed file already on disk (e.g. a script an
        earlier buggy apply left at 0644) is healed back to its contract mode even
        though its bytes never changed.

    Only ever touches relpaths that are explicit `delivery=="wizard"` contract entries
    -- never operator-owned files, dynamic review sidecars, or anything outside the
    contract. Only chmods the working tree when the current mode actually differs
    (no needless syscalls). Returns the sorted relpaths whose WORKING-TREE mode was
    changed (informational).

    F-57: for every executable-mode (`mode_int & 0o111`) managed entry, this ALSO
    persists git's TRACKED mode via `_persist_git_tracked_exec_mode`, called
    UNCONDITIONALLY -- not nested inside the `current_mode != mode_int` branch above.
    Git stores only 100644/100755 and tracks it independently of the working-tree
    mode bits, so a prior run that already healed the working tree (current_mode ==
    mode_int, no chmod fires) can still leave the index at 100644; a fresh
    clone/checkout would then revert the file to non-executable. The git persist is
    guarded + best-effort (see that function) and never affects this function's
    working-tree behavior or return value.
    """
    changed: List[str] = []
    if not target_contract:
        return changed
    for entry in target_contract.get("artifacts", []):
        if entry.get("delivery") != "wizard":
            continue
        rel = entry.get("relpath")
        if not rel:
            continue
        mode_str = str(entry.get("mode", "0644"))
        try:
            mode_int = int(mode_str, 8)
        except ValueError:
            mode_int = 0o644
        target_path = operator_project_dir / rel
        if not target_path.is_file():
            continue
        current_mode = stat.S_IMODE(target_path.stat().st_mode)
        if current_mode != mode_int:
            os.chmod(target_path, mode_int)
            changed.append(rel)
        if mode_int & 0o111:
            _persist_git_tracked_exec_mode(operator_project_dir, rel)
    return sorted(changed)


def _read_target_generator_version(target_bundle_dir: Path) -> Optional[str]:
    """Read the target bundle's generator_version from its provenance sidecar (the
    canonical source the original manifest's generator_version came from — not
    re-derived). Returns None if the sidecar is absent or carries no value (the
    manifest then keeps its existing generator_version). Takes the already-resolved bundle
    dir (the same canonical resolve_bundle_dir path apply reads) — not a re-resolution."""
    prov = target_bundle_dir / "foundation-bundle.provenance.json"
    if not prov.exists():
        return None
    try:
        data = json.loads(prov.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    gv = data.get("generator_version")
    return gv if isinstance(gv, str) and gv else None


def _recompute_manifest(
    manifest: Dict[str, Any],
    target_entry: Dict[str, Any],
    target_version: str,
    staged_writes: Dict[str, str],
    foundation_entries: Dict[str, Dict[str, Any]],
    target_generator_version: Optional[str],
    *,
    theirs_rendered: Dict[str, str],
    routed_relpaths: Optional[set] = None,
    new_copy_entries: Optional[Dict[str, Dict[str, Any]]] = None,
    new_ol_entries: Optional[Dict[str, Dict[str, Any]]] = None,
    new_cp_entries: Optional[Dict[str, Dict[str, Any]]] = None,
    target_contract_by_relpath: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return a NEW manifest dict reflecting the apply (Finding A dual-hash fix).

    - bump foundation_bundle_version + generator_version (+ source_commit) to the
      target bundle's provenance.
    - DROPPED file (a managed foundation doc absent from theirs_rendered, i.e. the
      target no longer renders it): POP it from managed_files. Leaving it stale would
      fail the NEXT replay-conformance gate on "not produced by the current render
      surface".
    - SURVIVING file (still rendered by the target): advance BOTH base_hash (full
      canonical render) AND base_content_hash (content-normalized) to the TARGET
      render — for EVERY managed foundation doc (adopted, routed, AND
      content-unchanged). This is what un-sticks the upgrade chain: the
      replay-conformance gate verifies the capsule+generator reproduce the recorded
      canonical bytes at current_version, not that the live file equals canonical, so
      advancing routed files is correct.
    - current_hash_last_seen advances ONLY for cleanly written files (staged_writes —
      adopted OR section-merged), preserving the true merge-ancestor pointer for
      routed/unchanged files.
    - live_lineage_version: advances to the target for every surviving file
      EXCEPT those routed to the review sidecar. A routed file keeps its prior lineage
      so it stays ineligible (keeps routing) until the operator reconciles it — its live
      content does NOT descend from render(target). Adopted / merged / content-unchanged
      live content DOES descend from render(target), so its lineage advances.
    """
    routed = routed_relpaths or set()
    new_manifest = json.loads(json.dumps(manifest))  # deep copy, JSON-clean
    new_manifest["foundation_bundle_version"] = target_version
    if target_entry.get("source_commit"):
        new_manifest["source_commit"] = target_entry["source_commit"]
    if target_generator_version:
        new_manifest["generator_version"] = target_generator_version
    files_block = new_manifest.get("managed_files")
    if not isinstance(files_block, dict):
        files_block = new_manifest.get("files")

    for rel in list(foundation_entries.keys()):
        target_text = theirs_rendered.get(rel)
        if target_text is None:
            # Dropped from the target's render surface — no longer managed.
            files_block.pop(rel, None)
            continue
        entry = files_block.get(rel, {})
        entry["base_hash"] = "sha256:" + sha256_bytes(target_text.encode("utf-8"))
        entry["base_content_hash"] = _content_hash(target_text)
        if rel in staged_writes:
            # Cleanly written (adopted or section-merged): the live file now equals the
            # staged bytes; advance the merge-ancestor pointer to what we actually wrote
            # (== target render for adopted; == merged content for a clean merge).
            entry["current_hash_last_seen"] = "sha256:" + sha256_bytes(
                staged_writes[rel].encode("utf-8")
            )
        if rel not in routed:
            # Live content descends from render(target) (adopted / merged / unchanged) —
            # restore lineage to current so a future drift is merge-eligible. A routed
            # file keeps its prior lineage (left absent if it had none) and stays
            # ineligible until reconciled.
            entry[LIVE_LINEAGE_VERSION_FIELD] = target_version
        files_block[rel] = entry

    # Copy-kind + new-in-target file entries: merge advanced entries for existing managed
    # copy files (base_hash / base_content_hash / lineage) and add new-file entries.
    if new_copy_entries:
        for rel, entry in new_copy_entries.items():
            existing = files_block.get(rel)
            if existing is not None:
                # Already-managed copy file: update hashes + lineage, preserve other fields.
                merged = dict(existing)
                merged.update(entry)
                files_block[rel] = merged
            else:
                # Genuinely new file: add the full entry.
                files_block[rel] = dict(entry)

    # Operating-layer render-kind entries (step 4c): advance base hashes + lineage.
    # Same semantics as copy-kind — all already-managed files; no new-file creation here
    # (that is a separate follow-on task for SURFACE_NEW render-kind operating files).
    if new_ol_entries:
        for rel, entry in new_ol_entries.items():
            existing = files_block.get(rel)
            if existing is not None:
                updated = dict(existing)
                updated.update(entry)
                files_block[rel] = updated
            else:
                files_block[rel] = dict(entry)

    # Control-plane refresh entries (step 4d): advance base hashes + lineage for the
    # wizard-authored guidance files (e.g. .wizard/UPGRADING.md), creating the entry if a
    # system predated it. The merge_strategy here is authoritative (control_plane_refresh);
    # see the hygiene pass below, which preserves it for control-plane-source files.
    cp_relpaths: set = set()
    if new_cp_entries:
        for rel, entry in new_cp_entries.items():
            cp_relpaths.add(rel)
            existing = files_block.get(rel)
            if existing is not None:
                updated = dict(existing)
                updated.update(entry)
                files_block[rel] = updated
            else:
                files_block[rel] = dict(entry)

    # Fork 1(c) hygiene: refresh merge_strategy for every surviving managed file from the
    # TARGET contract (same target-contract precedence the apply + plan resolve with), so a
    # stale manifest value (e.g. an older emit's warn_on_drift on a file later reclassified
    # operator_review) does not persist past the upgrade and keep mislabeling the file.
    # Files absent from the target contract keep their recorded strategy.
    if target_contract_by_relpath and isinstance(files_block, dict):
        for rel, entry in files_block.items():
            if not isinstance(entry, dict):
                continue
            # Control-plane-refresh files keep the authoritative control_plane_refresh
            # strategy set in step 4d — a target contract that still records an older
            # value (e.g. a released bundle whose UPGRADING.md entry predates this policy)
            # must not downgrade it back to a non-refreshing strategy.
            if rel in cp_relpaths:
                continue
            entry["merge_strategy"] = resolve_merge_strategy(
                target_contract_by_relpath.get(rel), entry.get("merge_strategy", ""))

    return new_manifest
