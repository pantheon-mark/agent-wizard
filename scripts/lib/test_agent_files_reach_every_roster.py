"""Upgrades keep EVERY project's agent files current, whatever its agents are called.

A bundle's contract names the agents of the one project it was generated from. Every test
here once emitted from that same project's transcript, so the whole suite shared the
assumption and none of it could see that another project's agents were skipped while the
upgrade reported `applied`. The renamed roster below is what breaks the assumption.
"""
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parent
sys.path[:0] = [str(LIB), str(LIB.parent)]
REPO = LIB.parents[2]
sys.path.insert(0, str(REPO / "tools"))

TRANSCRIPT = Path.home() / "wizard-pilot-2026-06-01" / "wizard_transcript.jsonl"
SHAPE, OLD, NEW = "markdown-CC", "v0.27.0", "v0.28.0"
RENAMED = {"call-notes helper": "invoice clerk", "drafting helper": "reply writer",
           "master-list keeper": "ledger owner", "prep helper": "packer",
           "research helper": "price finder", "coordinator": "dispatcher"}
BUNDLE = REPO / "wizard" / "foundation-bundles" / NEW
TIERS = json.loads((BUNDLE / "model-tiers" / f"{SHAPE}.json").read_text())["model_tiers"]


def _launch_models(proj):
    """{script: model it launches}, for the session launcher and every agent script."""
    return {p.name: re.search(r'^(?:AGENT_)?MODEL="(.*)"$', p.read_text(), re.M).group(1)
            for p in [proj / "start-session.sh", *sorted((proj / "agents/scripts").glob("*.sh"))]}


def _expected(proj):
    want = {"start-session.sh": TIERS["high"]}
    recorded = json.loads((proj / ".wizard/replay-capsule.json").read_text())["operating"]["by_relpath"]
    for rel, inputs in recorded.items():
        if "MODEL_TIER" in inputs:
            want[f"{inputs['AGENT_NAME']}.sh"] = TIERS[inputs["MODEL_TIER"]]
    return want


