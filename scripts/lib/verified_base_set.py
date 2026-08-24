"""The VERIFIED BASE SET -- one adjudication, one frozen artifact, every merge-base consumer
reading the same bytes.

THE PROBLEM THIS EXISTS FOR
    A three-way merge needs the ORIGINALLY GENERATED document as its ancestor. That document
    is not stored anywhere; it is re-rendered on demand, and the render reads maintained,
    unversioned assets. Edit one of those assets and every project emitted beforehand stops
    reproducing the document hashes its own record holds -- so the next upgrade refuses,
    correctly, because the ancestor it would compute is no longer trustworthy.

    Recovery can render that ancestor from assets the toolkit preserved on the operator's own
    disk. The question this module answers is how the recovered ancestor REACHES the merge.

WHY CONTENT AND NOT A PATH, WHICH IS THE WHOLE DESIGN
    The first design handed the recovered ASSET PATHS to the apply, leaving each consumer to
    render the ancestor for itself. That was refused, independently, by two reviewers, and the
    concrete reason is worth keeping: there are SEVERAL current-version renders on the apply
    path, and one of them is a SECOND merge base whose own comment justifies itself by citing
    the conformance gate -- *"the gate verified it reproduces the recorded hash, so it is a
    trustworthy merge ancestor"*. Under a recovered closure the gate verifies one thing and
    that render produces another, so the comment stays readable and becomes false.

    A design where every consumer must remember to pass the same recovered inputs is a design
    with a failure mode. So: adjudicate ONCE, render ONCE, freeze the bytes, hand every
    consumer the same object. There is no second render to keep in sync, and the invariant
    stops being something anyone has to remember.

    Prefer a shape with no failure mode over a guard against one.

THE CONTENT IS RAW, AND THAT IS LOAD-BEARING RATHER THAN INCIDENTAL
    The recorded hash is taken over CANONICALIZED bytes -- BOM stripped, CRLF folded to LF,
    whitespace-only lines blanked -- while the section-aware merge consumes the RAW rendered
    string. So an artifact that canonicalized on the way in would hand the merge bytes that
    were never the bytes verified, and the substitution would be INVISIBLE because the hashes
    would still agree. This module therefore stores exactly the string it was given and a
    test pins that a BOM, a CRLF and a whitespace-only line all survive byte for byte.

WHAT ACCEPTANCE PROVES, STATED AT ITS REAL WIDTH
    A VERIFIED RECONSTRUCTION OVER THE COVERED SURFACE. Nothing wider, and the two bounds are
    inherited from the gate rather than introduced here:

    * CANONICAL EQUIVALENCE, NOT BYTE IDENTITY, for the reason above.
    * NO PROVENANCE AT ALL. A preserved copy is an ordinary directory; its name and existence
      are all that identify it. "This reproduces the record" is evidence about rendered
      output, never proof that the directory is the historical one.

    An earlier draft of this design called that "self-certifying". It is not, and the honest
    phrase lives here, in the module that acts on it, rather than only in a design note.

THIS ARTIFACT IS NOT AUTHORITY, AND HOLDING ONE IS NOT PERMISSION TO USE IT
    Recorded explicitly because the tempting reading is the wrong one. Recovering an ancestor
    is narrower than an upgrade in WRITE TARGETS -- it changes no additional operator file --
    but it is NOT narrower in authority: it reads directories nothing previously read, admits
    new sources as eligible evidence, decides which raw bytes become the merge ancestor, and
    turns an existing refusal into permission to continue. That is orthogonal ADDITIONAL
    authority. Whether it may be exercised is decided elsewhere, by a disclosed approval; the
    existence of a verified artifact settles only that the reconstruction checks out.

WHAT THIS MODULE DELIBERATELY DOES NOT DO
    It performs NO comparison and NO hashing. The conformance gate is the one whole-set
    comparison in this codebase; a second copy here would be two paths that must agree, which
    is the defect shape this codebase has produced more often than any other. The recorded
    hashes are RECEIVED and carried, never recomputed -- and a test fails if `sha256`,
    `hashlib` or `canonicalize_bytes` is executed anywhere in this file.

    It also performs NO RENDER. The content arrives already rendered. If this module could
    render, it would be a second producer of the ancestor, which is the exact failure the
    content-not-a-path shape removes -- so a test fails if a render entrypoint is called here.

ITS CALLERS ARE DECLARED, AND THERE IS EXACTLY ONE
    `tools/check_replay_conformance_preflight.py` -- the build-side release check that asks
    whether a release is appliable to a given operator project.

    THAT CALLER IS A DIAGNOSIS, NOT AN APPLY, and the distinction is why it is the first one.
    It reports and changes nothing, so it needs no operator approval and is not governed by
    the disclosure question that decides whether recovery may run on the apply path. An
    apply-side caller is a separate, reviewed act and is deliberately absent.

    IT ASSEMBLES FROM THE GATE'S OWN VERIFIED RENDER, which is the property that matters and
    the reason this module had no caller at all when it was first written. The conformance
    gate used to have ZERO return statements: it rendered both legs, compared them, and
    discarded them. A caller written then would have had to render a SECOND time to obtain
    content -- and an artifact built from a different render than the one that verified is
    exactly the inconsistency this design exists to remove. So the gate now SURFACES what it
    checked (`ReplayConformanceRender`), the preflight captures that return, and this module
    freezes it. ONE render, verified and carried.

    A test pins the caller set BOTH WAYS: an undeclared importer fails, and so does a declared
    caller that does not actually import -- the mirror defect, where a declaration reads as
    coverage that is not there. So neither this paragraph nor that list can go stale quietly.

    Stdlib-only / pip-free. Builds an in-memory object; writes nothing anywhere.
"""
from types import MappingProxyType
from typing import Any, Mapping, NamedTuple, Sequence, Tuple

