"""The project-scoped lifecycle lock: one lock covering the four stores a lifecycle change
touches, so two processes cannot each act on a snapshot the other has already invalidated.

WHY THIS EXISTS, as a reproduced failure rather than a hypothesis. The reconciler reads
``descriptor.accepted`` and the migration queue, then performs destructive actions with no lock
covering either source record. A revocation running concurrently writes ``accepted: false`` and
queues a re-trial; the first process then continues down its stale accepted branch and clears the
marker, resolves the ledger hold and closes the brand-new queue entry. **Authorization ends up
revoked with its cause and both hold projections gone**, and no later reconcile can rebuild the
hold because no open cause survives. The append-only ledger records the hold being opened and
then resolved, which is how the destruction is visible at all.

IT IS A LOCK. IT IS NOT A TRANSACTION, and the distinction is load-bearing rather than pedantic:
``flock`` provides process serialization, not crash-atomicity across several files. Four writes
that each succeed under one held lock are still four writes, and a crash between them leaves
partial state with no concurrent writer involved at all. Earning the word "transaction" needs a
durable commit record, which this module deliberately does not provide and does not claim. The
word is avoided throughout on purpose.

FOUR PROPERTIES, each chosen against a specific alternative that was considered and rejected:

* **Shared and exclusive modes.** Reconciliation runs on EVERY status read, so an unconditional
  exclusive lock there would serialize every status read in the project. Readers take shared;
  only a mutation takes exclusive.

* **THERE IS NO UPGRADE FROM SHARED TO EXCLUSIVE.** Not "discouraged" -- absent. No function here
  takes a held shared lock to exclusive, because an in-place upgrade is a lost-wakeup hazard and
  because the caller that upgrades is exactly the caller that believes its pre-upgrade read is
  still valid. A mutation must RELEASE, acquire exclusive, and **RE-READ AND RECOMPUTE**. The
  re-read is the point; the lock alone fixes nothing if the decision predates it.

* **Bounded, non-blocking acquisition.** POSIX ``flock`` has no timeout, so bounding it means
  ``LOCK_NB`` in a deadline loop. A blocking acquisition on the read path turns a busy project
  into a hung status read, and a status read that hangs is indistinguishable to an operator from
  a broken project.

* **NO STALE-BREAKING BY AGE, and this one is deliberately UNLIKE the toolkit's own upgrade
  lock.** That lock is a presence-based lockfile that must survive ``os.execv``, so it cannot use
  ``flock`` and therefore has to break a lock older than a threshold or a crashed holder would
  block forever. A ``flock`` is released by the kernel when its holder dies, so no staleness
  sweep is needed here -- and breaking a lock by age at a safety boundary is a fail-open. A later
  reader tempted to harmonize the two mechanisms should read this paragraph first.

WHAT A LOCKED REGION MAY NOT DO. Rather than declare a global rank over the other locks in this
package -- an ordering nothing enforces and every future lock invalidates -- the rule is a
PROHIBITION, which removes the deadlock topology instead of managing it. Inside a region holding
this lock, do not: execute a trial; invoke the write gate; perform an external write; acquire the
trial journal's, the suppressed-invocation record's or the blast-radius ledger's lock; or acquire
the toolkit's upgrade lock. The hold ledger's own lock MAY be taken, nested.

**The hold ledger keeps its own lock and is never subsumed.** An older copy of that module takes
only the ledger's lock; if newer writers stopped taking it, old and new ledger writers would
become completely unserialized against each other. That holds for as long as any old copy remains
runnable, which is indefinitely.

WHAT THIS DOES NOT SOLVE, stated here so no caller has to infer it:

* **An older copy of this package does not take this lock at all.** Partial adoption is
  nonetheless safe to deploy -- but ONLY because nothing here treats the lock as universal
  participation. No caller may use it to license a destructive reconciliation or to treat one
  store as authoritative over another.
* **It serializes PROCESSES, not threads.** ``flock`` is held per open file description, so two
  threads in one process share whatever this module holds. That is correct exclusion against
  other processes and is NOT mutual exclusion between those threads.
* **A crash inside a held region still leaves partial state.** See the second paragraph.

Stdlib-only, like every module in this package. The lock file lives inside the OPERATOR's
project, which is what lets it serialize the two independently-versioned code copies -- the
toolkit runs its own copy of these modules against the operator's directory, so a lock on disk
there is the only thing that can order them.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, Optional, Tuple

try:  # pragma: no cover - platform capability probe
    import fcntl as _fcntl
except Exception:  # pragma: no cover - non-POSIX
    _fcntl = None  # type: ignore[assignment]

#: Sibling of the hold ledger's own lock, in the operator's project.
LOCK_REL = "security/.capability_lifecycle.lock"

#: Read-path default. Short: a status read that cannot get a shared lock reports without
#: reconciling rather than waiting, so a long timeout here buys nothing and costs responsiveness.
DEFAULT_SHARED_TIMEOUT_S = 5.0

#: Mutation-path default. Longer than the read path because a refused mutation is work the
#: operator has to redo, while a slow one is merely slow.
DEFAULT_EXCLUSIVE_TIMEOUT_S = 10.0

_POLL_INITIAL_S = 0.01
_POLL_MAX_S = 0.1

MODE_SHARED = "shared"
MODE_EXCLUSIVE = "exclusive"


class LifecycleLockError(Exception):
    """Base for every refusal here. Nothing was written when one of these is raised."""

    #: Plain-language, no jargon and no traceback -- surfaced to an operator as-is.
    operator_message = ""


class LifecycleBusy(LifecycleLockError):
    """Another process is changing this project's capability state right now, and the wait
    expired. FAIL-CLOSED: nothing was written, and retrying is safe."""


class LifecycleIndeterminate(LifecycleLockError):
    """Whether it is safe to change this project's capability state could not be established --
    POSIX locking is unavailable, or the lock file's directory cannot be used. FAIL-CLOSED:
    nothing was written.

    Deliberately DISTINCT from ``LifecycleBusy``. "Someone else is working, try again" and "this
    check could not run at all" are different facts with different repairs, and collapsing them
    into one status is how an unrunnable safety check comes to read as ordinary contention.
    """


def lock_path(project_root) -> Path:
    """The lock file for this project. Never creates anything."""
    return Path(project_root).resolve() / LOCK_REL


# ---------------------------------------------------------------------------
# Same-process re-entrancy.
#
# ``flock`` is held per OPEN FILE DESCRIPTION, so a second ``open()`` in the same process is a
# different description and ``LOCK_EX | LOCK_NB`` against it FAILS -- the process would refuse
# itself. That is not theoretical here: the reconciler is public and reached from several call
# sites, at least one of which (the revocation path) already calls it from inside its own
# lifecycle work, and the toolkit's upgrade flow reaches it too. Without re-entrancy the first
# nested acquisition is an immediate self-inflicted refusal, i.e. a brick.
#
# So the depth is tracked, keyed on the resolved lock path, and the REAL lock is taken once at
# depth 0 and released once at depth 0. The bookkeeping is process-local and says nothing
# whatsoever about other processes -- it is not a substitute for the lock and is never consulted
# to decide whether a change is safe.
#
# THE ONE TRANSITION THIS BOOKKEEPING REFUSES is shared -> exclusive, which is the upgrade the
# module docstring says does not exist. Refusing it here is what makes that absence enforced
# rather than merely undocumented: a caller that reaches for it gets a named error telling it to
# release and re-read, not a silently weaker guarantee.
# ---------------------------------------------------------------------------

_bookkeeping_guard = threading.RLock()
#: resolved lock path -> (mode, depth, open handle)
_held: Dict[str, Tuple[str, int, object]] = {}


def held_mode(project_root) -> Optional[str]:
    """The mode this PROCESS currently holds for this project, or ``None``.

    For assertions and for callers that must not re-enter. It is process-local state and is
    NEVER evidence that a change is safe -- another process may hold nothing and still be
    mid-change if it predates this lock.
    """
    with _bookkeeping_guard:
        entry = _held.get(str(lock_path(project_root)))
        return entry[0] if entry else None


def _open_handle(path: Path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LifecycleIndeterminate(
            "Could not prepare the file used to coordinate changes to this project's "
            f"capability state ({path.parent}): {exc}. Nothing was changed."
        ) from exc
    try:
        # Opened for append rather than "w": there is no reason to truncate a file whose contents
        # nothing reads, and truncation is a gratuitous write to a path other processes hold open.
        return open(str(path), "a", encoding="utf-8")
    except OSError as exc:
        raise LifecycleIndeterminate(
            "Could not open the file used to coordinate changes to this project's capability "
            f"state ({path}): {exc}. Nothing was changed."
        ) from exc


def _acquire_bounded(handle, flag: int, timeout_s: float, mode: str) -> None:
    """``LOCK_NB`` in a deadline loop, because POSIX ``flock`` has no timeout.

    Raises ``LifecycleBusy`` when the deadline passes. Any other ``OSError`` is
    ``LifecycleIndeterminate``: a filesystem that cannot support the lock is not the same fact as
    a peer holding it, and reporting it as contention would tell the operator to retry something
    that will never succeed.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    wait = _POLL_INITIAL_S
    while True:
        try:
            _fcntl.flock(handle.fileno(), flag | _fcntl.LOCK_NB)
            return
        except BlockingIOError:
            pass
        except OSError as exc:
            raise LifecycleIndeterminate(
                "This project's capability state could not be locked for a safe update "
                f"({exc}). Nothing was changed."
            ) from exc
        if time.monotonic() >= deadline:
            raise LifecycleBusy(
                "Another process is changing this project's capability state right now, so "
                f"this {mode} access was not granted. Nothing was changed -- try again in a "
                "moment."
            )
        time.sleep(wait)
        wait = min(_POLL_MAX_S, wait * 2)