@unittest.skipUnless(TRANSCRIPT.exists(), f"requires the preserved transcript at {TRANSCRIPT}")
class AgentFilesReachEveryRoster(unittest.TestCase):

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)

    def _emit(self, version, renamed):
        import interview_cli as cli
        text = TRANSCRIPT.read_text()
        for a, b in RENAMED.items() if renamed else ():
            text = text.replace(a, b).replace(a.capitalize(), b.capitalize())
        transcript = self.tmp / "t.jsonl"
        transcript.write_text(text)
        proj = self.tmp / f"proj-{version}"
        # Renaming agents in a recorded transcript invalidates its confirmations.
        with mock.patch("derivation_groups.group_confirmation_is_stale", lambda *a, **k: False), \
                redirect_stdout(io.StringIO()):
            cli.cmd_emit_system(str(transcript), SHAPE, str(proj), str(REPO),
                                bundle_version=version, generator_version_override="0" * 40)
        names = {p.stem for p in (proj / "agents/scripts").glob("*.sh")}
        self.assertEqual(len(names), 6)
        self.assertEqual("dispatcher" in names, renamed, "control: the roster was not renamed")
        return proj

    def _upgrade(self, proj, to, *flags):
        r = subprocess.run(
            [sys.executable, "-B", str(LIB.parent / "wizard_upgrade.py"), "upgrade", "--to", to, *flags,
             "--manifest-path", str(proj / ".wizard/manifest.json"),
             "--registry-path", str(REPO / "wizard/registry/foundation-bundles.json")],
            cwd=proj, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def _conforms(self, proj):
        import check_replay_conformance_preflight as pf
        r = pf.run(proj, NEW, REPO)
        self.assertEqual(r.status, "PASS", r.detail)

    def test_a_new_project_starts_on_the_bundles_models_and_conforms(self):
        for renamed in (False, True):
            with self.subTest(renamed=renamed):
                proj = self._emit(NEW, renamed)
                self.assertEqual(_launch_models(proj), _expected(proj))
                self._conforms(proj)
                import shutil
                shutil.rmtree(proj)

    def test_an_upgrade_moves_every_agent_in_either_roster(self):
        for renamed in (False, True):
            with self.subTest(renamed=renamed):
                proj = self._emit(OLD, renamed)
                before = _launch_models(proj)
                self.assertFalse(set(before.values()) & set(TIERS.values()), "control: already current")
                code, out = self._upgrade(proj, NEW, "--apply")
                self.assertEqual(code, 0, out[-800:])
                self.assertEqual(_launch_models(proj), _expected(proj))
                self.assertEqual(set(_launch_models(proj)), set(before), "agents were added or lost")
                self._conforms(proj)
                import shutil
                shutil.rmtree(proj)

    def test_a_renamed_roster_that_missed_earlier_updates_is_caught_up(self):
        """The aged project: created long ago, updated since, agents skipped each time."""
        proj = self._emit("v0.20.0", True)
        code, out = self._upgrade(proj, OLD, "--apply")
        self.assertEqual(code, 0, out[-800:])
        # Versions before the opt-in skipped these files, so a project on one must not be held
        # to them. This is also the control: the project really did miss that update.
        manifest = json.loads((proj / ".wizard/manifest.json").read_text())
        self.assertEqual(manifest["foundation_bundle_version"], OLD)
        self.assertEqual(manifest["managed_files"]["agents/scripts/invoice-clerk.sh"]
                         ["live_lineage_version"], "v0.20.0")
        code, out = self._upgrade(proj, NEW, "--apply")
        self.assertEqual(code, 0, out[-800:])
        self.assertEqual(_launch_models(proj), _expected(proj))
        self._conforms(proj)
        fresh = self._emit(NEW, True)
        for sub in ("scripts", "prompts"):
            for f in (fresh / "agents" / sub).iterdir():
                self.assertEqual((proj / "agents" / sub / f.name).read_text(), f.read_text(), f.name)

    def test_a_hand_edited_script_is_asked_about_then_gets_the_current_model(self):
        """Never the creation-day model: that is what replaying the recorded string wrote."""
        proj = self._emit(OLD, False)
        script = proj / "agents/scripts/coordinator.sh"
        edited = re.sub(r'^AGENT_MODEL=".*"$', 'AGENT_MODEL="claude-my-choice"', script.read_text(), flags=re.M)
        script.write_text(edited)
        code, out = self._upgrade(proj, NEW, "--apply")
        self.assertNotEqual(code, 0)
        self.assertIn("--ack", out)
        self.assertEqual(script.read_text(), edited, "a refused upgrade changed the file")
        code, out = self._upgrade(proj, NEW, "--apply", "--ack")
        self.assertEqual(code, 0, out[-800:])
        self.assertEqual(_launch_models(proj), _expected(proj))
        backup = proj / f".wizard/backups/pre-{NEW}/agents/scripts/coordinator.sh"
        self.assertEqual(backup.read_text(), edited)

    def test_an_agent_the_operator_removed_stays_removed_and_blocks_nothing(self):
        """Refusing over a file the operator deleted on purpose left them no way forward."""
        for renamed, name in ((False, "call-notes-helper"), (True, "invoice-clerk")):
            with self.subTest(name):
                proj = self._emit(OLD, renamed)
                gone = [f"agents/scripts/{name}.sh", f"agents/prompts/{name}_prompt.md"]
                for rel in gone:
                    (proj / rel).unlink()
                code, out = self._upgrade(proj, NEW, "--apply")
                self.assertEqual(code, 0, out[-800:])
                for rel in gone:
                    self.assertFalse((proj / rel).exists(), "a removed agent came back")
                    self.assertIn(rel, out.split("no longer in your project")[1])
                want = _expected(proj)
                del want[f"{name}.sh"]
                self.assertEqual(_launch_models(proj), want)
                self._conforms(proj)  # and the next upgrade is not blocked either
                import shutil
                shutil.rmtree(proj)

    def test_any_other_missing_file_still_refuses(self):
        proj = self._emit(OLD, False)
        (proj / "agents/prompts/orchestrator_prompt.md").unlink()
        code, out = self._upgrade(proj, NEW, "--apply")
        self.assertNotEqual(code, 0)
        self.assertIn("is missing on disk", out)

    def test_the_replay_check_covers_this_projects_agents(self):
        """Delivered files are verified before the NEXT upgrade merges against them."""
        import check_replay_conformance_preflight as pf
        proj = self._emit(NEW, True)
        path = proj / ".wizard/manifest.json"
        manifest = json.loads(path.read_text())
        for rel in ("agents/scripts/invoice-clerk.sh", "agents/prompts/invoice-clerk_prompt.md"):
            with self.subTest(rel):
                broken = json.loads(json.dumps(manifest))
                broken["managed_files"][rel]["base_hash"] = "sha256:" + "0" * 64
                path.write_text(json.dumps(broken))
                r = pf.run(proj, NEW, REPO)
                self.assertNotEqual(r.status, "PASS")
                self.assertIn(rel, str(r.detail) + str(r))

    def test_the_preview_names_this_projects_agents_and_nobody_elses(self):
        proj = self._emit(OLD, True)
        code, out = self._upgrade(proj, NEW, "--plan-only")
        self.assertEqual(code, 0, out[-800:])
        self.assertIn("agents/scripts/invoice-clerk.sh", out)
        self.assertIn("This agent moves to the current Claude model", out)
        self.assertNotIn("call-notes-helper", out)

    def test_the_preview_and_the_upgrade_resolve_the_same_rule_for_a_renamed_agent(self):
        """Creation records a cruder rule for an agent it has no name for (ask, then replace).
        The contract's rule (merge the operator's edits) must win in the preview, as it does
        in the upgrade, or the preview promises something that will not happen."""
        from upgrade import compute_upgrade_plan, load_registry
        proj = self._emit(OLD, True)
        rel = "agents/prompts/invoice-clerk_prompt.md"
        prompt = proj / rel
        prompt.write_text(prompt.read_text() + "\n## My own rules\n\nAlways copy in the bookkeeper.\n")
        manifest = json.loads((proj / ".wizard/manifest.json").read_text())
        self.assertEqual(manifest["managed_files"][rel]["merge_strategy"], "warn_on_drift", "control")
        reg = REPO / "wizard/registry/foundation-bundles.json"
        plan = compute_upgrade_plan(proj, manifest, NEW, load_registry(reg), reg)
        got = {e.path: e.merge_strategy for e in plan.drift_report.entries}
        self.assertEqual(got[rel], "three_way")
        code, out = self._upgrade(proj, NEW, "--apply")
        self.assertEqual(code, 0, out[-800:])
        self.assertIn("Always copy in the bookkeeper.", prompt.read_text())


class WhichAgentsTheContractNames(unittest.TestCase):
    """The rewrite itself, on the released contract."""

    CONTRACT = json.loads((BUNDLE / "system-artifacts.json").read_text())

    @staticmethod
    def _agent_files(artifacts):
        return {a["relpath"] for a in artifacts
                if a["relpath"].startswith(("agents/scripts/", "agents/prompts/"))}

    def _capsule(self, *names):
        by = {"agents/prompts/orchestrator_prompt.md": {"MODEL_TIER_HIGH": "high"}}
        for n in names:
            by[f"agents/scripts/{n}.sh"] = {"AGENT_NAME": n, "AGENT_MODEL": "m"}
        return {"operating": {"by_relpath": by}}

    def test_a_project_with_no_specialists_is_offered_nobody_elses(self):
        from bundle_templates import contract_for_project
        got = contract_for_project(self.CONTRACT, self._capsule())
        self.assertEqual(self._agent_files(got["artifacts"]), {
            "agents/prompts/orchestrator_prompt.md", "agents/prompts/qa_agent_prompt.md"})

    def test_everything_that_is_not_per_agent_is_left_alone(self):
        from bundle_templates import contract_for_project
        got = contract_for_project(self.CONTRACT, self._capsule("a"))
        mine = {"agents/scripts/a.sh", "agents/prompts/a_prompt.md"}
        self.assertEqual({a["relpath"] for a in got["artifacts"]} - mine,
                         {a["relpath"] for a in self.CONTRACT["artifacts"]}
                         - {r for r in self._agent_files(self.CONTRACT["artifacts"])
                            if "orchestrator" not in r and "qa_agent" not in r})

    def test_rebuilding_an_old_setup_record_covers_the_projects_own_agents(self):
        """It reproduces what creation wrote, and creation always used the real roster, so no
        bundle has to opt in."""
        from upgrade_migrate import _operating_render_relpaths_for
        rels = {r for r in _operating_render_relpaths_for("v0.6.0", REPO, self._capsule("a"))
                if r.startswith("agents/scripts/")}
        self.assertEqual(rels, {"agents/scripts/a.sh"})


if __name__ == "__main__":
    unittest.main()
