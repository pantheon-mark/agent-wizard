"""The verified base set: ONE adjudication, ONE artifact, every merge-base consumer reading it.

WHY THIS EXISTS
    A three-way merge needs the ORIGINALLY GENERATED document as its ancestor. That document
    is not stored; it is re-rendered on demand, and the render reads maintained, unversioned
    assets. Edit one and every project emitted beforehand stops reproducing its own recorded
    hashes, so the upgrade refuses.

    Recovery can render the ancestor from assets preserved on the operator's own disk. The
    first design for delivering it passed the recovered ASSET PATHS into the apply, so each
    merge-base consumer would render for itself. That was refused cross-vendor for a reason
    this codebase already knows by heart: there are SEVERAL current-version renders, and one
    of them is a second merge base whose own comment justifies itself by citing the
    conformance gate -- an inference a recovered closure silently falsifies. A design where
    consumers must all remember to pass the same closure is a design with a failure mode.

    So the artifact is CONTENT, not a path. Adjudicate once, render once, freeze the bytes,
    and hand every consumer the same object. There is no second render to keep in sync.

WHAT THESE TESTS PIN
    1. Nothing may pass by default. No accepted candidate means no artifact -- never an
       empty one, because an empty artifact is indistinguishable from one that verified
       nothing and every consumer reading it would fall through.
    2. The content is RAW, and stays raw. The recorded hash is taken over CANONICALIZED
       bytes while the merge consumes the raw string, so an artifact that canonicalized on
       the way in would hand consumers bytes that were never the ones verified.
    3. A missing relpath REFUSES and NAMES itself, on both legs. Silence is the fail-open
       direction: a consumer told "no entry" is a consumer that re-renders.
    4. `base_for` on an unknown relpath RAISES. It must never return None -- a None is
       exactly what a caller would paper over with an ambient render, which is the
       split-brain this artifact exists to remove.
    5. The artifact is not mutable through its own accessors.
    6. The audit record is FACTUAL -- source, label, covered entries, recorded hashes,
       outcome -- and carries NO consent-shaped field. A machine may witness; it may not
       consent on someone's behalf.
    7. This module hashes NOTHING and re-derives no recorded hash. The conformance gate is
       the one whole-set comparison in this codebase; a second copy here is the defect shape
       this whole design exists to avoid.
"""
import ast
import sys
from collections.abc import Mapping
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verified_base_set as vbs  # noqa: E402
from render_closure_recovery import Adjudication, ClosureCandidate  # noqa: E402

RELS = ("project_instructions.md", "session_bootstrap.md", "start-session.sh")


def _accepted(label="agent-wizard.bak-20260817-120000"):
    """An adjudication that ACCEPTED a candidate. The closure is opaque here on purpose:
    this module never reads it, it only records which source won."""
    cand = ClosureCandidate(source="preserved-toolkit-copy", label=label,
                            closure=object())
    return Adjudication(accepted=cand, verdicts=[(label, "conforms")],
                        undetermined=[], no_candidates=False)


def _refused():
    return Adjudication(accepted=None, verdicts=[("x", "differs")],
                        undetermined=[], no_candidates=False)


def _rendered(rels=RELS):
    return {r: f"# {r}\ncontent for {r}\n" for r in rels}


def _hashes(rels=RELS):
    return {r: f"sha256:recorded-{r}" for r in rels}


class NothingPassesByDefault(unittest.TestCase):
    """The artifact cannot come into existence without an accepted candidate."""

    def test_a_refused_adjudication_yields_no_artifact(self):
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            vbs.assemble(adjudication=_refused(), rendered=_rendered(),
                         recorded_hashes=_hashes(), covered_relpaths=RELS)
        self.assertIn("no accepted", str(ctx.exception).lower())

    def test_no_candidates_is_reported_distinctly_from_refused(self):
        """"Nowhere to look" and "looked and none worked" are different facts, and the
        recovery module already keeps them apart. Collapsing them here would throw that
        distinction away at the last step."""
        nowhere = Adjudication(accepted=None, verdicts=[], undetermined=[],
                               no_candidates=True)
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            vbs.assemble(adjudication=nowhere, rendered=_rendered(),
                         recorded_hashes=_hashes(), covered_relpaths=RELS)
        self.assertIn("nowhere to look", str(ctx.exception).lower())

    def test_an_empty_covered_set_refuses_rather_than_producing_an_empty_artifact(self):
        """An empty artifact is the fail-open shape: every consumer would find its relpath
        unknown and the natural repair is to render ambiently, which is the split-brain."""
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            vbs.assemble(adjudication=_accepted(), rendered={}, recorded_hashes={},
                         covered_relpaths=())
        self.assertIn("covers nothing", str(ctx.exception).lower())


