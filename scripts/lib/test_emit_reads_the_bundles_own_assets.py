"""EMIT resolves its maintained assets from the bundle it is emitting, like the render.

WHY THIS IS THE HALF THAT CANNOT BE SHIPPED SEPARATELY
    A project's recorded document hashes are written by EMIT. The upgrade's conformance
    gate reproduces them with the RENDER. If the two resolve the same maintained asset from
    different places, every newly-emitted project fails conformance at its first upgrade --
    measured, on a real emit, with the only variable being whether the emitted version
    carried its own copies. So the render half and this half are one change.

WHAT THESE TESTS PIN, and how
    Each site is asserted by CAPTURING WHAT THE LOADER RECEIVED -- the effect -- rather
    than by reading module source, which this codebase's own constraints call a smell, and
    rather than through an import, which a warm import cache can answer instead of the
    behaviour.

    The population is the four sites a REAL EMIT was measured to enter, by wrapping the
    loaders and running `cmd_emit_system` end to end. Four further call sites exist and
    were entered by NEITHER that emit NOR a real apply; they are deliberately not wired,
    and that is an absence with a named instrument rather than a silence.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

CARRIES_COPIES = "v9.9.9"
NO_COPIES = "v9.9.8"


def _build_root(td: Path) -> Path:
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
        # Declares the operating-layer template home. WITHOUT it
        # `build_operating_block` returns before it reaches the loader, and the test
        # goes red for that reason instead of for the guard's -- which is how the
        # first version of this fixture produced a red that proved nothing.
        (bundle / "system-artifacts.json").write_text(json.dumps({"artifacts": []}))
    return root


class _Stop(Exception):
    """Halt the flow the moment the loader under test has been reached, so the fixture
    does not have to satisfy everything downstream of it."""


def _capture(module, loader_name, call):
    """Run `call`, recording the kwargs the named loader received. Returns the kwargs."""
    seen = {}

    def fake(*a, **k):
        seen.update(k)
        seen["__reached__"] = True
        raise _Stop()

    with mock.patch.object(module, loader_name, fake):
        try:
            call()
        except _Stop:
            pass
    return seen


class TheModelRegistryIsReadOncePerEmitAndFromTheBundle(unittest.TestCase):
    """`interview_bridge` is the ONLY emit site that reads the model registry -- measured
    at one call per emit -- so it is the whole of the model half."""

    def _run(self, version, root):
        """`load_corpus_pack` is stubbed out here, not captured. It now runs BEFORE
        `load_model_tiers` and would reach the real loader with this fixture's minimal
        corpus files -- so leaving it live makes the test fail inside machinery that is
        not its subject. Stubbing it keeps the red attributable to the registry kwarg."""
        import interview_bridge as ib
        with mock.patch.object(ib, "load_corpus_pack", lambda **k: []):
            return _capture(ib, "load_model_tiers", lambda: ib.
                            build_operator_system_from_transcript(
                                events=[], agent_intents=[],
                                system_shape="markdown-CC",
                                target_dir=root / "out", build_repo_root=root,
                                generator_version_override="0" * 40,
                                project_name="fixture", bundle_version=version))

    def test_a_version_carrying_copies_supplies_the_registry_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._run(CARRIES_COPIES, root)
            self.assertTrue(seen.get("__reached__"), "load_model_tiers was never reached")
            self.assertEqual(
                Path(seen["registry_dir"]),
                root / "foundation-bundles" / CARRIES_COPIES / "model-tiers",
                "emit read the model registry from somewhere other than the bundle it is "
                "emitting -- this is the divergence that fails conformance for every new "
                "project")

    def test_a_version_carrying_no_copies_supplies_None(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = self._run(NO_COPIES, root)
            self.assertTrue(seen.get("__reached__"))
            # `.get()` would be satisfied by the kwarg being ABSENT, which is exactly the
            # unwired state -- so this asserted nothing until it asserted PRESENCE.
            self.assertIn("registry_dir", seen,
                          "the kwarg was not passed at all; this test passes for the "
                          "wrong reason unless presence is asserted")
            self.assertIsNone(seen["registry_dir"],
                              "a version with no copies must resolve ambient")


class TheCorpusPackIsReadFromTheBundleAtEveryMeasuredEmitSite(unittest.TestCase):

    def test_interview_bridge(self):
        import interview_bridge as ib
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = _capture(ib, "load_corpus_pack", lambda: ib.
                            build_operator_system_from_transcript(
                                events=[], agent_intents=[], system_shape="markdown-CC",
                                target_dir=root / "out", build_repo_root=root,
                                generator_version_override="0" * 40,
                                project_name="fixture", bundle_version=CARRIES_COPIES))
            self.assertTrue(seen.get("__reached__"))
            bundle = root / "foundation-bundles" / CARRIES_COPIES
            self.assertEqual(Path(seen["pack_path"]),
                             bundle / "corpus" / "inherited-corpus-v1.json")
            self.assertEqual(
                Path(seen["contract_path"]),
                bundle / "contracts" / "inherited-corpus-contract-v1.json")

    def _plan(self, version):
        """A REAL `EmissionPlan`, not a two-attribute stub.

        The first version of this fixture was a bare class carrying only
        `bundle_version`, and two of its reds were `AttributeError` on a field the
        production code legitimately reads -- red for a reason that has nothing to do
        with the guard under test. A vacuous red is as worthless as a vacuous green and
        far easier to bank, because red is the answer you were hoping for."""
        from emission_plan import EmissionPlan, AuthorityProfile, ControlPlane
        import dataclasses
        def _blank(cls):
            kw = {}
            for f in dataclasses.fields(cls):
                if f.default is not dataclasses.MISSING or \
                   f.default_factory is not dataclasses.MISSING:  # type: ignore
                    continue
                kw[f.name] = {} if "Dict" in str(f.type) else (
                    [] if "List" in str(f.type) else "")
            return cls(**kw)
        return EmissionPlan(
            schema_version="1", system_shape="markdown-CC", foundation_only_mode=False,
            project_name="fixture", bundle_version=version, generator_version="0" * 40,
            authority_profile=_blank(AuthorityProfile), model_tiers={},
            control_plane=_blank(ControlPlane), orchestrator={}, agents=[],
            foundation_doc_inputs={}, corpus_cells=[], emitted_files=[],
            template_variants=[])

    def test_operator_system_emitter(self):
        import operator_system_emitter as ose
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = _capture(ose, "load_corpus_pack",
                            lambda: ose.emit_operator_system(
                                self._plan(CARRIES_COPIES), root / "stage", root))
            self.assertTrue(seen.get("__reached__"),
                            "emit_operator_system never reached load_corpus_pack -- it "
                            "refused earlier, so this test proves nothing as written")
            self.assertEqual(
                Path(seen["pack_path"]),
                root / "foundation-bundles" / CARRIES_COPIES / "corpus"
                / "inherited-corpus-v1.json")

    def test_replay_capsule(self):
        import replay_capsule as rc
        import corpus_loader
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td))
            seen = _capture(corpus_loader, "load_corpus_pack",
                            lambda: rc.build_operating_block(
                                self._plan(CARRIES_COPIES), root))
            self.assertTrue(seen.get("__reached__"),
                            "build_operating_block never reached load_corpus_pack")
            self.assertEqual(
                Path(seen["pack_path"]),
                root / "foundation-bundles" / CARRIES_COPIES / "corpus"
                / "inherited-corpus-v1.json")


if __name__ == "__main__":
    unittest.main()
