"""Concurrency invariants for the upgrade lock, asserted across REAL processes.

WHY A SEPARATE FILE. `test_upgrade_lock.py` exercises the contract inside one process with an
injected clock. Neither of the two properties below can be observed that way: one needs a peer
that is genuinely alive, the other needs a peer that is genuinely dead. A same-process test with
a fake clock cannot distinguish "the holder is running" from "the holder crashed", which is the
exact distinction the lock exists to make.

WHAT THESE PIN, stated as invariants rather than as implementation:

1. A live holder's lock is NOT taken away because the record on disk looks old. The decision must
   not be a function of file CONTENT, because content is not evidence about whether a process is
   running.
2. A dead holder's lock IS immediately available. A crashed upgrade must not block the next one.

Together they say the lock's authority comes from the operating system's knowledge of which
processes are alive, not from a timestamp a holder wrote before it died.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from upgrade_lock import upgrade_lock, UpgradeLockBusy, UPGRADE_LOCK_REL  # noqa: E402

_LIB = str(Path(__file__).resolve().parent)

# A child that acquires the lock, announces it, and then holds until told to stop (or is killed).
_HOLDER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, {lib!r})
from upgrade_lock import upgrade_lock
proj = Path({proj!r})
ready = Path({ready!r})
stop = Path({stop!r})
with upgrade_lock(proj):
    ready.write_text("held\n", encoding="utf-8")
    deadline = time.time() + 60
    while not stop.exists() and time.time() < deadline:
        time.sleep(0.02)
"""


class _Holder:
    """A real second process holding the real lock."""

    def __init__(self, proj: Path):
        self.proj = proj
        self.ready = proj / ".holder-ready"
        self.stop = proj / ".holder-stop"
        src = _HOLDER.format(lib=_LIB, proj=str(proj), ready=str(self.ready), stop=str(self.stop))
        self.p = subprocess.Popen([sys.executable, "-c", src],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def wait_until_held(self, timeout=20.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.ready.exists():
                return
            if self.p.poll() is not None:
                out, err = self.p.communicate()
                raise AssertionError(
                    "the holder process exited before acquiring the lock -- the probe is broken, "
                    f"not the lock. rc={self.p.returncode} stderr={err.decode(errors='replace')!r}")
            time.sleep(0.02)
        raise AssertionError("the holder process never acquired the lock within the timeout")

    def release(self) -> None:
        self.stop.write_text("x", encoding="utf-8")
        try:
            self.p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.p.kill()

    def kill_without_releasing(self) -> None:
        """SIGKILL: no cleanup, no atexit, no context-manager exit. A crashed upgrade."""
        self.p.send_signal(signal.SIGKILL)
        self.p.wait(timeout=20)

    def cleanup(self) -> None:
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait(timeout=20)


class UpgradeLockAuthorityIsTheOsNotTheFileContents(unittest.TestCase):

    def test_a_LIVE_holders_lock_is_not_stolen_because_the_record_LOOKS_old(self):
        """The load-bearing invariant. A long upgrade is a live holder whose record is genuinely
        old; stealing it lets two upgrades mutate one project at once."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            h = _Holder(proj)
            try:
                h.wait_until_held()
                lock_path = proj / UPGRADE_LOCK_REL
                self.assertTrue(lock_path.exists(), "probe check: the lock file exists while held")

                # Make the ON-DISK RECORD look ancient. The holder is still running.
                lock_path.write_text(
                    json.dumps({"pid": h.p.pid, "acquired_at": time.time() - 10_000_000}) + "\n",
                    encoding="utf-8")

                with self.assertRaises(UpgradeLockBusy):
                    with upgrade_lock(proj):
                        pass
            finally:
                h.cleanup()

    def test_a_DEAD_holders_lock_is_immediately_available(self):
        """The property the age heuristic existed to provide. It must not cost a wait."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            h = _Holder(proj)
            try:
                h.wait_until_held()
                h.kill_without_releasing()
                started = time.monotonic()
                with upgrade_lock(proj):
                    pass
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 5.0,
                                "a crashed holder's lock must be available at once, not after a "
                                f"staleness threshold (took {elapsed:.1f}s)")
            finally:
                h.cleanup()

    def test_probe_control_a_released_lock_is_reacquirable_across_processes(self):
        """POSITIVE CONTROL. If the holder never really held anything, the two tests above would
        pass vacuously -- the first because nothing was held, the second because nothing blocked."""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            h = _Holder(proj)
            try:
                h.wait_until_held()
                with self.assertRaises(UpgradeLockBusy):
                    with upgrade_lock(proj):
                        pass
                h.release()
                with upgrade_lock(proj):
                    pass
            finally:
                h.cleanup()


if __name__ == "__main__":
    unittest.main()
