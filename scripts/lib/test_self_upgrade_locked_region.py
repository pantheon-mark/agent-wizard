"""The emit-or-skip decision, the resolution write and the phase selection must be ONE locked region.

WHY THIS IS AN INVARIANT AND NOT A STYLE POINT. `run_self_upgrade` decides whether to emit a
resolution by reading whether one already exists, then writes it, then re-reads it, then selects a
phase. Today the lock is taken INSIDE the last of those steps, so the first three run unserialized:
two invocations for the same target can both decide to emit, and one can load the other's contract.

WHAT THIS PINS, behaviourally rather than structurally: while another process holds this project's
upgrade lock, an invocation must REFUSE WITHOUT HAVING WRITTEN A RESOLUTION. The refusal alone is
not enough -- the old code refused too, after the write.

The holder is imported rather than re-spelled: one definition of "a real second process holding the
real lock" is the same single-source rule that applies to production code.
"""

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))          # lib/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # scripts/

from test_upgrade_lock_concurrency import _Holder  # noqa: E402
from test_wizard_self_upgrade_cli import _call  # noqa: E402
from test_self_update_resolution import ApplyWithResolutionBase  # noqa: E402
from update_resolution import UPDATE_RESOLUTION_REL  # noqa: E402
# Same module name the acquirers use -- see test_upgrade_lock_one_identity.py for why the
# spelling is load-bearing rather than cosmetic.
from upgrade_lock import UpgradeLockBusy  # noqa: E402


class TheDecisionAndTheWriteAreInsideTheLock(ApplyWithResolutionBase):

    def test_a_concurrent_holder_prevents_a_resolution_from_being_written(self):
        """The load-bearing invariant. A refusal that arrives AFTER the write has already let two
        invocations disagree about which contract is on disk."""
        holder = _Holder(self.operator)
        try:
            holder.wait_until_held()
            with self.assertRaises(UpgradeLockBusy):
                _call(self)
            self.assertFalse(
                (self.operator / UPDATE_RESOLUTION_REL).exists(),
                "a resolution was written while another process held the upgrade lock -- the "
                "emit-or-skip decision and the write are outside the locked region")
        finally:
            holder.cleanup()

    def test_probe_control_the_same_call_SUCCEEDS_with_no_holder(self):
        """POSITIVE CONTROL. Without it the test above would pass for any reason that makes `_call`
        fail early -- a broken harness, a missing path, a refused fetch -- and the absence of a
        resolution would prove nothing about locking.

        ★ IT ALSO ASSERTS THE PHASE CALL RAN, and that clause was added because a mutation
        SURVIVED without it. Making the locked region return an exit code on success instead of
        None short-circuits `run_self_upgrade` before the phase call -- reporting success having
        done nothing -- and `rc == 0` plus "a resolution exists" are both TRUE of that mutant.
        A control that only checks the happy-path return value passes for the wrong reason."""
        execs = []
        rc = _call(self, exec_fn=lambda exe, argv: execs.append(argv))
        self.assertEqual(rc, 0, "the unheld path must still complete")
        self.assertTrue((self.operator / UPDATE_RESOLUTION_REL).exists(),
                        "probe check: the unheld path DOES write a resolution")
        self.assertEqual(len(execs), 1,
                         "the phase call must actually RUN -- a helper that short-circuits before "
                         "it still returns 0 and still leaves a resolution on disk")


if __name__ == "__main__":
    unittest.main()
