"""Recovering the HISTORICAL render closure for an already-emitted project, and deciding
whether a recovered candidate may be trusted.

THE PROBLEM THIS EXISTS FOR
    A version-pinned render reads MAINTAINED, UNVERSIONED assets. When one of those assets
    is legitimately edited, every project emitted BEFORE the edit stops being able to
    reproduce the document hashes its own manifest recorded, and its next upgrade refuses
    -- correctly, because the merge base it would compute is no longer trustworthy.

    Reproducing that recorded state needs the assets AS THEY WERE at emit time. Those bytes
    usually survive on the operator's own disk: the tool refuses to update itself without
    first copying the whole toolkit to a preserved sibling, and it never prunes those
    copies. Since a project can only meet a newer bundle after an update, the failing
    population is the population that updated -- which is the population the update
    mechanism has written a preserved copy for.

    THAT IS A PROPERTY OF THE MECHANISM, NOT A GUARANTEE ABOUT THE DISK, and the difference
    is why this module reports "no candidates" as its own distinct outcome rather than
    treating recovery as always possible. Nothing stops a person deleting a preserved copy,
    and nothing here would know. The honest claim is that the mechanism never omits one and
    never removes one; what happens to it afterwards is outside anything this code can see.

THE SAFETY ARGUMENT, WHICH IS THE WHOLE DESIGN
    A recovered candidate is accepted ONLY when the render it produces reproduces EVERY
    managed entry's recorded hash, AS ALREADY RECORDED. The record is never rewritten.

    That inversion is the point. Rewriting the record so that today's engine can reproduce
    it makes the check certify its own newly-chosen answer -- and worse, the recorded hash
    is the ANCESTOR of the three-way merge, so substituting today's render for it makes the
    merge read an upstream asset change as an operator-authored edit and preserve it
    INSTEAD of applying the upgrade. Here the existing record is the ORACLE and the
    recovered bytes are the CLAIM.

    Whole-set, never any-set: a candidate reproducing two of three entries is WRONG rather
    than partial, because it would supply a wrong ancestor for the third. Any accepted
    candidate is therefore as good as any other, which is why the ORDER candidates are
    offered in is a cost-and-reporting choice and not a safety one.

    ★ WHAT ACCEPTANCE DOES **NOT** PROVE, corrected 2026-08-24 after a cross-vendor round
    found the gap. An earlier version of this docstring called acceptance "self-certifying".
    IT IS NOT, and the reason is one layer down: the recorded hash is taken over
    CANONICALIZED bytes -- `sha256_bytes` hashes `canonicalize_bytes`, which strips a BOM,
    converts CRLF to LF, and blanks whitespace-only lines -- while the three-way merge
    consumes the RAW rendered string. So a candidate that reproduces every recorded hash has
    proved its render is CANONICALLY EQUIVALENT to the ancestor, NOT byte-identical to it.

    Nor does acceptance establish PROVENANCE. A preserved copy is an ordinary directory: its
    name and existence are all that identify it, so "this reproduces the record" is evidence
    about rendered output and never proof that the directory is the historical one. The
    honest description is a VERIFIED RECONSTRUCTION OVER THE COVERED SURFACE. Both bounds
    are inherited from the existing gate; what a recovery path adds is a far wider set of
    reachable inputs, which is why they are written down here rather than left implicit.

WHAT THIS MODULE DELIBERATELY DOES NOT DO
    It performs NO comparison of its own. The conformance gate already requires every entry
    to reproduce; a second whole-set comparison here would be a second copy of one decision,
    which is the defect shape this codebase has produced most often. The verifier is
    injected, and `gate_verdict` classifies the gate's own outcome by exception TYPE rather
    than by matching its message text -- the message is already spelled by the engine, and a
    second spelling here would break the moment the wording changed.

    It also does NOT repair anything. A candidate that verifies tells you the refusal is
    localised to the recovered asset. That is a DIAGNOSIS. Delivering the upgrade under a
    recovered closure is a separate, reviewed act, and nothing here performs it.

SCOPE
    A candidate is ALL-OR-NOTHING: a root must carry EVERY declared asset or it is not
    offered. A root holding some of them would produce a closure mixing HISTORICAL and
    AMBIENT sources -- a render of a state that never existed on anyone's disk, which could
    reproduce the recorded hashes by luck whenever the missing asset happens not to have
    moved, and would then be accepted as a verified historical closure while being no such
    thing.

    THIS DOCSTRING DOES NOT ENUMERATE WHICH FIELDS ARE LIVE, and that is deliberate. An
    earlier version did, and it was stale within one increment -- prose is what goes stale.
    The closure's declared fields, the resolvers below, and the render's own threading are
    each pinned by tests that fail when they disagree: one asserts a resolver exists per
    declared field, another asserts every declared field makes the render REFUSE when
    pointed at a path that does not exist. Widening the closure is therefore a change that
    tells you what else it needs, rather than one that silently produces partial candidates.

    Stdlib-only / pip-free. Reads only; writes nothing anywhere.
"""
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Sequence, Tuple