OUTCOME_VERIFIED_RECONSTRUCTION = "verified_reconstruction_over_covered_surface"
"""The one phrase for what acceptance established, spelled ONCE.

Deliberately not "verified", not "authentic", not "self-certifying" and not "byte-identical":
each of those claims something the check does not establish, and three of them were actually
written down in earlier drafts of this design before being measured false."""


class VerifiedBaseSetError(Exception):
    """The artifact could not be assembled, or was asked for something it does not cover.

    One exception type for both, deliberately: in either case the caller has NOT got a
    trustworthy ancestor, and a caller that distinguishes them is a caller looking for a
    reason to continue without one."""


class BaseEntry(NamedTuple):
    """One managed relpath's verified ancestor.

    `recorded_hash` travels WITH the content on purpose. A consumer can then see what this
    content was checked against without going back to the manifest -- and, more importantly,
    cannot be handed content whose verification it has no record of."""
    relpath: str
    content: str
    recorded_hash: str


class VerifiedBaseSet:
    """A frozen set of verified merge ancestors, plus the factual record of how it was got.

    Read-only by construction: `entries` is a mapping proxy over a private dict copied at
    assembly time, so neither a write through the accessor nor a later edit of the caller's
    own dict can move an ancestor after it was verified."""

    __slots__ = ("_entries", "source", "label", "audit")

    def __init__(self, *, entries: Mapping[str, BaseEntry], source: str, label: str,
                 audit: Mapping[str, Any]) -> None:
        self._entries = dict(entries)
        self.source = source
        self.label = label
        self.audit = MappingProxyType(dict(audit))

    @property
    def entries(self) -> Mapping[str, BaseEntry]:
        return MappingProxyType(self._entries)

    def covers(self, relpath: str) -> bool:
        """Membership, without handing out a default. The only honest way to ask."""
        return relpath in self._entries

    def base_for(self, relpath: str) -> str:
        """The RAW verified ancestor for `relpath`, or REFUSE.

        Never returns None. A None here is precisely what a caller would paper over with an
        ambient render, and an ambient ancestor beside a recovered one is the split-brain this
        artifact exists to make impossible. If a relpath is not covered, the caller is asking
        for something that was never verified and must stop."""
        try:
            return self._entries[relpath].content
        except KeyError:
            raise VerifiedBaseSetError(
                f"{relpath!r} is not covered by this verified base set (it covers "
                f"{len(self._entries)}: {', '.join(sorted(self._entries))}). Refusing rather "
                "than returning nothing: a caller handed nothing here would render the "
                "ancestor ambiently, which is the inconsistency this artifact removes."
            ) from None

    def entry_for(self, relpath: str) -> BaseEntry:
        """The whole entry, content and the hash it was checked against. Same refusal."""
        if relpath not in self._entries:
            self.base_for(relpath)  # raises, with the one message
        return self._entries[relpath]

    def covered(self) -> Tuple[str, ...]:
        return tuple(sorted(self._entries))


