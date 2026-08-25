"""THE REGRESSION THAT WOULD HAVE CAUGHT THE INCIDENT. Real emit, real conformance gate.

WHY NO EARLIER TEST COULD CATCH IT
    A release was cut, passed every gate in the chain, and was NOT APPLIABLE to the one
    real operator project: a maintained, unversioned asset had legitimately changed, so the
    upgrade's replay-conformance gate could no longer reproduce the `base_hash`es the
    project recorded at emit time. The cut's own end-to-end test emitted a project AFTER
    the edit, so its hashes came from the new asset and it conformed BY CONSTRUCTION -- a
    fixture structurally incapable of failing this way.

    This test is not structurally incapable, and the reason is the positive control below:
    the bundle's own copy of the asset and the shared maintained tree's copy carry
    DIFFERENT bytes. So emit and the render agree here only if they resolve the asset from
    the same place. Un-wire either side and the recorded hashes stop reproducing.

WHAT MAKES THE CONTROL LOAD-BEARING
    If those two sources ever hold identical bytes, this test passes no matter what -- the
    same vacuous-green shape as a fixture that agrees with the code it is testing. So the
    difference is ASSERTED, and the test SKIPS with that reason rather than passing when it
    cannot discriminate. A test that cannot fail is not evidence.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO_ROOT = Path(__file__).resolve().parents[3]
TRANSCRIPT = Path.home() / "wizard-pilot-2026-06-01" / "wizard_transcript.jsonl"
SHAPE = "markdown-CC"
# The version that carries its own maintained assets, and one that deliberately does not.
SCOPED_VERSION = "v0.26.0"
FALLBACK_VERSION = "v0.25.0"
ASSET_RELPATH = Path("model-tiers") / "markdown-CC.json"


def _bundle(version: str) -> Path:
    return REPO_ROOT / "wizard" / "foundation-bundles" / version


def _sources_differ() -> bool:
    """The control. Both must exist AND differ, or this fixture cannot discriminate."""
    scoped = _bundle(SCOPED_VERSION) / ASSET_RELPATH
    shared = _bundle("v0") / ASSET_RELPATH
    if not (scoped.is_file() and shared.is_file()):
        return False
    return scoped.read_bytes() != shared.read_bytes()


def _why_skip() -> str:
    if not TRANSCRIPT.exists():
        return f"requires the preserved pilot transcript at {TRANSCRIPT}"
    if not (_bundle(SCOPED_VERSION) / ASSET_RELPATH).is_file():
        return (f"{SCOPED_VERSION} carries no bundle-scoped copy of {ASSET_RELPATH}, so "
                "there is no version-scoped resolution to exercise")
    if not _sources_differ():
        return ("THE CONTROL FAILS: the bundle-scoped asset and the shared maintained "
                "tree hold IDENTICAL bytes, so emit and render would agree even if they "
                "read different files. Skipping rather than reporting a pass this "
                "fixture cannot justify.")
    return ""


@unittest.skipIf(_why_skip(), _why_skip() or "ok")
class EmitAndTheConformanceGateResolveTheSameAsset(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _emit(self, version: str) -> Path:
        import interview_cli as cli  # type: ignore
        proj = self.tmp / f"proj-{version}"
        cli.cmd_emit_system(
            str(TRANSCRIPT), SHAPE, str(proj), str(REPO_ROOT),
            bundle_version=version,
            generator_version_override="0" * 40,
        )
        m = json.loads((proj / ".wizard" / "manifest.json").read_text())
        self.assertEqual(m["foundation_bundle_version"], version)
        return proj

    def _conformance(self, proj: Path):
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import check_replay_conformance_preflight as pf  # type: ignore
        return pf.run(proj, SCOPED_VERSION, REPO_ROOT)

    def test_a_project_emitted_at_the_scoped_version_conforms(self):
        """The load-bearing one. Emit reads the bundle's own asset; the gate re-renders and
        must reproduce every recorded hash. If either side is un-wired, the two sources
        differ (asserted by the control) and this refuses."""
        proj = self._emit(SCOPED_VERSION)
        result = self._conformance(proj)
        self.assertEqual(
            result.status, "PASS",
            f"a project emitted at {SCOPED_VERSION} does not conform against the same "
            f"tree it was emitted from: {result.detail}. Emit and the render resolved a "
            "maintained asset from different places -- which fails conformance for EVERY "
            "newly-emitted project, not just this fixture.")

    def test_the_scoped_emit_carries_the_bundles_own_model_id(self):
        """Conformance alone would also be satisfied by both sides reading the STALE
        asset. This pins the delivery half: the emitted project carries the id the
        bundle's own copy declares, not the shared tree's."""
        proj = self._emit(SCOPED_VERSION)
        scoped_id = json.loads(
            (_bundle(SCOPED_VERSION) / ASSET_RELPATH).read_text())["model_tiers"]["high"]
        shared_id = json.loads(
            (_bundle("v0") / ASSET_RELPATH).read_text())["model_tiers"]["high"]
        self.assertNotEqual(scoped_id, shared_id, "control: the two ids must differ")
        launcher = (proj / "start-session.sh").read_text()
        self.assertIn(scoped_id, launcher)
        self.assertNotIn(shared_id, launcher)

    def test_a_project_emitted_at_a_version_with_no_copies_still_conforms(self):
        """The FALLBACK leg. Every already-released bundle carries no copies and can never
        gain any, so ambient resolution must keep working -- this is the half that keeps
        existing operator projects appliable."""
        self.assertFalse((_bundle(FALLBACK_VERSION) / ASSET_RELPATH).exists(),
                         f"premise gone: {FALLBACK_VERSION} has gained a scoped copy")
        proj = self._emit(FALLBACK_VERSION)
        result = self._conformance(proj)
        self.assertEqual(result.status, "PASS", result.detail)


if __name__ == "__main__":
    unittest.main()
