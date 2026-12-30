"""An upgrade moves every agent to the target version's models, not only the launcher.

THE DEFECT. `start-session.sh` took its model from the target bundle's tier map, while each
agent script replayed the model STRING recorded on the day the project was created. So no
upgrade ever moved an agent, and one that changed the script template would have written the
creation-day model back over an operator's own correction.

WHY IT IS OPT-IN PER BUNDLE. An upgrade first re-renders the version a project is ON and
refuses if the bytes differ from what it recorded. Every release before this behaviour
recorded the replayed string, so those versions must keep replaying it. A bundle opts in by
declaring `model-tiers-v2`; the shared `v0` file must therefore stay `v1`, with its values
frozen, because every release without its own copy re-renders from it.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bundle_templates import RenderAssetClosure  # noqa: E402
from model_tiers import default_registry_dir, load_model_tiers  # noqa: E402
from upgrade_apply import _render_operating_layer  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SHAPE = "markdown-CC"
NEW = {"high": "claude-new-high", "standard": "claude-new-standard", "fast": "claude-new-fast"}
OLD = {"high": "claude-old-high[1m]", "standard": "claude-old-standard", "fast": "claude-old-fast"}
AGENTS = {"lead": "high", "writer": "standard", "sorter": "fast"}
CRON = "agents/cron/cron_config.md"


def _capsule():
    by = {"agents/prompts/orchestrator_prompt.md": {"MODEL_TIER_HIGH": "high"},
          CRON: {"CRON_ENTRIES": (
              "| lead | Uses claude-old-high[1m] daily | Every hour | `0 * * * *` | claude --model "
              f"{OLD['high']} --print \"Act as the Orchestrator (agents/prompts/"
              "orchestrator_prompt.md). Scheduled trigger: agent=lead\" | — | — |")}}
    for name, tier in AGENTS.items():
        by[f"agents/prompts/{name}_prompt.md"] = {"AGENT_NAME": name, "MODEL_TIER": tier}
        by[f"agents/scripts/{name}.sh"] = {
            "AGENT_NAME": name, "AGENT_MODEL": OLD[tier], "OUTPUT_DIRECTORY": "work/out",
            "ADDITIONAL_CONTEXT_FILES": ""}
    return {"system_shape": SHAPE, "foundation_doc_inputs": {}, "operating": {"by_relpath": by}}


class AgentModelsFollowTheTargetVersion(unittest.TestCase):

    def _render(self, contract_version, capsule=None):
        """Render through the engine's own function, from a real bundle's templates."""
        capsule = capsule or _capsule()
        # The per-agent template lookup is by declared relpath, so borrow declared names.
        declared = [a["relpath"] for a in json.loads(
            (REPO / "wizard/foundation-bundles/v0.27.0/system-artifacts.json").read_text()
        )["artifacts"] if a["relpath"].startswith("agents/scripts/")]
        by = capsule["operating"]["by_relpath"]
        rename = dict(zip(AGENTS, declared))
        for name, rel in rename.items():
            by[rel] = by.pop(f"agents/scripts/{name}.sh")
        with tempfile.TemporaryDirectory() as td:
            reg = Path(td)
            (reg / f"{SHAPE}.json").write_text(json.dumps({
                "contract_id": "model-tiers", "contract_version": contract_version,
                "system_shape": SHAPE, "model_tiers": NEW}))
            out = _render_operating_layer(
                "v0.27.0", [*rename.values(), CRON], capsule=capsule, capsule_inputs={},
                project_name="p", build_repo_root=REPO,
                asset_closure=RenderAssetClosure(model_tiers_dir=reg))
        return {n: out[r] for n, r in rename.items()}, out[CRON]

    def test_every_agent_script_gets_its_own_tiers_current_model(self):
        scripts, _ = self._render("model-tiers-v2")
        for name, tier in AGENTS.items():
            self.assertIn(f'AGENT_MODEL="{NEW[tier]}"', scripts[name])
            self.assertNotIn(OLD[tier], scripts[name])

    def test_the_scheduled_command_gets_the_high_tier_and_nothing_else_moves(self):
        _, cron = self._render("model-tiers-v2")
        self.assertIn(f"claude --model {NEW['high']} --print", cron)
        self.assertIn("Uses claude-old-high[1m] daily", cron, "operator prose was rewritten")

    def test_a_version_that_has_not_opted_in_still_replays_what_it_recorded(self):
        """The half that keeps every existing project upgradable."""
        scripts, cron = self._render("model-tiers-v1")
        for name, tier in AGENTS.items():
            self.assertIn(f'AGENT_MODEL="{OLD[tier]}"', scripts[name])
        self.assertIn(f"claude --model {OLD['high']} --print", cron)

    def test_an_agent_with_no_recorded_tier_keeps_its_model_rather_than_a_guess(self):
        capsule = _capsule()
        del capsule["operating"]["by_relpath"]["agents/prompts/writer_prompt.md"]
        scripts, _ = self._render("model-tiers-v2", capsule)
        self.assertIn(f'AGENT_MODEL="{OLD["standard"]}"', scripts["writer"])
        self.assertIn(f'AGENT_MODEL="{NEW["high"]}"', scripts["lead"])


class TheSharedTierFileIsFrozen(unittest.TestCase):

    def test_its_values_and_contract_never_move(self):
        """Changing these made a published version impossible to apply once already."""
        self.assertEqual(load_model_tiers(SHAPE), {
            "high": "claude-opus-4-8[1m]", "standard": "claude-sonnet-4-6",
            "fast": "claude-haiku-4-5-20251001"})
        data = json.loads((default_registry_dir() / f"{SHAPE}.json").read_text())
        self.assertEqual(data["contract_version"], "model-tiers-v1")

    def test_its_own_note_says_so(self):
        note = json.loads((default_registry_dir() / f"{SHAPE}.json").read_text())["maintained_note"]
        self.assertTrue(note.startswith("FROZEN"), note[:80])
        self.assertNotIn("UPDATE these strings", note)


if __name__ == "__main__":
    unittest.main()