SOURCE_INSTALLED_TOOLKIT = "installed-toolkit"
SOURCE_SELF_UPDATE_BACKUP = "preserved-toolkit-copy"

DECLARED_CLOSURE_SOURCES = (SOURCE_INSTALLED_TOOLKIT, SOURCE_SELF_UPDATE_BACKUP)
"""The source kinds, DECLARED and ordered -- never a scan for anything that looks like a
registry. A new source cannot join the recovery path silently; it has to be added here,
where a reader will see it.

The installed copy is offered first because it is the cheapest to reach. It will usually
NOT be the winner: the operator can only reach a newer bundle after an update, and the
update that makes the assets diverge is the same act that replaces the installed copy. The
preserved copy it wrote just beforehand is what carries the historical bytes."""

VERDICT_CONFORMS = "conforms"
VERDICT_DIFFERS = "differs"
VERDICT_UNDETERMINED = "undetermined"

DECLARED_VERDICTS = (VERDICT_CONFORMS, VERDICT_DIFFERS, VERDICT_UNDETERMINED)
"""Three states, not two. "Could not establish" is not "established that this candidate is
wrong": reporting the first as the second rules out a candidate nobody ever read. The same
ranking the build-side preflight already applies to its own exit codes."""


class ClosureRecoveryError(Exception):
    """The recovery path could not be set up at all. Distinct from any verdict about a
    candidate: this means the question was never asked."""


class ClosureCandidate(NamedTuple):
    """One place the historical assets might be, resolved and ready to hand to a render."""
    source: str
    label: str
    closure: Any  # a bundle_templates.RenderAssetClosure


class Adjudication(NamedTuple):
    """What happened, in enough detail that a refusal can name what it tried.

    `accepted` is the candidate whose render reproduced EVERY recorded entry, or None.
    `verdicts` is (label, verdict) in the order tried, stopping at the first acceptance.
    `undetermined` collects the reasons candidates could not be read at all.
    `no_candidates` distinguishes "there was nowhere to look" from "looked and none worked".
    """
    accepted: Optional[ClosureCandidate]
    verdicts: List[Tuple[str, str]]
    undetermined: List[str]
    no_candidates: bool


_ASSET_RESOLVERS = (
    ("model_tiers_dir", "model_tiers", "default_registry_dir"),
    ("corpus_pack_path", "corpus_loader", "default_corpus_pack_path"),
    ("corpus_contract_path", "corpus_loader", "default_corpus_contract_path"),
    ("hash_baseline_contract_path", "manifest_contract", "default_contract_path"),
)
"""One resolver per DECLARED closure field: the function the running code ALREADY calls to
find that asset's ambient copy. Inverting those is how a candidate root gets pointed at the
same relative place, with nothing re-spelled here.

Asserted against the closure's own `_fields`, so a field added without a resolver named for
it fails rather than silently producing candidates that are missing that asset."""


def asset_relpaths() -> "dict":
    """Where each declared asset sits BELOW a toolkit root, keyed by closure field.

    Each resolver locates its asset from its OWN module's file location, and every one of
    these modules lives at `<toolkit root>/scripts/lib/`, so the root is that module's
    third parent and the relpath is what remains. Derived per resolver rather than assumed
    uniform, because the four assets sit at DIFFERENT depths -- the registry is a directory
    three segments down, the packs and contracts are files four down -- and a single
    hardcoded depth would silently mis-locate three of the four.

    FAIL-CLOSED: if a resolver's ambient path does not land under the root derived from its
    own module, the layout has moved. Refusing is the only safe answer -- guessing would
    enumerate candidates from the wrong directory and report "no candidates", which is
    fail-closed in outcome but for a reason nobody could see.

    Raises ClosureRecoveryError. Reads only; resolves paths without touching them."""
    import importlib

    out = {}
    for field, module_name, fn_name in _ASSET_RESOLVERS:
        module = importlib.import_module(module_name)
        ambient = Path(getattr(module, fn_name)()).resolve()
        root = Path(module.__file__).resolve().parents[2]
        try:
            out[field] = ambient.relative_to(root)
        except ValueError as exc:
            raise ClosureRecoveryError(
                f"cannot locate {field} relative to a toolkit root: {module_name}."
                f"{fn_name}() resolved to {ambient}, which is not under {root} (the root "
                f"derived from {module_name}'s own location). The toolkit layout has "
                "changed and the recovery path must be updated deliberately.") from exc
    return out