class ContentIsRaw(unittest.TestCase):
    """The recorded hash is over canonicalized bytes; the merge consumes the raw string."""

    def test_crlf_bom_and_whitespace_only_lines_survive_byte_for_byte(self):
        """★ THE LOAD-BEARING CORRECTNESS PROPERTY OF THIS MODULE.

        `sha256_bytes` hashes `canonicalize_bytes`, which strips a BOM, converts CRLF to LF
        and blanks whitespace-only lines. So acceptance proves CANONICAL EQUIVALENCE, not
        byte identity. If this artifact canonicalized on the way in, it would hand the merge
        bytes that were never the bytes verified -- and the difference would be invisible
        because the hashes would still agree."""
        raw = "﻿# title\r\n   \r\nbody\r\n"
        art = vbs.assemble(adjudication=_accepted(),
                           rendered={"a.md": raw},
                           recorded_hashes={"a.md": "sha256:recorded-a"},
                           covered_relpaths=("a.md",))
        got = art.base_for("a.md")
        self.assertEqual(got, raw)
        self.assertTrue(got.startswith("﻿"), "the BOM was stripped")
        self.assertIn("\r\n", got, "CRLF was normalized to LF")
        self.assertIn("   \r\n", got, "a whitespace-only line was blanked")


class MissingEntriesRefuseAndName(unittest.TestCase):
    """Silence is the fail-open direction, so absence is named rather than skipped."""

    def test_a_covered_relpath_absent_from_the_render_refuses_and_names_it(self):
        rendered = _rendered()
        del rendered["session_bootstrap.md"]
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            vbs.assemble(adjudication=_accepted(), rendered=rendered,
                         recorded_hashes=_hashes(), covered_relpaths=RELS)
        self.assertIn("session_bootstrap.md", str(ctx.exception))

    def test_a_covered_relpath_with_no_recorded_hash_refuses_and_names_it(self):
        """A rendered entry with no recorded hash was never adjudicated against anything.
        Carrying it would put an unverified ancestor in an artifact whose whole claim is
        that every entry reproduced its record."""
        hashes = _hashes()
        del hashes["start-session.sh"]
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                         recorded_hashes=hashes, covered_relpaths=RELS)
        self.assertIn("start-session.sh", str(ctx.exception))


class UnknownRelpathRaises(unittest.TestCase):
    """The accessor must not offer a None a caller could paper over."""

    def test_base_for_an_uncovered_relpath_raises_rather_than_returning_none(self):
        art = vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        with self.assertRaises(vbs.VerifiedBaseSetError) as ctx:
            art.base_for("manual.md")
        msg = str(ctx.exception)
        self.assertIn("manual.md", msg)
        self.assertIn("not covered", msg.lower())

    def test_covers_answers_membership_without_handing_out_a_default(self):
        art = vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        self.assertTrue(art.covers("project_instructions.md"))
        self.assertFalse(art.covers("manual.md"))


