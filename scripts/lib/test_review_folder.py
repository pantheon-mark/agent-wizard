"""What an update leaves in the review folder must be safe to act on.

The saved new version used to open with an eight-line note, inside the file body. Somebody taking
that version wrote the note into their own document, and what they had still did not match what the
update recorded. The advice now sits beside the files, and says the thing that matters: on a real
project, taking the whole new version of one file would have wiped settings its owner had filled in.
"""

import tempfile
import unittest
from pathlib import Path

import upgrade_apply as ua


class Base(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / ".wizard" / "upgrade-review" / "v1-to-v2"

    def guide(self, *files):
        written = ua._write_review_guide(self.dir, list(files))
        self.assertEqual(written, f".wizard/upgrade-review/v1-to-v2/{ua.REVIEW_GUIDE_NAME}")
        return (self.dir / ua.REVIEW_GUIDE_NAME).read_text(encoding="utf-8")

    def line_for(self, relpath, ours, theirs):
        [line] = [l for l in self.guide((relpath, ours, theirs)).splitlines()
                  if l.startswith(f"- `{relpath}`")]
        return line


class TheSavedVersionIsOnlyTheNewVersion(Base):

    def test_every_byte_is_the_new_version(self):
        theirs = "# Doc\n\nnew wording, with an accent: \u00e9\n"
        ua._write_review_sidecar(self.dir, "docs/a.md", "# Doc\n\nmine\n", theirs)
        self.assertEqual((self.dir / "docs/a.md.new").read_text(encoding="utf-8"), theirs)
        self.assertEqual((self.dir / "docs/a.md.ours").read_text(encoding="utf-8"),
                         "# Doc\n\nmine\n")


class TheGuideSaysWhatTakingItWholeWouldCost(Base):

    def test_it_warns_when_lines_of_yours_would_go(self):
        ours = "| Topic | set up in June |\n| Email | on |\n| Same | same |\n"
        theirs = "| Topic | (not set) |\n| Email | (not set) |\n| Same | same |\n"
        line = self.line_for("settings.md", ours, theirs)
        self.assertIn("2 lines of yours", line)
        self.assertIn("Do not replace your file", line)

    def test_one_line_reads_as_one_line(self):
        self.assertIn("1 line of yours", self.line_for("a.md", "x\nkeep\n", "y\nkeep\n"))

    def test_a_moved_line_counts_because_a_person_would_see_it_move(self):
        self.assertIn("of yours", self.line_for("a.md", "a\nb\n", "b\na\n"))

    def test_it_says_so_when_nothing_of_yours_would_go(self):
        line = self.line_for("list.md", "a\nb\n", "a\nnew\nb\n")
        self.assertIn("only adds", line)
        self.assertNotIn("Do not replace", line)

    def test_blank_lines_alone_are_not_reported_as_your_work(self):
        line = self.line_for("a.md", "a\n\n\nb\n", "a\nb\n")
        self.assertIn("only blank lines differ", line)

    def test_it_covers_every_file_and_says_nothing_was_applied(self):
        text = self.guide(("a.md", "1\n", "2\n"), ("docs/b.md", "1\n", "1\n2\n"))
        self.assertIn("- `a.md`", text)
        self.assertIn("- `docs/b.md`", text)
        self.assertIn("Nothing in this folder has been applied", " ".join(text.split()))


class TheUpdateSummaryPointsAtTheGuide(unittest.TestCase):

    def test_the_summary_names_it_where_files_were_kept_back(self):
        kept_back = ua.UpgradeApplyResult(
            operator_project_path="/p", from_version="v1", to_version="v2",
            classification=ua.APPLY_RESULT_PARTIAL, upgrade_id="v1-to-v2",
            files_in_review=["a.md"])
        self.assertIn(ua.REVIEW_GUIDE_NAME, ua.render_apply_result(kept_back))
        nothing_kept_back = ua.UpgradeApplyResult(
            operator_project_path="/p", from_version="v1", to_version="v2",
            classification=ua.APPLY_RESULT_APPLIED, upgrade_id="v1-to-v2")
        self.assertNotIn(ua.REVIEW_GUIDE_NAME, ua.render_apply_result(nothing_kept_back))


if __name__ == "__main__":
    unittest.main()
