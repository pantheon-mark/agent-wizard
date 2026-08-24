"""A contract that cannot be read must REFUSE, not silently skip the whole operating layer.

THE DEFECT
    `_operating_render_relpaths` returned `[]` for BOTH of two very different situations:

      * the current bundle has NO contract -- a foundation-only bundle, which is a real,
        declared, legitimate shape; and
      * the contract exists and is MALFORMED -- which is not "foundation-only", it is
        "could not establish".

    Returning `[]` for the second means the conformance gate verifies the foundation leg,
    finds no operating relpaths to check, and PASSES -- having silently skipped the entire
    operating layer. That conflicts with this codebase's own rule that nothing may pass by
    default and silence must refuse.

WHY IT MATTERS MORE NOW THAN WHEN IT WAS FILED
    The gate now SURFACES what it verified, and that surface is frozen into the verified base
    set an upgrade would merge against. Under the silent skip, a malformed contract yields an
    artifact covering only the foundation entries while reporting a successful reconstruction
    over "the covered surface" -- a fraction of the managed files, presented as complete. The
    fail-open acquired a second, worse consequence.

WHY THE ABSENT CASE IS DELIBERATELY LEFT ALONE -- this is the load-bearing half
    A fail-closed check can itself brick everything, so its input set has to be scoped rather
    than widened by reflex. Measured over the real registry: 33 of 36 registered bundles carry
    the contract and 3 do NOT (v0.3.0, v0.4.0, v0.5.0). Making ABSENCE refuse would refuse
    every upgrade for a project sitting on one of those three. Absence stays `[]`.

    And the other half of the same measurement is why refusing on MALFORMED is safe: all 33
    contracts that exist parse cleanly, so this change refuses zero registered versions.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import upgrade_apply as ua  # noqa: E402
from upgrade_apply import CONTRACT_BASENAME  # noqa: E402

VERSION = "v0.25.0"


def _build_root(tmp: Path, contract_text=None) -> Path:
    """A build repo root carrying one bundle, optionally with a contract of our choosing."""
    root = tmp / "build-repo"
    bundle = ua.wizard_subroot(root) / "foundation-bundles" / VERSION
    bundle.mkdir(parents=True, exist_ok=True)
    if contract_text is not None:
        (bundle / CONTRACT_BASENAME).write_text(contract_text, encoding="utf-8")
    return root


def _manifest():
    return {"managed_files": {"project_instructions.md": {"base_hash": "sha256:x"}}}


class AbsentContractStillMeansFoundationOnly(unittest.TestCase):
    """★ THE BRICK GUARD. Refusing here would refuse every upgrade for 3 real versions."""

    def test_no_contract_returns_empty_and_does_NOT_raise(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td), contract_text=None)
            got = ua._operating_render_relpaths(VERSION, root, _manifest(), {})
        self.assertEqual(got, [], "a foundation-only bundle must still yield no operating "
                                  "relpaths; refusing here bricks v0.3.0-v0.5.0 projects")


class MalformedContractRefuses(unittest.TestCase):
    """'Could not establish' is not 'established that there is nothing here'."""

    def test_malformed_json_raises_and_names_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td), contract_text="{ this is not json ")
            with self.assertRaises(ua.UpgradeApplyError) as ctx:
                ua._operating_render_relpaths(VERSION, root, _manifest(), {})
        msg = str(ctx.exception)
        self.assertIn(CONTRACT_BASENAME, msg,
                      "the refusal must name the file that could not be read")
        self.assertIn(VERSION, msg)

    def test_an_unreadable_contract_raises_rather_than_skipping(self):
        """A permission error is likewise 'could not establish'. Previously it escaped as an
        untyped OSError, which the operator meets as a traceback rather than a refusal."""
        if os.geteuid() == 0:
            self.skipTest("running as root; chmod cannot make a file unreadable")
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td), contract_text=json.dumps({"artifacts": []}))
            contract = ua.wizard_subroot(root) / "foundation-bundles" / VERSION / CONTRACT_BASENAME
            contract.chmod(0o000)
            try:
                with self.assertRaises(ua.UpgradeApplyError) as ctx:
                    ua._operating_render_relpaths(VERSION, root, _manifest(), {})
            finally:
                contract.chmod(0o644)
        self.assertIn(CONTRACT_BASENAME, str(ctx.exception))


class AWellFormedContractStillWorks(unittest.TestCase):
    """The change must not alter the path everything actually takes."""

    def test_a_valid_contract_still_yields_its_managed_render_relpaths(self):
        contract = json.dumps({"artifacts": [
            {"relpath": "project_instructions.md", "delivery": "wizard",
             "render_kind": ua.RENDER_KIND_RENDER},
            {"relpath": "not_managed.md", "delivery": "wizard",
             "render_kind": ua.RENDER_KIND_RENDER},
            {"relpath": "copied.md", "delivery": "wizard", "render_kind": "copy"},
        ]})
        with tempfile.TemporaryDirectory() as td:
            root = _build_root(Path(td), contract_text=contract)
            got = ua._operating_render_relpaths(VERSION, root, _manifest(), {})
        self.assertEqual(got, ["project_instructions.md"],
                         "only wizard-delivered render-kind entries that are MANAGED belong")


class TheRefusalReachesTheGate(unittest.TestCase):
    """The consequence that matters: the gate refuses instead of passing a skipped leg."""

    def test_a_malformed_contract_makes_the_conformance_gate_REFUSE(self):
        """★ Before this change the gate PASSED here, having verified the foundation leg and
        silently skipped every operating-layer file. With the surface now frozen into the
        verified base set, that pass would have produced an artifact covering a fraction of
        the managed surface while reporting a complete reconstruction."""
        rv = ua._render_version
        try:
            ua._render_version = lambda v, i, r, *, asset_closure=None: {}
            with tempfile.TemporaryDirectory() as td:
                root = _build_root(Path(td), contract_text="{ not json ")
                with self.assertRaises(ua.UpgradeApplyError) as ctx:
                    ua._replay_conformance_check(
                        VERSION, {}, root, {},
                        capsule={}, manifest=_manifest(), project_name="p")
        finally:
            ua._render_version = rv
        self.assertIn(CONTRACT_BASENAME, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
