"""The render-asset-closure seam: `asset_closure` on the scaffold render inputs.

WHY THIS SEAM EXISTS
    A version-pinned render was reading MAINTAINED, UNVERSIONED assets resolved from the
    loader module's own location. Editing one of them retroactively falsified every
    already-emitted project's recorded document hashes, and the next upgrade refused --
    correctly, and with no repair named. Repairing that needs the CURRENT-version render
    to read the assets as of the emit while the TARGET render reads today's, and both go
    through one function, so the source has to become a per-call input.

WHAT THESE TESTS PIN
    1. `asset_closure=None` is EXACTLY today's behaviour. Additive means additive, and an
       upgrade path is the last place to discover it was not.
    2. A closure actually BINDS -- the seam is not decorative. This is the positive
       control: without it, `None`-equivalence could be satisfied by a parameter that
       does nothing at all.
    3. A closure naming a path that does not exist REFUSES. Silence must not fall back
       to the ambient asset: falling back would reintroduce exactly the defect the seam
       exists to close, and would do it invisibly.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _wizard_root() -> Path:
    return Path(__file__).resolve().parents[2]


class AssetClosureSeam(unittest.TestCase):
    SHAPE = "markdown-CC"
    FDI = {"AUTONOMY_LEVEL": "1", "CORE_PURPOSE": "closure seam fixture"}

    def _derive(self, **extra):
        from bundle_templates import derive_scaffold_render_inputs
        return derive_scaffold_render_inputs(
            system_shape=self.SHAPE,
            foundation_doc_inputs=dict(self.FDI),
            project_name="ClosureFixture",
            target_version="v0.25.0",
            build_repo_root=_wizard_root().parent,
            **extra)

    def test_omitting_the_closure_and_passing_None_are_IDENTICAL(self):
        """Additive means additive: the default must be indistinguishable from absence."""
        self.assertEqual(self._derive(), self._derive(asset_closure=None))

    def test_a_closure_BINDS_and_changes_the_derived_model_values(self):
        """THE POSITIVE CONTROL. Without this, None-equivalence would also be satisfied by
        a parameter that is silently ignored -- which is the zero-caller shape this
        codebase treats as a defect."""
        from bundle_templates import RenderAssetClosure
        ambient = self._derive()
        live = (_wizard_root() / "foundation-bundles" / "v0" / "model-tiers"
                / f"{self.SHAPE}.json")
        payload = json.loads(live.read_text())
        payload["model_tiers"]["high"] = "closure-sentinel-model[1m]"
        with tempfile.TemporaryDirectory() as td:
            alt = Path(td) / "model-tiers"
            alt.mkdir()
            (alt / f"{self.SHAPE}.json").write_text(json.dumps(payload))
            got = self._derive(asset_closure=RenderAssetClosure(model_tiers_dir=alt))
        changed = [k for k in ambient if ambient[k] != got.get(k)]
        self.assertTrue(
            changed,
            "a closure pointing at a DIFFERENT model-tier registry changed nothing; the "
            "parameter does not bind and the seam is decorative")
        self.assertTrue(
            any("closure-sentinel-model" in str(got[k]) for k in changed),
            f"the closure's own value never reached the output; changed keys={changed}")

    def test_a_closure_naming_a_MISSING_path_REFUSES(self):
        """Silence must refuse. A closure that cannot be honoured must NOT quietly fall
        back to the ambient asset -- that would reintroduce the defect invisibly."""
        from bundle_templates import RenderAssetClosure
        from model_tiers import ModelTiersError
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "not-there"
            # The SPECIFIC refusal, not `Exception`. A broad assertRaises passed even with
            # the guard neutered -- which is how the guard was found to be a second copy of
            # the loader's own check and deleted. Naming the type is what makes this test
            # bind to a real refusal instead of to any failure at all.
            with self.assertRaises(ModelTiersError):
                self._derive(asset_closure=RenderAssetClosure(model_tiers_dir=missing))
            # AND the property that actually matters: it REFUSED rather than silently
            # falling back. A fallback would have returned ambient values and passed.

    def test_the_closure_is_a_DECLARED_field_set_not_a_directory_scan(self):
        """A declared set the engine iterates, so a new asset cannot join the closure
        silently -- the shape this codebase prefers over an inferred enumeration."""
        from bundle_templates import RenderAssetClosure
        self.assertTrue(hasattr(RenderAssetClosure, "_fields"),
                        "RenderAssetClosure must be a declared typed record")
        self.assertIn("model_tiers_dir", RenderAssetClosure._fields)


if __name__ == "__main__":
    unittest.main()