def assemble(*, adjudication: Any, rendered: Mapping[str, str],
             recorded_hashes: Mapping[str, str],
             covered_relpaths: Sequence[str]) -> VerifiedBaseSet:
    """Freeze an accepted adjudication's render into the artifact every consumer reads.

    `adjudication` is a `render_closure_recovery.Adjudication`; only its `accepted` and
    `no_candidates` fields are read, and its closure is never inspected here -- which source
    won is a fact for the record, not an input to anything this module decides.

    `rendered` is the ALREADY-RENDERED raw content, keyed by relpath. `recorded_hashes` are
    the manifest's values AS ALREADY RECORDED. Both are received; neither is derived here.

    Every refusal below is fail-closed and NAMES what is missing, because the alternative --
    a smaller artifact that silently omits an entry -- reads to a consumer as "not covered",
    and the natural response to "not covered" is to render it ambiently."""
    accepted = getattr(adjudication, "accepted", None)
    if accepted is None:
        if getattr(adjudication, "no_candidates", False):
            raise VerifiedBaseSetError(
                "cannot assemble a verified base set: there was nowhere to look for the "
                "historical assets, so no candidate was ever examined. That is a different "
                "fact from having examined candidates and rejected them, and it is reported "
                "separately because the repair is different.")
        raise VerifiedBaseSetError(
            "cannot assemble a verified base set: no accepted candidate. Candidates were "
            "examined and none reproduced every recorded hash, so there is no verified "
            "ancestor to freeze. Nothing may pass by default here.")

    covered = tuple(covered_relpaths)
    if not covered:
        raise VerifiedBaseSetError(
            "cannot assemble a verified base set that covers nothing. An empty artifact is "
            "indistinguishable from one that verified nothing, and every consumer reading it "
            "would find its relpath uncovered -- which is the fail-open direction.")

    missing_content = [r for r in covered if r not in rendered]
    if missing_content:
        raise VerifiedBaseSetError(
            "cannot assemble a verified base set: the render produced no content for "
            f"{', '.join(sorted(missing_content))}. A covered relpath with no content is not "
            "a smaller artifact, it is an unverified ancestor waiting to be rendered "
            "ambiently by whoever asks for it.")

    missing_hashes = [r for r in covered if r not in recorded_hashes]
    if missing_hashes:
        raise VerifiedBaseSetError(
            "cannot assemble a verified base set: no recorded hash for "
            f"{', '.join(sorted(missing_hashes))}. Content with no record was never "
            "adjudicated against anything, and this artifact's whole claim is that every "
            "entry it carries reproduced the record as already written.")

    entries = {
        rel: BaseEntry(relpath=rel, content=rendered[rel],
                       recorded_hash=recorded_hashes[rel])
        for rel in covered
    }

    # THE FACTUAL RECORD. Source, label, what was verified, and the outcome -- and nothing
    # about anybody's decision. A machine may witness what it did; it may never record that a
    # person agreed to it, which is the forged-consent rule applied to this surface.
    audit = {
        "source": accepted.source,
        "label": accepted.label,
        "verified_entry_count": len(entries),
        "recorded_hashes": MappingProxyType(
            {rel: entries[rel].recorded_hash for rel in covered}),
        "outcome": OUTCOME_VERIFIED_RECONSTRUCTION,
    }

    return VerifiedBaseSet(entries=entries, source=accepted.source,
                           label=accepted.label, audit=audit)
