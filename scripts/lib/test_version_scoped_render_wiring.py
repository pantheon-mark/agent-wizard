"""The render legs resolve their maintained assets FROM THE VERSION they are rendering.

WHY THIS IS THE WHOLE POINT
    Reproducing an old baseline needs the assets as they were, while the target render
    needs today's. Both legs go through one function, so before this the source had to be
    handed in as a separate argument -- and there are several base-render call sites, which
    makes "two paths that must agree" the failure mode. Keying on the VERSION removes the
    argument: every call site already passes the version, so there is nothing to keep in
    sync.

WHAT THESE TESTS PIN
    1. Each render leg derives the closure from its own `version` and hands it DOWNSTREAM.
       Asserted by capturing what the downstream consumer actually received -- not by
       reading the module's source text, which is a smell, and not through an import,
       which the import cache can answer instead of the behaviour.
    2. AN EXPLICIT `asset_closure=` STILL WINS. Historical recovery passes one deliberately
       and must not be silently overridden by the version's own copies.
    3. A version carrying NO copies still passes `None`, which is the ambient behaviour
       every already-released bundle depends on.
    4. The FOUNDATION leg's asset is covered too. It renders through a different function
       and hardcoded the shared tree's name, so it is the one that would be silently left
       behind.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

CARRIES_COPIES = "v9.9.9"
NO_COPIES = "v9.9.8"


def _build_root(td: Path) -> Path:
    """A build root whose CARRIES_COPIES bundle holds all four assets and whose
    NO_COPIES bundle holds none -- the two states a real tree contains at once."""
    import json
    root = td / "root"
    for version, populate in ((CARRIES_COPIES, True), (NO_COPIES, False)):
        bundle = root / "foundation-bundles" / version
        bundle.mkdir(parents=True)
        if not populate:
            continue
        (bundle / "model-tiers").mkdir()
        (bundle / "model-tiers" / "markdown-CC.json").write_text(
            json.dumps({"model_tiers": {"high": "fixture-model"}}))
        (bundle / "corpus").mkdir()
        (bundle / "corpus" / "inherited-corpus-v1.json").write_text("{}")
        (bundle / "contracts").mkdir()
        (bundle / "contracts" / "inherited-corpus-contract-v1.json").write_text("{}")
        (bundle / "contracts"
         / "foundation-manifest-hash-baseline-v1.json").write_text("{}")
    return root


class TheFoundationLegDerivesItsClosureFromTheVersion(unittest.TestCase):
    """`_render_version` -> `render_foundation_docs`."""

    def _captured(self, version: str, root: Path, **kw):
        import upgrade_apply as ua
        seen = {}

        def fake(source_version, inputs, build_repo_root, *, asset_closure=None):
            seen["version"] = source_version
            seen["closure"] = asset_closure
            return []

        with mock.patch.object(ua, "render_foundation_docs", fake):
            ua._render_version(version, {}, root, **kw)
        self.assertIn("closure", seen, "the downstream renderer was never reached")
        return seen

    def test_a_version_carrying_copies_hands_them_down(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._captured(CARRIES_COPIES, root)
            closure = seen["closure"]
            self.assertIsNotNone(
                closure, "the version carries all four assets and none reached the render")
            bundle = root / "foundation-bundles" / CARRIES_COPIES
            self.assertEqual(Path(closure.model_tiers_dir), bundle / "model-tiers")
            self.assertEqual(
                Path(closure.hash_baseline_contract_path),
                bundle / "contracts" / "foundation-manifest-hash-baseline-v1.json",
                "the FOUNDATION leg's own asset did not come from the bundle -- this is "
                "the field that renders through a different function")

    def test_a_version_carrying_no_copies_hands_down_None(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            self.assertIsNone(self._captured(NO_COPIES, root)["closure"])

    def test_an_explicit_closure_wins_over_the_version_s_own_copies(self):
        """Recovery passes a historical closure deliberately. If the version's own copies
        silently replaced it, recovery would render the WRONG bytes and still report a
        verified reconstruction."""
        from bundle_templates import RenderAssetClosure
        explicit = RenderAssetClosure(model_tiers_dir=Path("/nowhere/historical"))
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._captured(CARRIES_COPIES, root, asset_closure=explicit)
            self.assertIs(seen["closure"], explicit,
                          "an explicitly-passed closure was overridden by the version's "
                          "own copies")


class TheOperatingLegDerivesItsClosureFromTheVersion(unittest.TestCase):
    """`_render_operating_layer` -> `derive_scaffold_render_inputs`."""

    def _captured(self, version: str, root: Path, **kw):
        import upgrade_apply as ua
        seen = {}

        def fake(**kwargs):
            seen["closure"] = kwargs.get("asset_closure")
            seen["target_version"] = kwargs.get("target_version")
            raise _Stop()

        class _Stop(Exception):
            pass

        with mock.patch.object(ua, "derive_scaffold_render_inputs", fake):
            try:
                ua._render_operating_layer(
                    version, ["project_instructions.md"],
                    capsule={"operating": {"resolved_scaffold_inputs": {}}},
                    capsule_inputs={}, project_name="fixture",
                    build_repo_root=root, **kw)
            except _Stop:
                pass
        self.assertIn("closure", seen,
                      "the scaffold derivation was never reached -- the render bailed out "
                      "before the point this test is about")
        return seen

    def test_a_version_carrying_copies_hands_them_down(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._captured(CARRIES_COPIES, root)
            self.assertIsNotNone(seen["closure"])
            self.assertEqual(
                Path(seen["closure"].corpus_pack_path),
                root / "foundation-bundles" / CARRIES_COPIES / "corpus"
                / "inherited-corpus-v1.json")

    def test_a_version_carrying_no_copies_hands_down_None(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            self.assertIsNone(self._captured(NO_COPIES, root)["closure"])

    def test_an_explicit_closure_wins(self):
        from bundle_templates import RenderAssetClosure
        explicit = RenderAssetClosure(corpus_pack_path=Path("/nowhere/historical.json"))
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._captured(CARRIES_COPIES, root, asset_closure=explicit)
            self.assertIs(seen["closure"], explicit)


class TheFoundationAssetIsNoLongerNamedByAHardcodedTree(unittest.TestCase):
    """The fourth asset resolved from `build_repo_root` but hardcoded the shared tree's
    name, so it honoured the root and ignored the version. Pinned through the resolver
    rather than by reading the file, because the claim is about which path is USED."""

    def test_the_hash_baseline_comes_from_the_rendered_version_s_bundle(self):
        from bundle_templates import resolve_bundle_scoped_closure
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            closure = resolve_bundle_scoped_closure(CARRIES_COPIES, root)
            self.assertIsNotNone(closure)
            used = Path(closure.hash_baseline_contract_path)
            self.assertNotIn("/v0/", str(used) + "/",
                             "the hash-baseline contract still resolves under the shared "
                             "maintained tree")
            self.assertIn(CARRIES_COPIES, used.parts)


if __name__ == "__main__":
    unittest.main()
