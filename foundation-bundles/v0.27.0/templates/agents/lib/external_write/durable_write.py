"""ONE durable file replacement, so a durability contract is not spelled five times.

What this is
------------
A file is replaced durably by exactly one sequence: write the bytes to a temporary file in
the SAME directory, flush them, ``fsync`` the FILE, ``os.replace`` onto the target, then
``fsync`` the PARENT DIRECTORY. The last step is the one that is easy to omit and the one
that matters for a rename: ``os.fsync`` on the file makes the BYTES durable, while the rename
that publishes them is a directory-entry change needing its own flush. Without it a committed
write can vanish across a crash while its temporary file is already gone -- a state transition
with nothing on disk recording it.

Why it exists, measured rather than asserted
--------------------------------------------
Measured 2026-08-23 with ``ast`` over every non-test, non-bundle ``.py`` under ``wizard/``,
grouping by enclosing function, with the call's receiver narrowed to ``os`` -- an earlier
attempt matched ``str.replace`` too and returned 50, so the receiver is load-bearing:
**21** functions publish a file with ``os.replace``/``os.rename``. **5** perform the full
sequence above; the other **16** commit a rename they never flush. And those 5 were 5 DISTINCT
implementations -- no two shared an AST shape -- of one contract, which is the "exactly one
implementation of any decision" rule broken 5 ways for a property that is safety-relevant.
Re-derive rather than trusting this paragraph; a count in prose is stale the moment a writer
is added.

The spread between them is behavioural, not cosmetic. The strongest names its temporary file
with ``tempfile.mkstemp``, so two writers to one directory cannot collide, and removes that
temporary file if anything raises. The weakest derives the temporary name from the target's
own name, so two concurrent writers DO collide, and leaves the temporary behind on failure.
This module carries the strongest form and takes the only thing that legitimately varied --
the temporary-file prefix -- as an argument.

What it deliberately does NOT do
---------------------------------
It does not serialize. Callers hand it text, because each caller's serializer is its own
contract -- one of them is a strict key-sorted, ASCII-escaped, ``allow_nan=False`` form whose
strictness is load-bearing, and swallowing that into a shared writer would make one function
own two decisions.

It does not lock. Atomic replacement is not compare-and-swap: a caller that needs its read
and its write to be one transaction takes its own exclusive lock around this call, and the
callers that do say so at their own call sites.

It does not decide anything. There is no branch here that a caller could be surprised by.

SCOPE, STATED SO THE REMAINDER IS NOT MISTAKEN FOR COVERAGE
------------------------------------------------------------
The three fully-durable writers in THIS package now delegate here. **TWO further fully-durable
implementations remain in the toolkit tree, and SIXTEEN writers across both trees still commit
a rename they never flush.** They are not migrated by this change and this module does not
imply they were. A cross-tree copy of this core with no toolkit consumer would be a mechanism
nobody calls, which this project does not build; the toolkit copy belongs with the first
toolkit caller that needs it.

Stdlib only.
"""

# SHARED CORE
import os
import tempfile
from pathlib import Path
from typing import Union

__all__ = ["durable_replace"]


def durable_replace(path: Union[str, "Path"], text: str, *, tmp_prefix: str) -> None:
    """Replace ``path`` with ``text`` durably. Raises whatever the filesystem raises.

    ``tmp_prefix`` names the temporary file so a stray one is traceable to the writer that
    left it. It is required rather than defaulted: a shared default would put every writer's
    debris under one name, which is the opposite of why the prefix exists.

    The temporary file is created with ``mkstemp`` in the TARGET'S OWN DIRECTORY -- same
    directory so ``os.replace`` is a rename rather than a cross-device copy, and ``mkstemp``
    so two writers publishing to one directory cannot choose the same temporary name.

    On ANY exception the temporary file is removed and the exception propagates. A failure to
    remove it is swallowed deliberately: the caller's error is the one worth raising, and a
    leftover temporary is untidy rather than unsafe.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=tmp_prefix, suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(target))
        dir_fd = os.open(str(target.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
# END SHARED CORE