def _candidate_for(root: Path, source: str,
                   relpaths: "dict") -> Optional[ClosureCandidate]:
    """A candidate, or None when this root does not carry EVERY declared asset.

    ALL-OR-NOTHING, and this is the fail-closed half of the design. A root holding three of
    four assets would produce a closure mixing HISTORICAL and AMBIENT sources -- a render of
    a state that never existed on anyone's disk. Worse, it could reproduce the recorded
    hashes by luck whenever the missing asset happens not to have moved, and would then be
    accepted as a verified historical closure while being no such thing.

    Absence is likewise NOT a weaker candidate -- it is not one. Admitting a root whose
    assets are missing would spend a verification on paths that cannot produce a base, and
    would report `differs` where the truth is `absent`."""
    resolved = {}
    for field, rel in relpaths.items():
        target = root / rel
        if not target.exists():
            return None
        resolved[field] = target
    from bundle_templates import RenderAssetClosure  # type: ignore
    return ClosureCandidate(source=source, label=root.name,
                            closure=RenderAssetClosure(**resolved))


def enumerate_candidate_closures(toolkit_dir: Path) -> List[ClosureCandidate]:
    """Every place this toolkit's historical assets might be, in declared order.

    Reads only. Never raises for a missing or unreadable sibling: a place that cannot be
    read contributes no candidate, and an empty result is a real outcome the adjudicator
    reports distinctly."""
    from self_update import preserved_toolkit_copies  # type: ignore

    toolkit_dir = Path(toolkit_dir)
    relpaths = asset_relpaths()
    out: List[ClosureCandidate] = []
    installed = _candidate_for(toolkit_dir, SOURCE_INSTALLED_TOOLKIT, relpaths)
    if installed is not None:
        out.append(installed)
    for copy_dir in preserved_toolkit_copies(toolkit_dir):
        candidate = _candidate_for(copy_dir, SOURCE_SELF_UPDATE_BACKUP, relpaths)
        if candidate is not None:
            out.append(candidate)
    return out


def gate_verdict(candidate: ClosureCandidate,
                 *, check: Callable[[Any], None]) -> Tuple[str, str]:
    """Classify ONE candidate by RUNNING the conformance gate, never by re-deriving it.

    `check` takes the candidate's closure and returns normally when the render reproduces
    every recorded entry, raising the engine's own refusal when it does not.

    Discrimination is by exception TYPE. The refusal message is already spelled by the
    engine and by the build-side preflight, so matching its text here would be a third
    spelling of a shared string and would break the moment the wording moved.

    ONE INHERITED BOUND, stated rather than overridden: the gate itself folds an
    operating-layer RENDER failure into its mismatch list, so such a case arrives here as
    `differs`. That is the engine's classification and this function delegates to it; a
    second, disagreeing classification is exactly what this module exists not to grow."""
    from upgrade_apply import UpgradeApplyError  # type: ignore
    try:
        check(candidate.closure)
    except UpgradeApplyError as exc:
        return (VERDICT_DIFFERS, str(exc))
    except Exception as exc:  # noqa: BLE001 - any other failure is "could not establish"
        return (VERDICT_UNDETERMINED, f"{type(exc).__name__}: {exc}")
    return (VERDICT_CONFORMS, "")


def _normalise(returned: Any) -> Tuple[str, str]:
    """Accept either a bare verdict or a (verdict, reason) pair, and REFUSE anything else.

    Nothing may pass by default: an unrecognised verdict is a programming error, and the
    safe reading of one is not `pass`."""
    reason = ""
    verdict = returned
    if isinstance(returned, tuple):
        verdict = returned[0]
        if len(returned) > 1 and returned[1]:
            reason = str(returned[1])
    if verdict not in DECLARED_VERDICTS:
        raise ValueError(
            f"unrecognised closure verdict {verdict!r}; expected one of "
            f"{list(DECLARED_VERDICTS)}. An unrecognised verdict is never treated as a "
            "pass.")
    return (verdict, reason)


def adjudicate(candidates: Sequence[ClosureCandidate],
               verify: Callable[[ClosureCandidate], Any]) -> Adjudication:
    """Hand each candidate to `verify` in order; accept the FIRST that conforms.

    Stops at the first acceptance -- a conforming candidate reproduced every recorded
    entry, so there is nothing a later one could add.

    An earlier UNDETERMINED candidate does not poison a later conforming one: acceptance is
    a property of the accepted candidate's own render, and is true regardless of what
    happened while reading a different directory. But when nothing conforms AND something
    was undetermined, the outcome is undetermined rather than a refusal, because the two
    are different facts about how much we actually established."""
    verdicts: List[Tuple[str, str]] = []
    undetermined: List[str] = []
    if not candidates:
        return Adjudication(accepted=None, verdicts=[], undetermined=[],
                            no_candidates=True)
    for candidate in candidates:
        verdict, reason = _normalise(verify(candidate))
        verdicts.append((candidate.label, verdict))
        if verdict == VERDICT_CONFORMS:
            return Adjudication(accepted=candidate, verdicts=verdicts,
                                undetermined=undetermined, no_candidates=False)
        if verdict == VERDICT_UNDETERMINED:
            undetermined.append(f"{candidate.label}: {reason}" if reason else candidate.label)
    return Adjudication(accepted=None, verdicts=verdicts, undetermined=undetermined,
                        no_candidates=False)
