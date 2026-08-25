"""Tests for the interprocess upgrade lock (F-G TOCTOU protection).

The A+ upgrade is a multi-step disk transaction (self-update -> os.execv -> apply). An
interprocess lock held across a phase prevents a concurrent upgrade of the SAME operator system
from interleaving (verify in one, mutate in another).

★ TWO TESTS IN THIS FILE WERE RETARGETED, NOT WEAKENED, when the lock stopped deciding from the
lockfile's CONTENTS and started holding an ``fcntl.flock``. They were named
``test_stale_lock_is_broken`` and ``test_fresh_lock_not_broken`` and they injected a clock.

``test_stale_lock_is_broken`` asserted that a lock whose record looked old could be taken while
its holder still held it. **That behaviour was the defect** -- it is how two upgrades came to
mutate one project at once -- so it is not re-expressed here in a passing form. What replaced it is
the property that makes it impossible: **exclusion does not read the file.** A crashed holder no
longer needs a staleness sweep because the kernel releases the lock when the process dies, which
``test_upgrade_lock_concurrency.py`` pins with a real SIGKILL.

``test_fresh_lock_not_broken`` is now covered by ``test_concurrent_acquire_is_busy``, so its NAME
was reused for a distinction that had no test: ``UpgradeLockUnavailable`` is not
``UpgradeLockBusy``. One says retry, the other says retrying cannot help.

The clock seam is gone because nothing decides from a clock. It was never passed in production --
``run_upgrade``'s ``lock_kwargs`` is declared, defaulted to ``None``, and supplied by no caller.
"""

import os
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from upgrade_lock import (  # noqa: E402
    upgrade_lock, UpgradeLockBusy, UpgradeLockUnavailable, UPGRADE_LOCK_REL, _same_inode,
)


class UpgradeLockTest(unittest.TestCase):
    def test_acquire_and_release(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            lock_path = proj / UPGRADE_LOCK_REL
            with upgrade_lock(proj):
                self.assertTrue(lock_path.is_file(), "lock file present while held")
            self.assertFalse(lock_path.exists(), "lock file removed on release")

    def test_concurrent_acquire_is_busy(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            with upgrade_lock(proj):
                with self.assertRaises(UpgradeLockBusy):
                    with upgrade_lock(proj):
                        pass

    def test_released_lock_can_be_reacquired(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            with upgrade_lock(proj):
                pass
            with upgrade_lock(proj):  # must not raise
                pass

    def test_exclusion_does_not_read_the_lock_file(self):
        """RETARGETED from `test_stale_lock_is_broken`. That test asserted a held lock could be
        taken away because its record looked old, which was the defect. The replacement asserts
        the property that makes the defect impossible: the contents are diagnostic, and NO value
        written into them can grant an acquisition."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            with upgrade_lock(proj):
                lock_path = proj / UPGRADE_LOCK_REL
                for hostile in ('{"pid": 1, "acquired_at": 0}\n',      # ancient
                                '{"pid": 999999, "acquired_at": 0}\n',  # ancient + dead-looking
                                'not json at all\n',                    # unparseable
                                ''):                                    # empty
                    lock_path.write_text(hostile, encoding="utf-8")
                    with self.assertRaises(UpgradeLockBusy,
                                           msg=f"acquisition granted after writing {hostile!r}"):
                        with upgrade_lock(proj):
                            pass

    def test_unavailable_is_not_busy(self):
        """RETARGETED from `test_fresh_lock_not_broken` (now covered by
        `test_concurrent_acquire_is_busy`). The distinction is operational: BUSY means a peer is
        alive and retrying is right; UNAVAILABLE means exclusivity could not be established and
        retrying cannot help. Collapsing them would send an operator to retry the impossible."""
        self.assertFalse(issubclass(UpgradeLockUnavailable, UpgradeLockBusy))
        self.assertFalse(issubclass(UpgradeLockBusy, UpgradeLockUnavailable))

    def test_an_unopenable_lock_path_is_UNAVAILABLE_not_busy(self):
        """A directory where the lock file belongs cannot be opened as a file. That is a failure
        to ESTABLISH exclusivity, never a peer holding it."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / UPGRADE_LOCK_REL).parent.mkdir(parents=True, exist_ok=True)
            (proj / UPGRADE_LOCK_REL).mkdir()  # a DIRECTORY at the lock's path
            with self.assertRaises(UpgradeLockUnavailable):
                with upgrade_lock(proj):
                    pass

    def test_same_inode_distinguishes_a_replaced_file(self):
        """The helper both revalidation call sites depend on, tested directly with a POSITIVE
        CONTROL -- a predicate that always answered False would make the acquire-side refusal fire
        constantly and the release-side unlink never happen, and both would look like caution."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "f"
            path.write_text("a", encoding="utf-8")
            fd = os.open(str(path), os.O_RDONLY)
            try:
                self.assertTrue(_same_inode(fd, path),
                                "POSITIVE CONTROL: an untouched file must compare equal")
                os.unlink(str(path))
                path.write_text("b", encoding="utf-8")  # same path, NEW inode
                self.assertFalse(_same_inode(fd, path), "a replaced file must not compare equal")
                os.unlink(str(path))
                self.assertFalse(_same_inode(fd, path), "a missing path is not the same file")
            finally:
                os.close(fd)

    def test_release_does_not_delete_a_lock_file_it_no_longer_holds(self):
        """The git-checkout scenario, with no patching. An external actor replaces the lock file
        while it is held; the holder's release must not delete the replacement, because the flock
        it holds is on an orphaned inode and the new file may be someone else's lock."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            lock_path = proj / UPGRADE_LOCK_REL
            with upgrade_lock(proj):
                self.assertTrue(lock_path.exists(), "probe check: held")
                os.unlink(str(lock_path))
                lock_path.write_text("someone else's lock\n", encoding="utf-8")
            self.assertTrue(lock_path.exists(),
                            "release deleted a lock file this process did not hold")
            self.assertEqual(lock_path.read_text(encoding="utf-8"), "someone else's lock\n",
                             "the replacement's contents must be untouched")

    def test_a_lock_file_replaced_during_acquisition_is_UNAVAILABLE(self):
        """Pins the WIRING of the acquire-side revalidation: that its refusal is reached and is
        UNAVAILABLE rather than BUSY. The helper's own correctness is pinned separately above --
        stated because this test patches the predicate and therefore cannot establish it."""
        import upgrade_lock as ul
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            original = ul._same_inode
            ul._same_inode = lambda fd, path: False
            try:
                with self.assertRaises(UpgradeLockUnavailable):
                    with upgrade_lock(proj):
                        pass
            finally:
                ul._same_inode = original
            self.assertIs(ul._same_inode, original, "the patch must be reverted")

    def test_lock_release_even_on_exception(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            with self.assertRaises(ValueError):
                with upgrade_lock(proj):
                    raise ValueError("boom")
            self.assertFalse((proj / UPGRADE_LOCK_REL).exists(),
                             "lock must release even when the body raises")


if __name__ == "__main__":
    unittest.main()
