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

    def test_a_closure_naming_an_alt_CORPUS_PACK_binds(self):
        """The corpus pack reaches TWELVE operator relpaths against the registry's three,
        so it is the larger version of the same hazard. Positive control that the field is
        not decorative."""
        from bundle_templates import RenderAssetClosure
        from corpus_loader import default_corpus_pack_path
        ambient = self._derive()
        payload = json.loads(Path(default_corpus_pack_path()).read_text())
        # A SEMANTICALLY VALID edit: the reachable hazard is a legitimate content change,
        # not arbitrary mutation -- these assets are fail-closed against the latter and
        # RAISE rather than producing a different render.
        for cell in payload.get("cells", []):
            if cell.get("canonical", {}).get("body"):
                cell["canonical"]["body"] += "\n\nCLOSURE-SENTINEL-CORPUS."
                break
        with tempfile.TemporaryDirectory() as td:
            alt = Path(td) / "inherited-corpus-v1.json"
            alt.write_text(json.dumps(payload))
            got = self._derive(asset_closure=RenderAssetClosure(corpus_pack_path=alt))
        changed = [k for k in ambient if ambient[k] != got.get(k)]
        self.assertTrue(changed, "an alternate corpus pack changed nothing; the field does "
                                "not bind and the seam is decorative")
        self.assertTrue(any("CLOSURE-SENTINEL-CORPUS" in str(got[k]) for k in changed),
                        f"the closure's own content never reached the output; changed={changed}")

    def test_a_closure_naming_a_MISSING_corpus_pack_REFUSES(self):
        from bundle_templates import RenderAssetClosure
        from corpus_loader import CorpusError
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "not-there.json"
            with self.assertRaises(CorpusError):
                self._derive(asset_closure=RenderAssetClosure(corpus_pack_path=missing))

    def test_a_closure_naming_a_MISSING_corpus_contract_REFUSES(self):
        """The contract is a SECOND field, independently honoured. A closure may name one
        and not the other, so each has to reach its own loader argument."""
        from bundle_templates import RenderAssetClosure
        from corpus_loader import CorpusError
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "no-contract.json"
            with self.assertRaises(CorpusError):
                self._derive(asset_closure=RenderAssetClosure(corpus_contract_path=missing))

    def test_a_closure_naming_a_MISSING_hash_baseline_contract_REFUSES(self):
        """The FOUNDATION leg's asset. It reaches the conformance render through
        `_render_version` -> `render_foundation_docs`, which reads the contract BEFORE it
        resolves any placeholder -- so this refusal is the contract's, not a template's,
        and the assertion on the path is what proves that."""
        import sys as _sys
        _sys.path.insert(0, str(_wizard_root() / "scripts" / "lib"))
        from bundle_templates import RenderAssetClosure
        from generator import GeneratorError
        import upgrade_apply as ua
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "no-baseline.json"
            with self.assertRaises(GeneratorError) as cm:
                ua._render_version(
                    "v0.25.0", dict(self.FDI), _wizard_root().parent,
                    asset_closure=RenderAssetClosure(hash_baseline_contract_path=missing))
            self.assertIn(str(missing), str(cm.exception),
                          "the refusal must name the path the closure supplied; a message "
                          "naming something else means a different check fired first and "
                          "this test proves nothing about the threading")

    def test_EVERY_declared_closure_field_IS_HONOURED_somewhere(self):
        """★ A MECHANISM, NOT A LESSON. A field that looks wired and is not is worse than an
        absent one -- for three increments the docstring carried a prose disclaimer about
        which fields were live, and prose is what goes stale.

        For EVERY declared field, a closure naming a path that does not exist must make the
        render REFUSE, and the refusal must NAME that path. An unwired field silently
        ignores the path and produces no refusal, which fails here.

        The per-field entry-point map is deliberately asserted against `_fields`, so ADDING
        a field forces someone to say where it is honoured rather than leaving it declared
        and inert."""
        import sys as _sys
        _sys.path.insert(0, str(_wizard_root() / "scripts" / "lib"))
        from bundle_templates import RenderAssetClosure
        import upgrade_apply as ua

        def _via_derive(closure):
            return self._derive(asset_closure=closure)

        def _via_render_version(closure):
            return ua._render_version("v0.25.0", dict(self.FDI), _wizard_root().parent,
                                      asset_closure=closure)

        honoured_at = {
            "model_tiers_dir": _via_derive,
            "corpus_pack_path": _via_derive,
            "corpus_contract_path": _via_derive,
            "hash_baseline_contract_path": _via_render_version,
        }
        self.assertEqual(set(honoured_at), set(RenderAssetClosure._fields),
                         "a declared closure field has no entry point named here: either "
                         "wire it and add it to this map, or remove it from the record. A "
                         "declared-and-inert field is the shape this pin exists to forbid")

        with tempfile.TemporaryDirectory() as td:
            for field, run in honoured_at.items():
                missing = Path(td) / f"absent-{field}"
                with self.subTest(field=field):
                    try:
                        run(RenderAssetClosure(**{field: missing}))
                    except Exception as exc:
                        self.assertIn(
                            str(missing), str(exc),
                            f"{field}: the render refused, but the message does not name "
                            f"the supplied path, so a DIFFERENT check fired and this "
                            f"field's threading is unproven. got: {type(exc).__name__}: {exc}")
                    else:
                        self.fail(f"{field}: a closure naming a NON-EXISTENT path did not "
                                  "refuse. The field is declared and inert, or it silently "
                                  "fell back to the ambient asset.")

    def test_a_closure_carrying_STRINGS_works_the_same_as_one_carrying_Paths(self):
        """The loaders are NOT uniform: three coerce internally and one calls `.open()` on
        the value directly, so a bare string would work at three call sites and fail at the
        fourth. Normalising in one place is what makes the closure able to carry either --
        and without this test that normalisation is untested guard code."""
        from bundle_templates import RenderAssetClosure
        from corpus_loader import default_corpus_pack_path, default_corpus_contract_path
        as_paths = RenderAssetClosure(
            corpus_pack_path=Path(default_corpus_pack_path()),
            corpus_contract_path=Path(default_corpus_contract_path()))
        as_strings = RenderAssetClosure(
            corpus_pack_path=str(default_corpus_pack_path()),
            corpus_contract_path=str(default_corpus_contract_path()))
        # POSITIVE CONTROL: the Path form is the ambient result, so any difference below is
        # the string form failing rather than both being broken in the same way.
        self.assertEqual(self._derive(asset_closure=as_paths), self._derive())
        self.assertEqual(self._derive(asset_closure=as_strings), self._derive())

    def test_the_CONFORMANCE_GATE_passes_its_closure_to_the_BASE_render(self):
        """★ THE CALL SITE, NOT ONLY THE CALLEE. `_render_version` accepting a closure
        proves nothing about whether the gate HANDS it one. If the gate threads the closure
        into the operating leg and not the foundation leg, it reproduces a base that mixed
        historical and ambient assets -- a state that never existed -- and every unit test
        of the callee still passes.

        Asserted by intercepting the render rather than by running one, so this binds to the
        ARGUMENT rather than to any particular project's bytes."""
        import sys as _sys
        _sys.path.insert(0, str(_wizard_root() / "scripts" / "lib"))
        from bundle_templates import RenderAssetClosure
        import upgrade_apply as ua

        sentinel = RenderAssetClosure(model_tiers_dir=Path("/sentinel-closure"))
        seen = {}
        original = ua._render_version
        try:
            def spy(version, inputs, repo, *, asset_closure=None):
                seen["closure"] = asset_closure
                return {}
            ua._render_version = spy
            ua._replay_conformance_check(
                "v0.25.0", {}, _wizard_root().parent, {}, asset_closure=sentinel)
        finally:
            ua._render_version = original
        self.assertIs(
            seen.get("closure"), sentinel,
            "the conformance gate rendered its BASE without the closure it was given. The "
            "foundation leg would use ambient assets while the operating leg used "
            "historical ones, and the base would be a state that never existed.")

    def test_the_closure_is_a_DECLARED_field_set_not_a_directory_scan(self):
        """A declared set the engine iterates, so a new asset cannot join the closure
        silently -- the shape this codebase prefers over an inferred enumeration."""
        from bundle_templates import RenderAssetClosure
        self.assertTrue(hasattr(RenderAssetClosure, "_fields"),
                        "RenderAssetClosure must be a declared typed record")
        self.assertIn("model_tiers_dir", RenderAssetClosure._fields)


if __name__ == "__main__":
    unittest.main()
