"""A contended upgrade must reach the operator as a SENTENCE, not a traceback.

`CONSTRAINTS.md`: a gate must never create a state the operator cannot leave, and every blocking
condition needs a named repair. A Python traceback names no repair -- it names a file and a line
number in a toolkit the operator did not write.

Measured before this was built: `main()` is four lines with NO exception handler, and
`cmd_self_upgrade`'s only `except UpgradeError` wraps `load_operator_manifest`, not the upgrade
call. So both lock refusals escaped to the terminal as tracebacks.

WHY ONE HANDLER IS ENOUGH, and it was not enough a commit ago: the lock is acquired at TWO sites
(the emit-or-skip region here, and the phase bodies in `lib/run_upgrade.py`). Until both imported
the lock module under the same name they raised two distinct same-named classes, and a single
`except` would have caught half of them silently. See `test_upgrade_lock_one_identity.py`.

THE TWO OUTCOMES MUST READ DIFFERENTLY, which is the entire reason they are separate types. BUSY
means a peer is alive and waiting is the repair. UNAVAILABLE means exclusivity could not be
established and waiting is NOT the repair -- so that message must not tell the operator to retry as
though it would help.
"""

import argparse
import unittest
from pathlib import Path
import sys
import io
import contextlib

sys.path.insert(0, str(Path(__file__).resolve().parent))          # lib/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # scripts/

from test_upgrade_lock_concurrency import _Holder  # noqa: E402
from test_self_update_resolution import ApplyWithResolutionBase  # noqa: E402
from update_resolution import UPDATE_RESOLUTION_REL  # noqa: E402
import wizard_upgrade  # noqa: E402


def _loadable_manifest(base):
    """The harness writes a manifest with only `foundation_bundle_version`, because its own tests
    drive `run_self_upgrade` directly and never go through `load_operator_manifest`. This layer DOES
    go through it, and a v1 manifest also requires `managed_files` -- so without this the command
    refuses on the manifest and never reaches the lock at all.

    ★ THAT IS HOW THIS FILE'S FIRST RED WAS THE WRONG RED. `rc == 1` and `"error:"` both PASSED
    against the manifest refusal, so a weaker version of these tests would have gone GREEN against
    completely unfixed code. Asserting the message CONTENT is what caught it."""
    import json
    m = base.operator / ".wizard" / "manifest.json"
    data = json.loads(m.read_text(encoding="utf-8"))
    data.setdefault("managed_files", {})
    m.write_text(json.dumps(data), encoding="utf-8")


def _args(base, **over):
    ns = argparse.Namespace(
        ack=False, to="v0.6.2", apply=True, plan_only=False, json=False,
        manifest_path=str(base.operator / ".wizard" / "manifest.json"),
        registry_path=str(base.toolkit / "registry" / "foundation-bundles.json"),
        toolkit_dir=str(base.toolkit), operator_dir=str(base.operator),
        expect_commit=None, fetch_remote="local",
    )
    for k, v in over.items():
        setattr(ns, k, v)
    return ns


class AContendedUpgradeIsASentenceNotATraceback(ApplyWithResolutionBase):

    def test_busy_returns_an_exit_code_and_an_operator_message(self):
        holder = _Holder(self.operator)
        try:
            holder.wait_until_held()
            _loadable_manifest(self)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = wizard_upgrade.cmd_self_upgrade(_args(self))
            out = err.getvalue()
            self.assertEqual(rc, 1, "a contended upgrade must return a nonzero exit code")
            self.assertIn("error:", out, "the refusal must use the house error prefix")
            self.assertIn("NOTHING was changed", out,
                          "the operator must be told their project is untouched")
            self.assertNotIn("Traceback", out, "a traceback names no repair")
            self.assertFalse((self.operator / UPDATE_RESOLUTION_REL).exists(),
                             "and nothing may have been written")
        finally:
            holder.cleanup()

    def test_the_busy_message_names_WAITING_as_the_repair(self):
        """BUSY is the one case where retrying IS the repair, so it must say so -- and it must name
        the command, because 'try again' without the command is not copy-pasteable."""
        holder = _Holder(self.operator)
        try:
            holder.wait_until_held()
            _loadable_manifest(self)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                wizard_upgrade.cmd_self_upgrade(_args(self))
            out = err.getvalue()
            self.assertIn("already running", out)
            self.assertIn("wizard self-upgrade --to v0.6.2 --apply", out,
                          "the repair must be the exact command, not a description of it")
        finally:
            holder.cleanup()

    def test_unavailable_does_NOT_promise_that_retrying_helps(self):
        """The cardinal-rule half. Some UNAVAILABLE causes -- no file locking on the platform --
        have NO operator-performable repair, so this message must not read like BUSY's. Triggered
        for real by putting a DIRECTORY where the lock file goes, which is unopenable as a file."""
        _loadable_manifest(self)
        lock = self.operator / ".wizard" / "upgrade.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = wizard_upgrade.cmd_self_upgrade(_args(self))
        out = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("could not be reserved", out)
        self.assertIn("Reason:", out, "the specific cause must be relayed, not swallowed")
        self.assertIn("retrying will not help", out,
                      "an UNAVAILABLE refusal must not read as though waiting fixes it")
        self.assertNotIn("already running", out,
                        "this is not contention and must not be described as contention")
        self.assertNotIn("Traceback", out)

    def test_the_operator_is_told_nothing_changed_EXACTLY_ONCE(self):
        """A lock reports what IT could not do; "nothing was changed" is the CALLER's statement. It
        used to be in both, so the operator read it twice -- once in capitals and once not.

        ★ THE FIRST VERSION OF THIS TEST GREPPED THE MODULE SOURCE and failed on the docstring that
        explains the fix. `CONSTRAINTS.md` already names that: a source-text assertion in a test is
        a smell -- assert the RENDERED output. This asserts what the operator reads."""
        from upgrade_lock import UpgradeLockUnavailable
        msg = wizard_upgrade._lock_refusal_msg(
            UpgradeLockUnavailable("the upgrade lock file could not be opened (/p/x): [Errno 21]"),
            "v0.6.2")
        self.assertEqual(msg.lower().count("nothing was changed"), 1,
                         f"the operator must be told this once, not twice:\n{msg}")

    def test_probe_control_the_same_call_does_NOT_refuse_without_a_holder(self):
        """POSITIVE CONTROL. Without it every assertion above would pass for any reason that makes
        cmd_self_upgrade return 1 -- a bad path, an unreadable manifest, a refused fetch."""
        _loadable_manifest(self)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = wizard_upgrade.cmd_self_upgrade(_args(self))
        self.assertNotIn("already running", err.getvalue(),
                         "probe check: with no holder there is no contention message")


if __name__ == "__main__":
    unittest.main()