@contextmanager
def _region(project_root, mode: str, timeout_s: float) -> Iterator[None]:
    if _fcntl is None:
        raise LifecycleIndeterminate(
            "This project's capability state cannot be safely updated on this platform: the "
            "operating system does not provide the file locking required to stop two processes "
            "changing it at once. Nothing was changed."
        )

    path = lock_path(project_root)
    key = str(path)

    with _bookkeeping_guard:
        entry = _held.get(key)
        if entry is not None:
            current_mode, depth, handle = entry
            if current_mode == MODE_SHARED and mode == MODE_EXCLUSIVE:
                raise LifecycleIndeterminate(
                    "A read-only check of this project's capability state tried to turn itself "
                    "into a change while still holding its read. That is not allowed: the read "
                    "has to finish first, and the change has to look at the state again "
                    "afterwards. Nothing was changed."
                )
            _held[key] = (current_mode, depth + 1, handle)

    if entry is None:
        handle = _open_handle(path)
        flag = _fcntl.LOCK_SH if mode == MODE_SHARED else _fcntl.LOCK_EX
        try:
            _acquire_bounded(handle, flag, timeout_s, mode)
        except Exception:
            try:
                handle.close()
            except Exception:
                pass
            raise
        with _bookkeeping_guard:
            _held[key] = (mode, 1, handle)

    # ONE exit path for every nesting level, and the DEPTH is what decides whether the real lock
    # is dropped. An earlier version released on the outermost ``with`` unconditionally and kept
    # a depth field nobody read -- which a mutation battery caught by leaving the decrement out
    # and killing nothing. Dead state that LOOKS load-bearing is worse than no state: the next
    # reader assumes the release is depth-gated when it is not. Decrement-and-release-at-zero
    # makes the counter mean something and is correct for any exit ordering, not only for
    # lexically nested ``with`` blocks.
    try:
        yield
    finally:
        to_release = None
        with _bookkeeping_guard:
            current_mode, depth, handle = _held[key]
            depth -= 1
            if depth > 0:
                _held[key] = (current_mode, depth, handle)
            else:
                _held.pop(key, None)
                to_release = handle
        if to_release is not None:
            try:
                _fcntl.flock(to_release.fileno(), _fcntl.LOCK_UN)
            finally:
                try:
                    to_release.close()
                except Exception:
                    pass


