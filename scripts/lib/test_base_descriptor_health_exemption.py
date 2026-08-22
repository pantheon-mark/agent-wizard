"""A fresh writes-back project must not be RED FOR LIFE because of base sentinels.

THE DEFECT. A fresh emit writes three base descriptors -- ``__builtin__:irreversible_external``,
``__builtin__:sensitive_data``, ``__builtin__:standing_automation`` -- which exist solely to
satisfy the coverage gate. ``capability_health`` was the ONE module in this package that did
not know they are sentinels rather than capabilities (four siblings carry the prefix constant;
this module carried zero). So it enumerated them, found each had no source file, and reported
``overall: red`` / ``normal_status_allowed: False``.

WHY THAT IS A DEFECT AND NOT AN HONEST WITHHOLDING, measured rather than argued:

  * ``accepted`` is never consulted on that branch, so it is not withheld-pending-acceptance;
  * ``capability_registration`` and ``acceptance_ceremony`` BOTH refuse ``__builtin__:`` ids by
    name, so no rebuild, trial or acceptance can ever clear it -- the project is red FOR LIFE;
  * the string ``__builtin__`` appears in 0 operator-facing documents, so the three ids the
    operator is shown are unexplained anywhere.

WHY IT MATTERS MORE THAN ITS SIZE. Every protection in this system rests on a typed honest
status the operator is meant to trust and an agent is meant to relay faithfully. An operator
taught on day one that ``red`` is permanent and unactionable is the enabling condition for the
narration failures recorded against this project -- softening a typed ``red`` is a RATIONAL
response to a status nobody can act on.

SCOPE OF THE FIX, asserted below in both directions: base sentinels stop producing a red
capability record; a REAL declared capability with no source file still does. The exemption is
narrow, and it does not touch the coverage gate the sentinels exist to satisfy.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health as chealth  # noqa: E402
from external_write import acceptance_ceremony as _ceremony  # noqa: E402
from external_write import capability_registration as _registration  # noqa: E402

_SENTINELS = ["__builtin__:irreversible_external",
              "__builtin__:sensitive_data",
              "__builtin__:standing_automation"]


def _project(tmp, descriptor_ids):
    root = Path(tmp)
    (root / "security").mkdir(parents=True, exist_ok=True)
    (root / "security" / "capability_descriptors.json").write_text(
        json.dumps([{"id": i, "accepted": False} for i in descriptor_ids]), encoding="utf-8")
    (root / "agents" / "handoffs").mkdir(parents=True, exist_ok=True)
    (root / "agents" / "handoffs" / "pending_migrations.json").write_text("[]", encoding="utf-8")
    return str(root)


class BaseDescriptorPinTests(unittest.TestCase):
    def test_the_prefix_constant_is_byte_equal_across_the_package(self):
        """This module duplicates the constant BY VALUE, as its siblings do and document
        (external_write cannot import the registry). A pin is what keeps four copies honest."""
        self.assertEqual(chealth.BASE_DESCRIPTOR_ID_PREFIX,
                         _ceremony.BASE_DESCRIPTOR_ID_PREFIX)
        self.assertEqual(chealth.BASE_DESCRIPTOR_ID_PREFIX,
                         _registration.BASE_DESCRIPTOR_ID_PREFIX)
        self.assertEqual(chealth.BASE_DESCRIPTOR_ID_PREFIX, "__builtin__:")


class FreshProjectIsNotRedForLifeTests(unittest.TestCase):
    def test_KEYSTONE_a_project_holding_only_base_sentinels_is_not_red(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, _SENTINELS)
            out = chealth.overall_status(root)
            self.assertEqual(out["red_capabilities"], [],
                             "base sentinels must not be reported as red capabilities")
            self.assertNotEqual(out["overall"], "red",
                                "a fresh project with no capabilities is not in a red state")
            self.assertTrue(out["normal_status_allowed"])

    def test_a_REAL_declared_capability_with_no_source_file_is_STILL_red(self):
        """The exemption must be narrow. This is the control that proves it did not widen."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, _SENTINELS + ["inbox_management"])
            out = chealth.overall_status(root)
            self.assertIn("inbox_management", out["red_capabilities"])
            self.assertEqual(out["overall"], "red")

    def test_sentinels_are_absent_from_every_operator_facing_capability_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, _SENTINELS + ["inbox_management"])
            out = chealth.overall_status(root)
            for key in ("red_capabilities", "paused_capabilities"):
                for sentinel in _SENTINELS:
                    self.assertNotIn(sentinel, out.get(key, []),
                                     f"{sentinel} leaked into {key}")


if __name__ == "__main__":
    unittest.main()
