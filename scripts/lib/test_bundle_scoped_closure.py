"""The version-scoped render closure: a bundle carrying its own maintained assets.

WHY THIS RESOLVER EXISTS
    The render read four MAINTAINED, UNVERSIONED assets from a shared tree. Editing one
    retroactively falsified every already-emitted project's recorded document hashes, and
    the next upgrade refused -- correctly, and naming no repair. A version-pinned render
    reading an unversioned input is not reproducible.

    The fix is that a bundle carries its own copies, and the render resolves them from the
    VERSION it is already given. The version is then the only key: every render call site
    already passes it, so there is no separate closure argument for two paths to disagree
    about. A version that carries no copies falls back to the shared tree, which is what
    keeps every already-released bundle renderable -- released bundles are immutable and
    can never gain copies.

WHAT THESE TESTS PIN
    1. ALL-OR-NOTHING. A tree holding three of four resolves to NOTHING, not to a partial
       closure. A closure mixing bundle-scoped and ambient sources describes a state that
       never existed and could reproduce a recorded hash by luck.
    2. THE MAINTAINED SHARED TREE IS REFUSED BY A DECLARED NAME. It sits inside the same
       `foundation-bundles/` directory and holds all four assets, so a resolver keyed on
       "does this directory have the files" would happily treat it as a version. That is
       identity inferred from incidental structure -- the defect class this codebase has
       shipped most often -- so the refusal is a positive declaration and is tested.
    3. THE FALLBACK IS SILENT ONLY WHERE IT IS CORRECT: absent copies mean "resolve the way
       this build always has", which is what an already-released bundle needs.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The four assets a bundle must carry for its render to be self-contained, as
# (attribute on the closure, path segments under the bundle dir). Spelled here
# independently of the implementation ON PURPOSE: a test that imports the production
# tuple asserts only that the code equals itself.
EXPECTED = {
    "model_tiers_dir": ("model-tiers",),
    "corpus_pack_path": ("corpus", "inherited-corpus-v1.json"),
    "corpus_contract_path": ("contracts", "inherited-corpus-contract-v1.json"),
    "hash_baseline_contract_path":
        ("contracts", "foundation-manifest-hash-baseline-v1.json"),
}


class BundleScopedClosureResolution(unittest.TestCase):
    VERSION = "v9.9.9"

    def _tree(self, root: Path, version: str, omit=()):
        """Build a bundle dir carrying the four assets, minus any in `omit`."""
        bundle = root / "foundation-bundles" / version
        for field, parts in EXPECTED.items():
            if field in omit:
                continue
            target = bundle.joinpath(*parts)
            if field == "model_tiers_dir":
                target.mkdir(parents=True, exist_ok=True)
                (target / "markdown-CC.json").write_text(json.dumps({"model_tiers": {}}))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps({"fixture": field}))
        return bundle

    def test_all_four_present_resolves_every_declared_field_inside_the_bundle(self):
        """POSITIVE CONTROL for every negative below: the fixture can produce a closure."""
        from bundle_templates import resolve_bundle_scoped_closure
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = self._tree(root, self.VERSION)
            closure = resolve_bundle_scoped_closure(self.VERSION, root)
            self.assertIsNotNone(
                closure, "all four assets present and the resolver still declined")
            for field, parts in EXPECTED.items():
                got = getattr(closure, field)
                self.assertEqual(
                    Path(got), bundle.joinpath(*parts),
                    f"{field} did not resolve inside the bundle's own tree")

    def test_a_partial_tree_resolves_to_nothing_not_to_a_partial_closure(self):
        """ALL-OR-NOTHING, once per field -- four cases, because a resolver could
        special-case any single one of them."""
        from bundle_templates import resolve_bundle_scoped_closure
        for missing in EXPECTED:
            with self.subTest(missing=missing):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    self._tree(root, self.VERSION, omit=(missing,))
                    self.assertIsNone(
                        resolve_bundle_scoped_closure(self.VERSION, root),
                        f"a tree missing {missing} produced a closure; a closure mixing "
                        "bundle-scoped and ambient sources is a state that never existed")

    def test_a_version_with_no_directory_at_all_resolves_to_nothing(self):
        from bundle_templates import resolve_bundle_scoped_closure
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "foundation-bundles").mkdir(parents=True)
            self.assertIsNone(resolve_bundle_scoped_closure("v0.1.0", root))

    def test_a_path_of_the_WRONG_KIND_resolves_to_nothing(self):
        """Presence is not enough. A file where the loader needs a directory (or the
        reverse) is not a weaker candidate -- it is unreadable, and without this the
        failure surfaces as the loader blowing up rather than the resolver declining."""
        from bundle_templates import resolve_bundle_scoped_closure
        cases = {"model_tiers_dir": "file-where-a-dir-belongs",
                 "corpus_pack_path": "dir-where-a-file-belongs"}
        for field, why in cases.items():
            with self.subTest(field=field, why=why):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    self._tree(root, self.VERSION, omit=(field,))
                    wrong = (root / "foundation-bundles" / self.VERSION).joinpath(
                        *EXPECTED[field])
                    wrong.parent.mkdir(parents=True, exist_ok=True)
                    if field == "model_tiers_dir":
                        wrong.write_text("not a directory")     # file, dir wanted
                    else:
                        wrong.mkdir()                            # dir, file wanted
                    self.assertTrue(wrong.exists(),
                                    "control: the wrong-kind path must EXIST, or this "
                                    "test only re-tests absence")
                    self.assertIsNone(
                        resolve_bundle_scoped_closure(self.VERSION, root),
                        f"{field}: a path of the wrong kind produced a closure")

    def test_no_build_root_resolves_to_nothing_rather_than_raising(self):
        """`build_repo_root` is OPTIONAL on the emit entrypoint, and was not load-bearing
        before this resolver existed -- the loaders resolved from their own `__file__`.
        With no root there is no bundle tree to scope to, so the only correct answer is
        ambient. Raising here would turn an optional parameter into a required one and
        break every caller that legitimately omits it."""
        from bundle_templates import resolve_bundle_scoped_closure
        self.assertIsNone(resolve_bundle_scoped_closure(self.VERSION, None))

    def test_the_maintained_shared_tree_is_refused_by_a_declared_name(self):
        """The shared tree holds all four assets and lives in `foundation-bundles/`, so a
        resolver that only asks "are the files there" resolves it as if it were a released
        bundle. It is not one: it is the mutable fallback these copies exist to escape."""
        from bundle_templates import (resolve_bundle_scoped_closure,
                                     MAINTAINED_ASSET_TREE)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, MAINTAINED_ASSET_TREE)
            self.assertIsNone(
                resolve_bundle_scoped_closure(MAINTAINED_ASSET_TREE, root),
                f"{MAINTAINED_ASSET_TREE!r} resolved as a versioned bundle; the shared "
                "maintained tree must be refused by name, not by luck")

    def test_the_exclusion_is_specific_and_does_not_refuse_real_versions(self):
        """The complement of the test above: the refusal must not be so broad that it
        declines a version whose name merely starts with the excluded one."""
        from bundle_templates import (resolve_bundle_scoped_closure,
                                      MAINTAINED_ASSET_TREE)
        lookalike = MAINTAINED_ASSET_TREE + ".26.0"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, lookalike)
            self.assertIsNotNone(
                resolve_bundle_scoped_closure(lookalike, root),
                f"{lookalike!r} was refused; the exclusion is matching a PREFIX rather "
                "than the declared tree name")


class TheDuplicateDeclarationIsPINNEDAgainstTheRecoveryModule(unittest.TestCase):
    """The recovery module DERIVES these four relpaths from each loader's own ambient
    resolver -- the better source, since nothing is re-spelled there. The render path
    cannot import it: it derives its root from a module's `__file__` and RAISES when the
    ambient path is not under it, so a layout it does not recognise would brick every
    render, and swallowing that error would drop silently back to the shared tree, which
    reads as success while withholding the payload.

    So a second expression exists, deliberately, and this is the pin that keeps it honest.
    A DERIVED source and a DECLARED one drifting apart is how the bundle-scoped path would
    come to point at nothing -- and the resolver's answer for "nothing there" is the same
    silent ambient fallback. Divergence must be a red test, not a quiet regression."""

    def test_the_declared_segments_and_kinds_agree_with_the_derived_ones(self):
        from bundle_templates import (_BUNDLE_SCOPED_ASSETS, MAINTAINED_ASSET_TREE,
                                      _KIND_DIR, _KIND_FILE)
        try:
            from render_closure_recovery import asset_relpaths, ASSET_KINDS
        except Exception as exc:                     # pragma: no cover
            self.skipTest(f"recovery module unavailable: {exc!r}")
        derived = asset_relpaths()
        declared = {f: (parts, kind) for f, parts, kind in _BUNDLE_SCOPED_ASSETS}
        self.assertEqual(set(declared), set(derived),
                         "the two declarations cover different FIELD SETS")
        for field, (parts, kind) in sorted(declared.items()):
            got = Path(derived[field]).parts
            # derived is `foundation-bundles/<maintained tree>/<tail...>`; the
            # bundle-scoped form is that tail hung off the version's own dir.
            self.assertEqual(got[:2], ("foundation-bundles", MAINTAINED_ASSET_TREE),
                             f"{field}: the derived relpath no longer starts at the "
                             "maintained tree, so the segment swap is wrong")
            self.assertEqual(
                got[2:], parts,
                f"{field}: DECLARED segments {parts} disagree with the DERIVED tail "
                f"{got[2:]}. The bundle-scoped path would point at nothing, and the "
                "resolver's answer for that is a SILENT fallback to the shared tree.")
            self.assertEqual(
                {_KIND_DIR: "dir", _KIND_FILE: "file"}[kind], ASSET_KINDS[field],
                f"{field}: declared kind disagrees with the recovery module's")

    def test_the_pin_covers_every_field_the_closure_declares(self):
        """A field added to the closure without a segment entry would be invisible to the
        test above, because that test iterates the entry list rather than the closure."""
        from bundle_templates import RenderAssetClosure, _BUNDLE_SCOPED_ASSETS
        self.assertEqual(
            set(RenderAssetClosure._fields),
            {f for f, _p, _k in _BUNDLE_SCOPED_ASSETS},
            "a closure field has no bundle-scoped segment declaration, so it would "
            "resolve ambient forever while the other three came from the bundle -- the "
            "mixed-source state the all-or-nothing rule exists to prevent")


class TheRealTreeAnswersTheSameWay(unittest.TestCase):
    """Run against the shipped tree, not only a fixture -- a fixture the author wrote
    cannot falsify an assumption the author holds."""

    def _root(self) -> Path:
        return Path(__file__).resolve().parents[2]

    def test_the_shipped_maintained_tree_is_refused(self):
        from bundle_templates import (resolve_bundle_scoped_closure,
                                      MAINTAINED_ASSET_TREE)
        root = self._root()
        self.assertTrue(
            (root / "foundation-bundles" / MAINTAINED_ASSET_TREE).is_dir(),
            "fixture premise gone: the maintained tree is not where this test looks")
        self.assertIsNone(resolve_bundle_scoped_closure(MAINTAINED_ASSET_TREE, root))

    def test_a_released_bundle_carrying_no_copies_falls_back(self):
        """Released bundles are immutable and carry no copies, so they MUST resolve to
        None -- that fallback is what keeps every already-emitted project renderable."""
        from bundle_templates import resolve_bundle_scoped_closure
        root = self._root()
        released = root / "foundation-bundles" / "v0.25.0"
        self.assertTrue(released.is_dir(), "fixture premise gone: v0.25.0 is absent")
        self.assertFalse((released / "model-tiers").exists(),
                         "premise gone: v0.25.0 has gained a model-tiers copy")
        self.assertIsNone(resolve_bundle_scoped_closure("v0.25.0", root))


if __name__ == "__main__":
    unittest.main()