@contextmanager
def shared(project_root, *, timeout_s: float = DEFAULT_SHARED_TIMEOUT_S) -> Iterator[None]:
    """Hold this project's capability state stable for READING.

    Several readers may hold it at once; a mutation cannot start while any reader holds it.
    Raises ``LifecycleBusy`` / ``LifecycleIndeterminate`` -- a caller on a status path should
    catch them and report WITHOUT reconciling, rather than refusing to report at all. A status
    read that fails because someone else is working is a worse outcome than a status read that
    says it could not self-heal this time.
    """
    with _region(project_root, MODE_SHARED, timeout_s):
        yield


@contextmanager
def exclusive(project_root, *, timeout_s: float = DEFAULT_EXCLUSIVE_TIMEOUT_S) -> Iterator[None]:
    """Hold this project's capability state stable for CHANGING it.

    **RE-READ EVERY SOURCE RECORD INSIDE THIS REGION.** A decision computed before the region was
    entered is exactly the stale snapshot this lock exists to stop being acted on, and holding a
    lock around a stale decision fixes nothing.

    Cannot be entered from inside a held shared region -- release it and re-read instead. See the
    re-entrancy note above for why that one transition is refused while every other nesting is
    permitted.
    """
    with _region(project_root, MODE_EXCLUSIVE, timeout_s):
        yield
