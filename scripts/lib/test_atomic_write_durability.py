"""An atomic write must fsync the PARENT DIRECTORY, or the rename that commits it is not durable.

`temp file -> fsync(file) -> os.replace` makes the update ATOMIC: a reader sees the old bytes or
the new bytes, never a torn mix. It does not make it DURABLE. The rename is a directory-entry
change, and until the parent directory's own metadata is flushed the commit can be lost across a
crash while the temporary file it came from is already gone.

FOR A PAUSE MARKER THAT IS A FAIL-OPEN. The record is the artifact `write_gate` reads to refuse a
write. A marker written, reported as written, and absent after a reboot is a refusal that is not on
disk -- so the capability is live again with nothing recording that it was ever held.

WHY THIS FILE EXISTS. The EMITTED writer already does this, and its own docstring names the class:
the parent-directory fsync is *"the part the project's other atomic writers omit"*. The TOOLKIT
writer -- the one that writes pause markers during an operator's upgrade -- is one of those
omitters. **This is the second time in this unit that a fix has been found living in one of two
copies while the copy's own comment named the class it belongs to.** The first was the marker's
write ORDER. Same two modules both times.

Synthetic fixtures in a temporary directory; the durability call is observed by instrumenting the
module's own `os`, never by asserting on text. No network.
"""

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_LIB = _REPO_ROOT / "wizard" / "scripts" / "lib"
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
for _p in (str(_SCRIPTS_LIB), str(_AGENTS_LIB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import upgrade_reconcile as ur  # noqa: E402
from external_write import lifecycle_state as ls  # noqa: E402
from external_write import durable_write as dw  # noqa: E402

#: Both atomic writers of durable safety state, and the module object each lives in so its own
#: `os` can be instrumented.
#: ★ THE INSTRUMENTED MODULE AND THE CALLED FUNCTION ARE NO LONGER THE SAME MODULE for the
#: emitted entry, and that is the change rather than an accident. `lifecycle_state._atomic_write`
#: is still the function an operator's code reaches; it now DELEGATES to the one shared durable
#: replacement, so the module whose `os` performs the work -- and therefore the one worth
#: instrumenting -- is `durable_write`. Instrumenting `lifecycle_state` after that change would
#: observe nothing and read as "this writer fsyncs no directory", which is the exact false
#: negative this file exists to prevent.
_WRITERS = (
    ("upgrade_reconcile._atomic_write (TOOLKIT, still its own copy)", ur, ur._atomic_write),
    ("lifecycle_state._atomic_write -> durable_write (EMITTED, shared)", dw, ls._atomic_write),
)


class _FsyncRecorder:
    """Instruments a module's `os` so the fds it fsyncs, and the paths it opened them from, are
    both observable. Behavioural: it records what the writer DID, not what its source says."""

    def __init__(self, module):
        self.module = module
        self.opened = {}          # fd -> path opened via os.open
        self.fsynced = []         # fds passed to os.fsync, in order
        self._real_open = module.os.open
        self._real_fsync = module.os.fsync

    def __enter__(self):
        def _open(path, flags, *a, **kw):
            fd = self._real_open(path, flags, *a, **kw)
            self.opened[fd] = str(path)
            return fd

        def _fsync(fd):
            self.fsynced.append(fd)
            return self._real_fsync(fd)

        self.module.os.open = _open
        self.module.os.fsync = _fsync
        return self

    def __exit__(self, *exc):
        self.module.os.open = self._real_open
        self.module.os.fsync = self._real_fsync
        return False

    def directories_fsynced(self):
        """Paths that were both opened via os.open and then fsynced, and are directories."""
        out = []
        for fd in self.fsynced:
            p = self.opened.get(fd)
            if p and os.path.isdir(p):
                out.append(p)
        return out


class EveryAtomicWriterFsyncsTheParentDirectory(unittest.TestCase):

    def test_both_writers_fsync_the_parent_directory(self):
        """THE FINDING. One of the two commits a rename it never flushes."""
        missing = []
        for label, module, fn in _WRITERS:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "security" / "state.json"
                with _FsyncRecorder(module) as rec:
                    fn(target, '{"state": "paused"}\n')
                dirs = rec.directories_fsynced()
                if str(target.parent) not in dirs:
                    missing.append(f"{label}: fsynced dirs={dirs}")
        self.assertEqual(
            missing, [],
            "an atomic writer committed a rename without flushing the parent directory, so the "
            f"commit is not durable across a crash: {missing}")

    def test_the_recorder_really_observes_a_file_fsync(self):
        """POSITIVE CONTROL. If the instrument saw nothing at all, the assertion above would be
        reporting a broken probe rather than a missing fsync -- so each writer must be observed
        fsyncing SOMETHING (the temp file, at minimum)."""
        for label, module, fn in _WRITERS:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "security" / "state.json"
                with _FsyncRecorder(module) as rec:
                    fn(target, "x\n")
                self.assertTrue(rec.fsynced,
                                f"{label}: the recorder observed NO fsync at all; it is blind")
                self.assertTrue(target.exists(), f"{label}: the write did not land")

    def test_the_recorder_would_NOTICE_a_missing_directory_fsync(self):
        """POSITIVE CONTROL, other direction: run the recorder over a deliberately non-durable
        writer and confirm it reports no directory fsync. Without this, an empty `missing` list is
        equally consistent with a detector that can never populate it."""

        class _FakeModule:
            os = os

        # A writer that is atomic but NOT durable -- exactly the shape under test.
        def _atomic_but_not_durable(path, text):
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmpname = tempfile.mkstemp(dir=str(path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmpname, str(path))

        fake = _FakeModule()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "security" / "state.json"
            with _FsyncRecorder(fake) as rec:
                _atomic_but_not_durable(target, "x\n")
            self.assertEqual(
                rec.directories_fsynced(), [],
                "the detector reported a directory fsync for a writer that performs none")

    def test_a_writer_that_PROMISES_no_truncation_must_flush_the_file(self):
        """THE APPROVED UPGRADE CONTRACT, and here the docstring makes the claim itself.

        ``update_resolution.write_update_resolution`` records which commit an operator's toolkit
        becomes. Its docstring: *"Atomically write the resolution (temp + os.replace) so a crash
        mid-write never leaves a truncated/half-valid approved contract on disk."*

        The atomicity half is true. The NO-TRUNCATION half needs the data flushed before the
        rename commits — without it the directory entry can land while the blocks have not,
        leaving a file that is neither the old contract nor the new one. So this asserts the
        property the docstring already promises, rather than a property someone might want.
        """
        import update_resolution as urs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            resolution = self._some_resolution(urs)
            with _FsyncRecorder(urs) as rec:
                dest = urs.write_update_resolution(root, resolution)
            self.assertTrue(dest.exists(), "the resolution did not land")
            self.assertTrue(
                rec.fsynced,
                "write_update_resolution flushed NOTHING, while its docstring promises a crash "
                "mid-write never leaves a truncated or half-valid approved contract on disk")
            self.assertIn(
                str(dest.parent), rec.directories_fsynced(),
                "the rename that commits the approved contract was never made durable")

    @staticmethod
    def _some_resolution(urs):
        """Build whatever this module's own resolution type is, from ITS constructor rather than
        a hand-rolled stand-in — a fabricated shape would test a path production never takes."""
        import inspect

        cls = urs.UpdateResolution
        params = [p for p in inspect.signature(cls).parameters]
        filler = {
            "target_version": "v0.2.0",
            "target_public_commit_sha": "0" * 40,
            "approved_at": "2026-01-01T00:00:00Z",
        }
        kwargs = {}
        for name in params:
            kwargs[name] = filler.get(name, "x")
        return cls(**kwargs)

    def test_the_shared_cores_docstring_still_names_the_class_WITH_ITS_COUNTS(self):
        """The sentence that makes the next omission findable, RETARGETED and strengthened.

        It used to be pinned on the emitted writer's own docstring, which read *"the part the
        project's other atomic writers omit"*. That writer now delegates, and the sentence moved
        to the shared core -- where it is no longer an unquantified universal but a census: how
        many writers publish a file, how many omit the flush, how many perform it. The universal
        form was measurably false for four of them, which is why the pin now demands the numbers
        rather than the phrase.
        """
        doc = ast.get_docstring(
            ast.parse((_AGENTS_LIB / "external_write" / "durable_write.py")
                      .read_text(encoding="utf-8"))) or ""
        upper = doc.upper()
        self.assertIn("PARENT DIRECTORY", upper,
                      "the shared durable writer no longer documents the parent-directory fsync")
        for count in ("21", "16", "5"):
            self.assertIn(count, doc,
                          "the shared core no longer states the measured population; an "
                          "unquantified claim here is what went stale last time")


if __name__ == "__main__":
    unittest.main()
