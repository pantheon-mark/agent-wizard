"""Bundle-resident template resolution (the single frozen template home).

The system bundle's `system-artifacts.json` declares, per emitted operator-project
file (`relpath`), the bundle-resident template it is produced from (`template_path`,
relative to the bundle directory). This module is the ONE place that resolves a
file's `relpath` to its frozen bundle template, so that emit (and a future
upgrade-render) read wizard-authored templates from exactly ONE source — the
versioned bundle — instead of the live `wizard/templates/`, `wizard/agents/`,
`wizard/scripts/` working trees.

Fail-closed: bundle-sourced means there is NO live fallback. A missing
contract, a `relpath` absent from the contract, or a `template_path` that does not
resolve inside the bundle RAISES — the emitter must not silently fall back to a live
template (that would defeat the frozen-home / replay-conformance guarantee).

Only the operating-layer + scaffold templates resolve through here. Foundation-doc
templates were already bundle-sourced (generator.render_foundation_docs reads them
from `<bundle>/templates/<doc>.md` via the registry path); this module does not
change that path.

Stdlib-only, pip-install-free.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple


class BundleTemplateError(Exception):
    """Raised when a bundle template cannot be resolved (missing contract, unknown
    relpath, or a template_path that escapes / does not exist in the bundle).
    Fail-closed: no live-tree fallback."""


CONTRACT_BASENAME = "system-artifacts.json"


def wizard_subroot(build_repo_root: Path) -> Path:
    """Resolve the toolkit subroot that directly contains `foundation-bundles/`.

    Layout-agnostic (operator-reach C1'): the toolkit ships two ways and the bundle
    directories live at different depths relative to the value callers pass as
    ``build_repo_root``:

      * BUILD-REPO  : the value IS the repo root and bundles are under `wizard/` ->
        the subroot is `<build_repo_root>/wizard`.
      * PUBLIC-CLONE / toolkit-root: the value IS already the toolkit root (the dir
        that holds `registry/` + `foundation-bundles/`, e.g. resolve_toolkit_root(...))
        -> the subroot is the value itself (no `wizard/` segment exists in the split).

    The PRIMARY canonical bundle-directory resolution is registry-relative
    (`upgrade.resolve_bundle_dir`); this helper is the transitional bridge for the
    render engine, which receives only a root path (no registry). It keys on the
    structural invariant "the subroot is the dir that holds `foundation-bundles/`" —
    not on string-matching a path — and falls back to the legacy `wizard/`-prefixed
    subroot when the value is a build-repo root.
    """
    if (build_repo_root / "foundation-bundles").is_dir():
        return build_repo_root
    return build_repo_root / "wizard"


def _bundle_dir(version: str, build_repo_root: Path) -> Path:
    return wizard_subroot(build_repo_root) / "foundation-bundles" / version


def bundle_has_operating_layer(version: str, build_repo_root: Path) -> bool:
    """Return True iff the named bundle carries a system-artifacts.json contract
    (i.e. it declares the operating-layer template home). Foundation-only bundles
    (v0.3.0/v0.4.0/v0.5.0 and earlier) return False; the emitters skip the
    operating-layer files gracefully when this returns False."""
    return (_bundle_dir(version, build_repo_root) / CONTRACT_BASENAME).is_file()


@lru_cache(maxsize=None)
def operating_layer_source_version(build_repo_root_str: str) -> str:
    """DEPRECATED — used only by the ``_verify_template_dependencies`` prewrite
    guard in operator_system_emitter (which still needs to locate the
    contract-bearing bundle for legacy callers).  Emit paths now call
    ``bundle_has_operating_layer`` + ``read_bundle_template`` with the explicit
    ``bundle_version`` from the plan instead of discovering the "latest" bundle.

    Resolved as the lexically-greatest bundle version directory that contains a
    `system-artifacts.json`. Fail-closed if none exists."""
    build_repo_root = Path(build_repo_root_str)
    bundles_root = wizard_subroot(build_repo_root) / "foundation-bundles"
    candidates = []
    if bundles_root.is_dir():
        for child in bundles_root.iterdir():
            if child.is_dir() and (child / CONTRACT_BASENAME).is_file():
                candidates.append(child.name)
    if not candidates:
        raise BundleTemplateError(
            f"no bundle carries a {CONTRACT_BASENAME} under {bundles_root}; cannot locate "
            f"the operating-layer template home (fail-closed, no live fallback)"
        )
    # Version strings are vMAJOR.MINOR[.PATCH]; sort by parsed tuple for correctness.
    def _key(v: str):
        core = v.lstrip("v")
        parts = []
        for p in core.split("."):
            parts.append(int(p) if p.isdigit() else -1)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])
    return max(candidates, key=_key)


@lru_cache(maxsize=None)
def _contract_template_paths(version: str, build_repo_root_str: str) -> Tuple[Tuple[str, str], ...]:
    """Load the version's managed-artifacts contract; return an immutable tuple of
    (relpath, template_path) pairs. Cached per (version, repo-root) — the contract is
    a frozen build-time artifact."""
    build_repo_root = Path(build_repo_root_str)
    contract_path = _bundle_dir(version, build_repo_root) / CONTRACT_BASENAME
    if not contract_path.is_file():
        raise BundleTemplateError(
            f"system-artifacts contract not found for bundle {version!r} at {contract_path}; "
            f"bundle-sourced templates require the contract (no live fallback)"
        )
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BundleTemplateError(
            f"system-artifacts contract for bundle {version!r} is not valid JSON: {exc}"
        ) from exc
    pairs = []
    for entry in contract.get("artifacts", []):
        rel = entry.get("relpath")
        if rel is None:
            raise BundleTemplateError(
                f"contract entry missing relpath in bundle {version!r}: {entry!r}"
            )
        # Control-plane-emitted entries (source=control_plane) are produced by a Python
        # emitter, not a bundle template — they carry no template_path and are not
        # resolvable here (the emitter never asks for them).
        tp = entry.get("template_path")
        if tp is None:
            continue
        pairs.append((rel, tp))
    return tuple(pairs)


def _template_map(version: str, build_repo_root: Path) -> Dict[str, str]:
    return dict(_contract_template_paths(version, str(build_repo_root)))


PER_AGENT_FILES = {
    "templates/scripts/agent_invocation_template.sh": "agents/scripts/{agent}.sh",
    "templates/agents/agent_prompt_template.md": "agents/prompts/{agent}_prompt.md",
}
"""Each template rendered once PER AGENT, with the project path it is rendered to."""


def _per_agent_template(relpath: str) -> Optional[str]:
    """The per-agent template `relpath` would be rendered from, or None."""
    for template, pattern in PER_AGENT_FILES.items():
        head, tail = pattern.split("{agent}")
        name = relpath[len(head):len(relpath) - len(tail)]
        if name and "/" not in name and relpath == pattern.format(agent=name):
            return template
    return None


def artifact_note_for(notes: Dict[str, Any], relpath: str) -> Any:
    """A release's note on `relpath`. A note on per-agent files is keyed by their pattern,
    because a release cannot know what each project's agents are called."""
    template = _per_agent_template(relpath)
    return notes.get(relpath) or (notes.get(PER_AGENT_FILES[template]) if template else None)


def artifacts_for_project(
    artifacts: List[Dict[str, Any]], capsule: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Contract entries with the per-agent ones rewritten for THIS project's own agents.

    A bundle's contract was generated from one project, so its per-agent entries name that
    project's agents. The setup record names this one's. A project with no specialist agents
    gets no per-agent entries; a record too old to say (no per-file block) changes nothing."""
    recorded = ((capsule or {}).get("operating") or {}).get("by_relpath")
    if not recorded:
        return list(artifacts)
    agents = sorted({str(v["AGENT_NAME"]) for v in recorded.values()
                     if isinstance(v, dict) and "AGENT_MODEL" in v and v.get("AGENT_NAME")})
    out, seen = [], set()
    for entry in artifacts:
        template = entry.get("template_path")
        if template not in PER_AGENT_FILES:
            out.append(entry)
        elif template not in seen:
            seen.add(template)
            out += [dict(entry, relpath=PER_AGENT_FILES[template].format(agent=a)) for a in agents]
    return out


def contract_for_project(
    contract: Optional[Dict[str, Any]], capsule: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The contract an UPGRADE uses for this project (see `artifacts_for_project`).

    Without the rewrite, a project whose agents have other names had their files skipped by
    every upgrade, and the reported result was still `applied`.

    OPT-IN by the contract's `agent_entries` field, because the replay check runs against
    the version a project is ON. Under a contract without the field those files were never
    kept current, so holding them to that version would refuse the upgrade."""
    if not contract or contract.get("agent_entries") != "recorded_agents":
        return contract
    return dict(contract, artifacts=artifacts_for_project(contract.get("artifacts", []), capsule))


def bundle_template_path(version: str, relpath: str, build_repo_root: Path) -> Path:
    """Resolve an operator-project `relpath` to its frozen bundle template path.

    Fail-closed: raises BundleTemplateError if the relpath is not declared in the
    contract, or the declared template_path does not resolve to a file inside the
    bundle (no traversal, no live-tree fallback)."""
    tmap = _template_map(version, build_repo_root)
    per_agent = _per_agent_template(relpath)
    if relpath not in tmap and per_agent in tmap.values():
        tmap[relpath] = per_agent  # an agent the contract does not name (see PER_AGENT_FILES)
    if relpath not in tmap:
        raise BundleTemplateError(
            f"no managed-artifacts contract entry for {relpath!r} in bundle {version!r}; "
            f"cannot bundle-source its template (fail-closed, no live fallback)"
        )
    bundle_dir = _bundle_dir(version, build_repo_root)
    tpl = (bundle_dir / tmap[relpath]).resolve()
    # Guard against path traversal outside the bundle.
    if not str(tpl).startswith(str(bundle_dir.resolve()) + "/"):
        raise BundleTemplateError(
            f"template_path for {relpath!r} escapes bundle {version!r}: {tmap[relpath]!r}"
        )
    if not tpl.is_file():
        raise BundleTemplateError(
            f"bundle template for {relpath!r} not found at {tpl} (bundle {version!r})"
        )
    return tpl


def read_bundle_template(version: str, relpath: str, build_repo_root: Path) -> str:
    """Read a bundle template's text by operator-project relpath. Fail-closed."""
    return bundle_template_path(version, relpath, build_repo_root).read_text(encoding="utf-8")


class _DerivationShim:
    """A minimal stand-in for an EmissionPlan, carrying ONLY the fields the
    scaffold/corpus derivation helpers read (`system_shape`, `foundation_doc_inputs`,
    `foundation_only_mode`). At upgrade time there is no live EmissionPlan — the capsule
    plus the manifest carry everything the derivation needs, and the corpus/scaffold
    helpers reach only these three attributes."""

    def __init__(self, system_shape: str, foundation_doc_inputs: Dict[str, str]):
        self.system_shape = system_shape
        self.foundation_doc_inputs = foundation_doc_inputs
        self.foundation_only_mode = False


class RenderAssetClosure(NamedTuple):
    """WHERE a render reads its MAINTAINED, UNVERSIONED assets from. A DECLARED field set.

    WHY THIS EXISTS. Three of these assets are resolved from the loader module's own
    ``__file__``, not from ``build_repo_root``, so a render could not be pointed away from
    them at all. Editing one retroactively falsified every already-emitted project's
    recorded document hashes, and the next upgrade refused -- correctly, and naming no
    repair. Reproducing an OLD baseline requires reading the assets as they were, while the
    TARGET render must read today's; both go through one function, so the source has to be a
    per-call input rather than an ambient fact.

    A DECLARED FIELD SET, never a directory scan -- the same shape this codebase uses
    wherever a remediation must be a declared member of a set some real flow iterates,
    rather than something a caller has to remember: a new asset cannot
    join the closure silently -- it has to be added here, where a reader will see it.

    ``None`` on a field means "resolve it the way this build always has". A closure that
    names a path REFUSES if the path is absent; it never falls back to the ambient asset,
    because a silent fallback would reintroduce the very defect the closure exists to close
    and would do it invisibly.

    ALL FOUR FIELDS ARE HONOURED. Three reach the OPERATING-LAYER derivation
    (``model_tiers_dir``, ``corpus_pack_path``, ``corpus_contract_path``); the fourth,
    ``hash_baseline_contract_path``, reaches the FOUNDATION leg, which renders through a
    different function and never touches the operating-layer derivation at all -- that
    asymmetry is why the foundation leg showed no drift while the operating layer showed
    three files.

    THIS PARAGRAPH IS NOT THE AUTHORITY ON WHICH FIELDS ARE LIVE, and deliberately so. For
    three increments it carried a prose disclaimer about which fields were wired, and prose
    is what goes stale. A test now asserts, per declared field, that a closure naming a
    non-existent path makes the render REFUSE and that the refusal NAMES that path -- so a
    field added here without being wired fails there, and a field silently falling back to
    the ambient asset fails there too. Add a field, and you are made to say where it is
    honoured.
    """
    model_tiers_dir: Optional[Path] = None
    corpus_pack_path: Optional[Path] = None
    corpus_contract_path: Optional[Path] = None
    hash_baseline_contract_path: Optional[Path] = None


def _closure_path(asset_closure, field: str) -> Optional[Path]:
    """Read ONE declared closure field, coerced to a `Path` or left as `None`.

    The one place a closure field is read, so "absent means resolve it the way this build
    always has" is decided once rather than at each loader call. `None` is returned
    unchanged BECAUSE every loader downstream treats `None` as exactly that, which is what
    makes passing a field straight through equivalent to the ambient call.

    Coercion exists because the loaders differ: some do `Path(x) / ...` internally and one
    calls `.open()` on the value directly, so a bare string would work at three call sites
    and fail at the fourth. Normalising here means the closure can carry either.

    Reading by `getattr` rather than attribute access keeps `asset_closure=None` -- the
    default on every threaded signature -- a valid input with no caller-side branch."""
    value = getattr(asset_closure, field, None)
    return None if value is None else Path(value)


MAINTAINED_ASSET_TREE = "v0"
"""The shared, MUTABLE tree the maintained render assets have always lived in.

It sits inside `foundation-bundles/` alongside the released bundles and holds all four
assets, so a resolver that only asked "does this directory have the files" would treat it
as a released bundle. It is not one: it is the mutable fallback that bundle-scoped copies
exist to escape, and the whole point of a version-scoped closure is that reading it is
what makes a version-pinned render irreproducible. **Refused BY THIS NAME**, never by
whether some registry happens to list it -- a registry lookup would make the refusal
depend on a second source that can move, and inferring "is this a real version" from the
directory's contents is identity read off incidental structure.
"""

_KIND_DIR = "dir"
_KIND_FILE = "file"

_BUNDLE_SCOPED_ASSETS = (
    ("model_tiers_dir", ("model-tiers",), _KIND_DIR),
    ("corpus_pack_path", ("corpus", "inherited-corpus-v1.json"), _KIND_FILE),
    ("corpus_contract_path",
     ("contracts", "inherited-corpus-contract-v1.json"), _KIND_FILE),
    ("hash_baseline_contract_path",
     ("contracts", "foundation-manifest-hash-baseline-v1.json"), _KIND_FILE),
)
"""Where each declared closure asset sits BELOW a bundle dir, with its required KIND.

THE KIND IS DECLARED, NEVER INFERRED FROM THE FIELD NAME. A name ending in `_dir` is
incidental structure, and reading identity off incidental structure is the defect class
this codebase has re-shipped most often. A path of the wrong kind is not a weaker
candidate -- the loader cannot read it at all.

★ THIS IS A SECOND EXPRESSION OF A STRUCTURE THE RECOVERY MODULE ALREADY DERIVES, AND
THAT IS A DELIBERATE, PINNED CHOICE RATHER THAN AN OVERSIGHT. `render_closure_recovery.
asset_relpaths()` derives the same four relpaths from each loader's own ambient resolver,
which is the better source -- nothing re-spelled. It is NOT used here because it derives
its root from a module's `__file__` and RAISES when the ambient path does not sit under
it: importing that into the render path would make a layout it does not recognise brick
every render, and swallowing the error instead would silently drop back to the shared
tree, which reads as success while withholding the payload -- the precise failure this
whole mechanism exists to end. Both directions are worse than a pinned duplicate.

So the two live side by side and `test_bundle_scoped_closure` asserts they AGREE, field
for field and kind for kind, with the maintained-tree segment swapped. Divergence becomes
a red test at build time, which is where this codebase puts enforcement. An agreement pin
catches divergence but not a THIRD copy; do not add one.
"""


def resolve_bundle_scoped_closure(
    version: str,
    build_repo_root: Optional[Path],
) -> Optional[RenderAssetClosure]:
    """The closure a bundle carries INSIDE ITS OWN TREE, or `None` to resolve ambient.

    WHY THE VERSION IS THE ONLY KEY. Every render call site already receives the version
    it is rendering, so deriving the closure from it means there is no separate closure
    argument for the several base-render call sites to disagree about. Two paths that must
    agree is the shape this codebase's defects keep taking; here there is one path.

    ALL-OR-NOTHING, and that is a safety rule rather than tidiness. A tree carrying three
    of the four would yield a closure mixing bundle-scoped and ambient sources -- a state
    that never existed -- and could reproduce a recorded hash by luck whenever the missing
    asset had not moved. So a partial tree resolves to NOTHING.

    `None` IS CORRECT AND IS NOT A FAILURE. Released bundles are immutable and carry no
    copies, so every already-emitted project's current version resolves ambient, which is
    exactly the behaviour that keeps it renderable. This is a fallback at the point where
    the SOURCE is chosen, decided once and wholly; it is NOT the per-field fallback
    `RenderAssetClosure` forbids -- a closure this returns names four paths that were all
    observed present, and a closure that names a path still refuses if it later goes away.
    """
    # NO ROOT MEANS NOTHING TO SCOPE TO. `build_repo_root` is OPTIONAL on the emit
    # entrypoint and was not load-bearing before this resolver existed -- the loaders
    # resolved from their own `__file__`. Raising here would silently promote an optional
    # parameter to a required one, which is what it did: seven tests on that path went
    # from green to TypeError. Handled HERE rather than at each call site, so a future
    # caller cannot reintroduce it.
    if build_repo_root is None or version == MAINTAINED_ASSET_TREE:
        return None
    bundle = _bundle_dir(version, build_repo_root)
    resolved = {}
    for field, parts, kind in _BUNDLE_SCOPED_ASSETS:
        candidate = bundle.joinpath(*parts)
        # The KIND is checked, not just presence: a file where a directory is wanted is
        # not a weaker candidate, it is unreadable, and it would be discovered by the
        # loader failing rather than here declining.
        ok = candidate.is_dir() if kind == _KIND_DIR else candidate.is_file()
        if not ok:
            return None
        resolved[field] = candidate
    return RenderAssetClosure(**resolved)


def derive_scaffold_render_inputs(
    *,
    system_shape: str,
    foundation_doc_inputs: Dict[str, str],
    project_name: str,
    target_version: str,
    build_repo_root: Path,
    asset_closure: Optional["RenderAssetClosure"] = None,
) -> Dict[str, str]:
    """Re-derive the FULL substitution map for the TARGET bundle's scaffold/root
    `render_kind:render` operating-layer files, reproducing exactly what the emitter
    fed `_substitute_placeholders` at setup time.

    The replay capsule deliberately stores only the PERSISTED inputs (foundation_doc_inputs
    + operating.resolved_scaffold_inputs); the DERIVED inputs (the deterministic scaffold
    defaults, the corpus-rendered inherited-principles block, the autonomy-derived
    autonomous-actions body, the resolved model-tier strings, and the corpus rules-library
    body) are NOT stored — they are re-derived from the TARGET bundle/corpus/registry here.
    This is what closes the operating-layer-upgrade delivery gap: persisted-only substitution
    leaves derived placeholders unresolved and the apply refuses.

    Merge precedence mirrors scaffold_emitter.build_scaffold_inputs exactly:
        defaults < foundation_doc_inputs < derived-extra < structural overrides
    where the structural overrides (PROJECT_NAME from the manifest, MODEL_* from the
    maintained tier registry) win LAST — `_plan_derived_inputs` is applied last at emit,
    so PROJECT_NAME is the project's directory-derived name, NOT a foundation_doc_inputs
    value.

    The caller overlays the capsule's persisted `resolved_scaffold_inputs` on top of this
    map (they are persisted, not derived) and runs the bundle's deterministic target-hook
    injection post-pass, reproducing the emitted bytes. Stdlib-only / pip-free.
    """
    # Imports are deferred so importing this module stays light and circular-free; all of
    # these are pip-free (verified on the operator/runtime path).
    from scaffold_emitter import _default_scaffold_inputs  # type: ignore
    from corpus_emitter import (  # type: ignore
        render_claude_md_block,
        render_rules_library_entries,
        _resolved_records,
        INSTALLED_DATE_KEY,
        DEFAULT_INSTALLED_MARKER,
    )
    from corpus_loader import load_corpus_pack  # type: ignore
    from authority_profile import autonomous_actions_summary  # type: ignore
    from model_tiers import load_model_tiers  # type: ignore
    from voice_settings import voice_settings_inputs  # type: ignore

    shim = _DerivationShim(system_shape, dict(foundation_doc_inputs))
    # THE CLOSURE for this leg's assets, honoured HERE and nowhere else, so there is one
    # place that decides where an operating-layer render's maintained assets come from.
    # `None` on a field takes the exact call this build has always made -- that equivalence
    # is pinned by test_render_asset_closure.
    #
    # ONE CALL SHAPE, NO BRANCH, and that is a deliberate simplification of the first
    # version of this seam. Every one of these loaders already treats `None` as "resolve it
    # the way you always have" -- `registry_dir or default_registry_dir()`,
    # `contract_path or default_corpus_contract_path()`, `pack_path or
    # default_corpus_pack_path()` -- so passing the field straight through is EXACTLY the
    # ambient call when the field is absent. The earlier `if _tiers_dir is None: ... else:
    # ...` was two code paths that had to agree about one thing, which is this codebase's
    # most-repeated defect shape; it existed only because `Path(None)` raises, and coercing
    # in one helper removes the reason for it.
    #
    # FAIL CLOSED BY THE LOADER'S OWN CHECK, never a second copy of it. Each of these
    # loaders already raises its own typed error when pointed at something absent
    # (`ModelTiersError` / `CorpusError`) -- measured, not assumed -- so a declared-but-
    # missing path refuses here without this function re-deciding it. An earlier draft DID
    # add an explicit existence check; a mutation left the suite GREEN with that check
    # neutered, which is what proved it bound nothing. It was guard theater and a second
    # implementation of one refusal, so it was deleted rather than kept and tested around.
    # The PROPERTY that matters -- a named path never silently falls back to the ambient
    # asset -- is the loader's, and every declared field is pinned against it by
    # test_render_asset_closure's per-field honoured-somewhere assertion.
    records = load_corpus_pack(
        pack_path=_closure_path(asset_closure, "corpus_pack_path"),
        contract_path=_closure_path(asset_closure, "corpus_contract_path"),
    )
    tiers = load_model_tiers(
        system_shape,
        registry_dir=_closure_path(asset_closure, "model_tiers_dir"),
    )
    created = str(foundation_doc_inputs.get(INSTALLED_DATE_KEY, DEFAULT_INSTALLED_MARKER))

    inputs: Dict[str, str] = dict(_default_scaffold_inputs())
    # foundation_doc_inputs override defaults (build_scaffold_inputs precedence).
    for k, v in (foundation_doc_inputs or {}).items():
        inputs[k] = str(v)
    # Derived-extra: the emitter's scaffold_extra (corpus block + autonomy body + purpose).
    inputs["INHERITED_OPERATING_PRINCIPLES"] = render_claude_md_block(shim, records)
    inputs["AUTONOMOUS_ACTIONS"] = autonomous_actions_summary(
        foundation_doc_inputs.get("AUTONOMY_LEVEL", "1")
    )
    inputs.update(voice_settings_inputs(foundation_doc_inputs))
    core_purpose = str(foundation_doc_inputs.get("CORE_PURPOSE", "")).strip()
    if core_purpose:
        inputs["PROJECT_PURPOSE"] = core_purpose
    # The corpus single-home body (quality/rules_library.md's only derived key).
    inputs["RULES_LIBRARY_ENTRIES"] = render_rules_library_entries(
        _resolved_records(shim, records), created
    )
    # Structural overrides win LAST (mirror scaffold_emitter._plan_derived_inputs).
    inputs["PROJECT_NAME"] = project_name
    inputs["MODEL_HIGH"] = tiers["high"]
    inputs["MODEL_STANDARD"] = tiers["standard"]
    inputs["MODEL_FAST"] = tiers["fast"]
    return inputs