class Immutable(unittest.TestCase):
    """A frozen artifact that can be edited through its own accessor is not frozen."""

    def test_the_entry_mapping_cannot_be_written_through(self):
        art = vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        with self.assertRaises(TypeError):
            art.entries["project_instructions.md"] = "tampered"

    def test_direct_construction_copies_the_mapping_it_is_handed(self):
        """★ THIS TEST EXISTS BECAUSE A MUTATION SURVIVED, and the survival was the most
        useful result of the battery.

        Replacing `self._entries = dict(entries)` with `self._entries = entries` changed the
        bytes and the whole suite stayed green. Cause (b) -- the mutation never landed -- was
        disproved by hashing both versions. Cause (c) was the real one: `assemble` builds its
        entry map as a FRESH comprehension and hands that in, so nothing outside holds a
        reference and the copy is redundant *against the threat the sibling test poses*.

        Two guards, mutually redundant against one threat, so NEITHER was independently
        pinned. The copy is not theater -- `VerifiedBaseSet` is public and can be constructed
        directly with a dict the caller keeps, which is this test's threat and which the
        comprehension does nothing about. So: two distinguishing cases rather than deleting a
        control."""
        mine = {"a.md": vbs.BaseEntry(relpath="a.md", content="original",
                                      recorded_hash="sha256:recorded-a")}
        art = vbs.VerifiedBaseSet(entries=mine, source="s", label="l",
                                  audit={"source": "s"})
        before = art.base_for("a.md")
        mine["a.md"] = vbs.BaseEntry(relpath="a.md", content="TAMPERED",
                                     recorded_hash="sha256:recorded-a")
        self.assertEqual(art.base_for("a.md"), before)
        self.assertEqual(art.base_for("a.md"), "original")

    def test_assemble_snapshots_content_rather_than_reading_it_later(self):
        """A BY-CONSTRUCTION case, labelled as one rather than dressed up as a pin.

        `assemble`'s comprehension reads `rendered[rel]` eagerly and `BaseEntry` is a
        NamedTuple, so a later edit to the caller's dict cannot reach the artifact. No
        mutation in this module's battery kills this test, and that is recorded rather than
        hidden: its independent pin is the test above. It is kept because it is cheap and it
        WOULD catch a future refactor that made content lazy -- which is the one edit that
        could reintroduce the hazard."""
        rendered = _rendered()
        art = vbs.assemble(adjudication=_accepted(), rendered=rendered,
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        before = art.base_for("project_instructions.md")
        rendered["project_instructions.md"] = "TAMPERED"
        self.assertEqual(art.base_for("project_instructions.md"), before)


class AuditRecordIsFactual(unittest.TestCase):
    """The machine writes what it observed. It never writes that anyone agreed to it."""

    def test_the_record_names_source_label_count_and_the_recorded_hashes(self):
        art = vbs.assemble(adjudication=_accepted(label="agent-wizard.bak-20260817-120000"),
                           rendered=_rendered(), recorded_hashes=_hashes(),
                           covered_relpaths=RELS)
        rec = art.audit
        self.assertEqual(rec["source"], "preserved-toolkit-copy")
        self.assertEqual(rec["label"], "agent-wizard.bak-20260817-120000")
        self.assertEqual(rec["verified_entry_count"], len(RELS))
        self.assertEqual(sorted(rec["recorded_hashes"]), sorted(RELS))
        self.assertEqual(rec["outcome"], "verified_reconstruction_over_covered_surface")

    def test_the_outcome_word_does_not_overclaim(self):
        """An earlier draft of this design called acceptance "self-certifying". It is not:
        it proves canonical equivalence over the covered surface and establishes no
        provenance at all. The word lives in the artifact that acts on it."""
        art = vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        blob = repr(art.audit).lower()
        for overclaim in ("self_certifying", "self-certifying", "byte_identical",
                          "byte-identical", "proven_historical", "authentic"):
            self.assertNotIn(overclaim, blob)

    def test_no_consent_shaped_field_appears_anywhere_in_the_record(self):
        """★ Mark's ruling, applied to the surface that would violate it: the machine may
        write a FACTUAL audit record and NEVER a consent record. This is asked of the whole
        serialized record rather than a field list, so a nested one cannot slip past."""
        art = vbs.assemble(adjudication=_accepted(), rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)
        blob = repr(art.audit).lower()
        # POSITIVE CONTROL: the record must be non-empty and readable, or every absence
        # below is the probe failing rather than the property holding.
        self.assertIn("preserved-toolkit-copy", blob)
        for forbidden in ("consent", "approved", "authorized", "operator_agreed",
                          "disclosed", "acknowledged", "permitted"):
            self.assertNotIn(
                forbidden, blob,
                f"{forbidden!r} appears in the audit record: this record witnesses what "
                "the machine did, and must not assert anything about a person's decision")


class NoSecondComparison(unittest.TestCase):
    """Structural. The conformance gate owns the one whole-set comparison."""

    def test_this_module_hashes_nothing_and_re_derives_no_recorded_hash(self):
        """★ ASKED OF THE AST, NOT THE TEXT -- the sibling module's own test records why a
        text search was wrong here: it cannot tell prose from behaviour, and it went red
        when a docstring was corrected to EXPLAIN the hashing it does not do.

        Definitions count, because a hand-rolled `def sha256_of(...)` must fail this too."""
        tree = ast.parse(Path(vbs.__file__).read_text())
        identifiers = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                identifiers.add(node.id)
            elif isinstance(node, ast.Attribute):
                identifiers.add(node.attr)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                identifiers.add(node.name)
            elif isinstance(node, ast.arg):
                identifiers.add(node.arg)
            elif isinstance(node, ast.Import):
                identifiers.update(a.asname or a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                identifiers.add(node.module or "")
                identifiers.update(a.asname or a.name for a in node.names)

        # POSITIVE CONTROL: the query must see this module's own names.
        self.assertIn("assemble", identifiers,
                      "the AST query found none of this module's own names; every zero "
                      "below would be meaningless")

        for forbidden in ("sha256", "sha256_bytes", "hashlib", "canonicalize_bytes",
                          "md5", "blake2b"):
            self.assertNotIn(
                forbidden, identifiers,
                f"{forbidden!r} is EXECUTED in this module: the whole-set comparison "
                "belongs to the conformance gate, and a second copy of it here is the "
                "defect shape this design exists to avoid")

    def test_this_module_performs_no_render_of_its_own(self):
        """The content is HANDED to this module already rendered. If it could render, it
        would be a second place the ancestor is produced -- which is the entire failure
        mode the content-not-a-path design removes."""
        tree = ast.parse(Path(vbs.__file__).read_text())
        called = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name):
                    called.add(fn.id)
                elif isinstance(fn, ast.Attribute):
                    called.add(fn.attr)
        for forbidden in ("_render_version", "_render_operating_layer",
                          "render_foundation_docs", "derive_scaffold_render_inputs"):
            self.assertNotIn(forbidden, called,
                             f"{forbidden!r} is CALLED here: this module must not be a "
                             "second producer of the merge ancestor")


class NoPathSurvivesIntoTheArtifact(unittest.TestCase):
    """★ THIS IS WHAT DISSOLVES THE TOCTOU, and it is a property rather than a guard."""

    def test_no_filesystem_path_is_reachable_from_the_artifact(self):
        """The carried hazard was a TIME-OF-CHECK / TIME-OF-USE gap: adjudicate a candidate
        closure at T1, then render from that closure at T2, with the assets free to change in
        between -- so what got used was never what got verified.

        The content-not-a-path design closes it BY CONSTRUCTION rather than by locking or
        re-checking: the bytes are captured at verification time and frozen, and there is no
        path left to re-read. This test is what keeps that true. A future change that stashed
        the accepted closure "for reference" would reintroduce the gap silently, because
        nothing else would fail.

        Asked by walking every object reachable from the artifact, because a Path nested in a
        namedtuple field is still a Path a later caller can open."""
        from bundle_templates import RenderAssetClosure  # type: ignore

        closure = RenderAssetClosure(
            model_tiers_dir=Path("/historical/toolkit/registry"),
            corpus_pack_path=Path("/historical/pack.json"))
        cand = ClosureCandidate(source="preserved-toolkit-copy",
                                label="agent-wizard.bak-1", closure=closure)
        adj = Adjudication(accepted=cand, verdicts=[("x", "conforms")],
                           undetermined=[], no_candidates=False)
        art = vbs.assemble(adjudication=adj, rendered=_rendered(),
                           recorded_hashes=_hashes(), covered_relpaths=RELS)

        def walk(obj, seen=None, depth=0):
            if seen is None:
                seen = set()
            if id(obj) in seen or depth > 6:
                return
            seen.add(id(obj))
            if isinstance(obj, Path):
                yield obj
                return
            if isinstance(obj, (str, bytes, int, float, bool, type(None))):
                return
            # ★ Mapping, NOT dict. `MappingProxyType` is NOT a dict subclass, so a
            # `isinstance(obj, dict)` walker silently skips `audit` entirely -- which is the
            # one container this test is about. A mutation stashing the accepted closure
            # there SURVIVED against the dict-only version, and the positive control did not
            # catch it because the control walks a namedtuple: it proved the walker handles
            # TUPLES while the subject needed MAPPINGPROXY. A control over a different
            # container type than the subject is not a control.
            if isinstance(obj, Mapping):
                for k, v in obj.items():
                    yield from walk(k, seen, depth + 1)
                    yield from walk(v, seen, depth + 1)
                return
            if isinstance(obj, (list, tuple, set, frozenset)):
                for v in obj:
                    yield from walk(v, seen, depth + 1)
                return
            for attr in getattr(obj, "__slots__", ()) or ():
                yield from walk(getattr(obj, attr, None), seen, depth + 1)
            if hasattr(obj, "__dict__"):
                for v in vars(obj).values():
                    yield from walk(v, seen, depth + 1)

        # POSITIVE CONTROL FIRST: the walker must FIND the paths that really are there, or
        # the empty result below is the walker failing rather than the property holding.
        self.assertEqual(
            sorted(str(p) for p in walk(cand)),
            ["/historical/pack.json", "/historical/toolkit/registry"],
            "the walker did not find the paths the candidate demonstrably holds; every "
            "absence it reports is meaningless")

        self.assertEqual(
            list(walk(art)), [],
            "a filesystem path is reachable from the verified base set. The artifact must "
            "carry BYTES and nothing re-readable: a path here reopens the time-of-check / "
            "time-of-use gap that returning content instead of a closure exists to close.")


class CallersAreDECLARED(unittest.TestCase):
    """Who may consume this artifact is a DECLARED set, not whatever happens to import it."""

    DECLARED_CALLERS = {"tools/check_replay_conformance_preflight.py"}
    """The production modules permitted to import the artifact, declared here so adding one
    is a deliberate act that shows up in review.

    ★ THIS STARTED LIFE AS "NO PRODUCTION CALLER" and became a declared set the moment the
    first caller was wired -- which is the mechanism working rather than being edited around.
    A prose declaration is an intention until something checks it, and the thing that checks
    it has to keep working after the declaration changes.

    Why the preflight is the RIGHT first caller, and why it is currently the ONLY one: it is
    a DIAGNOSIS, not an apply. It reports whether a release is appliable and changes nothing,
    so it needs no operator approval and is not gated by the disclosure question that governs
    recovery on the apply path. An apply-side caller is a separate, reviewed act."""

    def test_only_declared_callers_import_this_module(self):
        """★ A DECLARATION IN PROSE IS AN INTENTION UNTIL SOMETHING CHECKS IT.

        The module docstring names its caller and says what that caller assembles from. That
        claim is exactly the kind that rots: someone wires a second caller, the paragraph
        stays, and a later reader trusts it.

        So this test fails on ANY undeclared importer -- which is not a prohibition on wiring
        one, it is a requirement to declare it and update the docstring in the same change.
        The population is production `.py` under `wizard/scripts` and `tools`, excluding tests
        and released bundles, asked of the AST rather than of a text search because an import
        is code structure."""
        repo = Path(__file__).resolve().parents[3]
        roots = [repo / "wizard" / "scripts", repo / "tools"]

        # ★ EVERY ROOT MUST EXIST, ASSERTED BEFORE THE SWEEP RUNS.
        # The first version of this test used `parents[4] / "tools"`, which resolves OUTSIDE
        # the repository entirely -- so `tools/` was never read and the sweep returned a
        # FALSE ABSENCE. The `scanned > 50` control did not catch it, because wizard/scripts
        # alone clears 50: a control that asks "did the sweep read ANYTHING" cannot see a
        # sweep that read only half its population. Per-root existence is the control that
        # can.
        for root in roots:
            self.assertTrue(root.is_dir(),
                            f"sweep root {root} does not exist; this sweep would report a "
                            "false absence for everything under it")

        importers = []
        scanned = 0
        per_root = {}
        for root in roots:
            before = scanned
            for path in sorted(root.rglob("*.py")):
                if path.name.startswith("test_") or "foundation-bundles" in str(path):
                    continue
                if path.resolve() == Path(vbs.__file__).resolve():
                    continue
                scanned += 1
                try:
                    tree = ast.parse(path.read_text())
                except (SyntaxError, UnicodeDecodeError):
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        if any(a.name == "verified_base_set" for a in node.names):
                            importers.append(str(path))
                    elif isinstance(node, ast.ImportFrom):
                        if node.module == "verified_base_set":
                            importers.append(str(path))
            per_root[root.name] = scanned - before

        # POSITIVE CONTROL, PER ROOT -- not "did the sweep read anything", which is exactly
        # the control that already failed to catch a half-blind sweep, but "did EACH declared
        # root contribute files". `parents[4]` resolved OUTSIDE the repo, so `tools/` was
        # never read and the sweep returned a false absence while this control still passed.
        for name, count in per_root.items():
            self.assertGreater(count, 0,
                               f"the sweep read 0 files under {name!r}; any absence it "
                               "reports for that root is the sweep failing, not a property")
        self.assertGreater(scanned, 50,
                           f"the sweep only read {scanned} files; a set measured over "
                           "an empty population establishes nothing")

        found = {str(Path(x).resolve().relative_to(repo)) for x in importers}

        undeclared = found - self.DECLARED_CALLERS
        self.assertEqual(
            undeclared, set(),
            f"undeclared production importer(s) of this module: {sorted(undeclared)}. "
            "That is allowed -- but it must be DECLARED in DECLARED_CALLERS and the module "
            "docstring updated in the same change, including whether the new caller "
            "assembles from the bytes the gate actually verified or from a second render. "
            "A second render is the defect this artifact exists to remove.")

        missing = self.DECLARED_CALLERS - found
        self.assertEqual(
            missing, set(),
            f"declared caller(s) that do NOT import this module: {sorted(missing)}. A "
            "declaration naming a caller that does not exist is the mirror defect: it reads "
            "as coverage that is not there. Remove it from DECLARED_CALLERS, or wire it.")


if __name__ == "__main__":
    unittest.main()
