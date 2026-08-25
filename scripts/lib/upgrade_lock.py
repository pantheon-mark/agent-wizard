"""Interprocess upgrade lock (F-G): serialize the A+ upgrade transaction for one operator system.

The upgrade is a multi-step disk transaction (self-update -> os.execv -> apply). Holding this lock
across a phase prevents a concurrent upgrade of the SAME operator system from interleaving (one
process verifying while another mutates).

★ THE AUTHORITY IS THE KERNEL, NOT THE FILE'S CONTENTS. Exclusion is an ``fcntl.flock`` on an open
file description. A process that dies -- crash, SIGKILL, power loss -- has its lock released by the
operating system immediately, with no cleanup and no cooperation.

WHY THIS REPLACED A PRESENCE-FILE-PLUS-STALENESS DESIGN, and the reason is a measurement rather
than a preference. The previous implementation created the lockfile with ``O_CREAT|O_EXCL`` and, if
that failed, broke any lock whose recorded ``acquired_at`` was older than a threshold. Two defects
followed and both are now pinned by tests in ``test_upgrade_lock_concurrency.py``:

* **A LIVE holder was robbed by a timestamp.** Two processes both observing one stale lock each
  unlinked and re-created it, so BOTH held. The ``O_EXCL`` create is atomic; the unlink-then-create
  PAIR is not, and nothing re-checked staleness after the unlink. A long upgrade is exactly a live
  holder with an old record.
* **A DEAD holder blocked the next upgrade for the full threshold** -- thirty minutes by default --
  because a file survives the process that made it. The heuristic that caused the first defect was
  a strictly worse version of what the kernel does for free.

Release was also **unowned**: the old ``finally`` unlinked whatever file sat at the path, with no
ownership check, on every path. The record carried a ``pid`` that was written and never read back.

★ AND THE PREVIOUS DESIGN'S OWN STATED REASON WAS FALSE. Its docstring said a presence file was
required "because it SURVIVES os.execv ... so the re-exec'd apply still sees the lock the pre-exec
self-update took." The upgrade path does not do that: phase 1 acquires, RELEASES, and only then
re-execs, and phase 2 acquires its own lock. There is no lock at the moment of exec. So ``flock``
was excluded for a property nothing used, and the staleness heuristic -- with its race -- was the
price paid for it. Measured, not inferred, before this module was changed.

WHY THE LOCKFILE IS STILL UNLINKED ON RELEASE, unlike this project's other flock-based lock
(``lifecycle_lock``, which deliberately keeps a persistent sentinel). A persistent file under
``.wizard/`` is POSITIVELY CLASSIFIED AS COMMITTABLE by the emitted commit-hygiene hook, and a
TRACKED lockfile is a lock-steal vector: ``git checkout`` replaces files by rename, so a holder
would hold a flock on a deleted inode while a new acquirer locks the replacement, and both would
believe they hold it. Existing operator projects run the ALREADY-DEPLOYED hook and cannot receive a
new ignore rule except through the very upgrade this lock guards -- so a persistent sentinel here
would be either committed (unsafe) or surfaced for an operator decision on every upgrade (noise),
with no way to fix it for the current population. Unlinking keeps every existing path and
classification exactly as it is.

★ AND THAT IS A NARROWING, NOT AN ELIMINATION -- stated because the paragraph above would otherwise
imply more than it earns. The lockfile is absent BETWEEN upgrades and PRESENT for the whole duration
of an apply, because phase 2 holds it. Measured by running the deployed commit-hygiene hook's own
predicate: `_is_safe_to_commit(".wizard/upgrade.lock")` is **True**, and there is no naming escape --
that hook has no `*.lock` glob, so anything under `.wizard/` is positively committable whatever it is
called. (One character decides it elsewhere: a `...jsonl` path returns False and the same path as
`...json` returns True.) So a session event firing mid-apply can still commit this file, and a
later `git checkout` replacing it while another apply holds the flock is still a steal. The
conjunction is narrow and it is not zero.

THE STEAL WINDOW THAT UNLINKING WOULD OTHERWISE OPEN IS CLOSED BY INODE REVALIDATION, not by hope:
``open()`` and ``flock()`` are two syscalls, so the file can be replaced between them. After
acquiring, the inode behind the open handle is compared with the inode now at the path; a mismatch
means the file was replaced and the lock is on an orphan, so it is refused. The same comparison runs
before the unlink, so release can never delete a file this process does not hold.

Stdlib-only. `fcntl` is POSIX; a platform without it CANNOT be locked and therefore REFUSES rather
than proceeding unserialized -- "nothing may pass by default" applied to exclusion itself.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

try:  # pragma: no cover - platform-dependent
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None  # type: ignore[assignment]

UPGRADE_LOCK_REL = ".wizard/upgrade.lock"


class UpgradeLockBusy(Exception):
    """Raised when another upgrade of this operator system is holding the lock right now.

    A PEER IS ALIVE. Retrying later is the correct response, and the operator can be told to try
    again in a moment."""


class UpgradeLockUnavailable(Exception):
    """Raised when exclusivity could not be ESTABLISHED at all -- no ``fcntl`` on this platform, a
    filesystem that cannot support the lock, an unopenable directory, or a lockfile replaced
    underneath the acquisition.

    ★ THESE MESSAGES STATE WHAT THE LOCK COULD NOT DO AND NOT WHAT IT MEANS FOR THE PROJECT. They
    used to end "Nothing was changed." -- dropped, for two reasons. **A lock cannot know what its
    caller did**, so that was a claim outside its knowledge; and the CLI now renders these inside a
    sentence that already says it, so the operator read it twice, once in capitals and once not.
    Caught by rendering the message and looking at it, which no assertion in the battery could do.

    DELIBERATELY NOT a subclass of ``UpgradeLockBusy``, and the distinction is operational rather
    than tidy: "a peer holds it" tells the operator to retry, while "this cannot be locked" tells
    them retrying will never succeed. Collapsing them would send an operator to retry something
    that cannot work. Both refuse; only one is worth waiting on."""


def _same_inode(fd: int, path: Path) -> bool:
    """Is the file behind ``fd`` still the file at ``path``?

    ``open()`` then ``flock()`` is two syscalls, so an external actor (a ``git checkout``, an
    operator's ``rm``) can replace the path in between. A lock held on a replaced -- possibly
    already-unlinked -- inode excludes nobody, so acquiring one must REFUSE rather than report
    success. Missing path counts as a mismatch: it is certainly not the same file."""
    try:
        a = os.fstat(fd)
        b = os.stat(str(path))
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


@contextmanager
def upgrade_lock(operator_project_dir: Path) -> Iterator[Path]:
    """Hold this operator project's upgrade lock for the duration of the ``with`` block.

    Raises ``UpgradeLockBusy`` when a live peer holds it, ``UpgradeLockUnavailable`` when
    exclusivity could not be established. Releases on exit, including when the body raises, and
    including when the process dies without running any Python at all."""
    if _fcntl is None:
        raise UpgradeLockUnavailable(
            "this platform does not provide the file locking needed to stop two upgrades of the "
            "same system running at once, so the upgrade was not started"
        )

    lock_path = Path(operator_project_dir) / UPGRADE_LOCK_REL
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        # Append mode: never truncate a path another process may hold open. Nothing reads the
        # contents for a decision -- the record below is diagnostic only.
        fd = os.open(str(lock_path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)
    except OSError as exc:
        raise UpgradeLockUnavailable(
            f"the upgrade lock file could not be opened ({lock_path}): {exc}"
        ) from exc

    try:
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpgradeLockBusy(
                f"another upgrade of this system is already in progress (lock: {lock_path})"
            ) from None
        except OSError as exc:
            raise UpgradeLockUnavailable(
                f"the upgrade lock could not be taken ({lock_path}): {exc}"
            ) from exc

        if not _same_inode(fd, lock_path):
            raise UpgradeLockUnavailable(
                f"the upgrade lock file was replaced while it was being taken ({lock_path}), so "
                "exclusivity could not be established"
            )

        # Diagnostic only. Written AFTER exclusivity is established, and never read back for any
        # decision -- a previous design decided from this content and that is the defect this
        # module was rewritten to remove.
        try:
            os.write(fd, (json.dumps({"pid": os.getpid(), "acquired_at": time.time()}) + "\n")
                     .encode("utf-8"))
        except OSError:
            pass

        try:
            yield lock_path
        finally:
            # Only unlink what we still hold. If the path no longer resolves to our inode, someone
            # replaced it; deleting it would remove a file we do not own.
            if _same_inode(fd, lock_path):
                try:
                    os.unlink(str(lock_path))
                except OSError:
                    pass
    finally:
        os.close(fd)  # releases the flock
