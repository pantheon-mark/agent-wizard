"""What an operator is told about the protection on their update source must be true.

The path rule in ``.claude/settings.json`` binds the assistant's file-editing tools. It does not
bind a shell command, so text saying the file "cannot" be changed promised more than is delivered.
"""

import unittest

from update_source import render_update_source
from upgrade_scaffold_emitter import render_command_surface


class TheProtectionIsDescribedAtItsRealWidth(unittest.TestCase):

    def test_the_note_names_the_limit_and_makes_no_guarantee(self):
        note = render_update_source()["_note"]
        self.assertNotIn("cannot", note)
        self.assertIn("file-editing tools", note)
        self.assertIn("shell command", note)

    def test_the_upgrade_guide_does_not_promise_it_cannot_be_changed(self):
        text = " ".join(render_command_surface().split())
        self.assertIn("`.wizard/update-source.json`", text)
        self.assertNotIn("protected so it cannot be changed", text)
        self.assertIn("shell command", text)


if __name__ == "__main__":
    unittest.main()
