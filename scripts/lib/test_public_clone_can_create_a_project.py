"""A project can be created from the PUBLIC copy of the wizard, the way the manual says.

The public repo is this repo's `wizard/` folder on its own, so a clone has no `wizard/` folder
inside it. One lookup assumed there was one. It sat in the last step of the interview, so
everyone who followed the manual answered every question and then could not get a project. Every
test created projects from this repo, where that folder exists.
"""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parent
WIZARD = LIB.parents[1]
TRANSCRIPT = Path.home() / "wizard-pilot-2026-06-01" / "wizard_transcript.jsonl"


@unittest.skipUnless(TRANSCRIPT.exists(), f"requires the preserved transcript at {TRANSCRIPT}")
class ThePublicLayout(unittest.TestCase):

    def test_the_documented_last_step_creates_a_project(self):
        """The command from the interview's closing step, run inside a real clone."""
        with tempfile.TemporaryDirectory() as td:
            clone, proj = Path(td) / "agent-wizard", Path(td) / "my-project"
            clone.mkdir()
            files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "."], cwd=WIZARD,
                                   capture_output=True, text=True, check=True).stdout.split("\n")
            newest = max((p.name for p in (WIZARD / "foundation-bundles").glob("v0.*")),
                         key=lambda v: [int(n) for n in v[1:].split(".")])
            for rel in filter(None, files):
                # Other released versions are not read here; leaving them out keeps this quick.
                if re.match(r"foundation-bundles/v0\.", rel) and f"/{newest}/" not in rel:
                    continue
                (clone / rel).parent.mkdir(parents=True, exist_ok=True)
                (clone / rel).write_bytes((WIZARD / rel).read_bytes())
            self.assertFalse((clone / "wizard").exists(), "control: this is not the public layout")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "gc.auto=0",
                   "-c", "maintenance.auto=false"]
            for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "clone"]):
                subprocess.run([*git, *args], cwd=clone, check=True, capture_output=True)
            r = subprocess.run(
                [sys.executable, "-B", "scripts/interview_cli.py", "emit-system",
                 "--transcript", str(TRANSCRIPT), "--shape", "markdown-CC",
                 "--target-dir", str(proj), "--build-repo-root", str(clone),
                 "--project-name", "My Project"],
                cwd=clone, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-800:])
            for rel in ("CLAUDE.md", "start-session.sh", "vision.md", ".wizard/manifest.json"):
                self.assertTrue((proj / rel).stat().st_size, rel)

    def test_the_instructions_say_how_to_read_their_own_paths(self):
        """They are written `wizard/...`, which does not exist inside a clone."""
        text = (WIZARD / "CLAUDE.md").read_text()
        head = text[:text.index("## How to start")]
        self.assertIn("drop the `wizard/` at the front", head)
        self.assertIn("the wizard directory root", head)


if __name__ == "__main__":
    unittest.main()
