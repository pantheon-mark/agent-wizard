"""The project lifecycle lock's own contract.

Every cross-process assertion here spawns REAL interpreters. A patched or counted acquisition
cannot fail to get a lock and cannot lose a read-modify-write to a genuine race, so a
single-process test of a cross-process lock establishes nothing about the thing it names.

The single-process tests below are deliberately about the parts that ARE process-local: the
re-entrancy bookkeeping, the one refused transition, and release on an exception path.

HONEST ORDERING NOTE. The reproduction that drives this whole unit is
``test_lifecycle_race_project_lock.py``, which went red against unlocked code first. These
contract tests were written after the module they cover, so a per-test red does not exist for
them and none is claimed; each load-bearing assertion is mutation-proved instead.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import lifecycle_lock as ll  # noqa: E402

#: Holds a lock of a requested mode, announces that it holds it, then waits to be told to stop.
#: Announcing AFTER acquisition rather than before is what makes the peer's refusal attributable
#: to a genuinely held lock instead of to a race on the announcement.
_HOLDER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, {lib!r})
from external_write import lifecycle_lock as ll

root, mode, ready, release = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
region = ll.exclusive if mode == "exclusive" else ll.shared
with region(root, timeout_s=10.0):
    ready.write_text("held\n", encoding="utf-8")
    deadline = time.time() + 30
    while not release.exists() and time.time() < deadline:
        time.sleep(0.02)
print("HELD_AND_RELEASED")
"""

#: Attempts one bounded acquisition and reports which of the three outcomes it got. The timeout
#: is short on purpose: the assertion is about the OUTCOME TYPE, and a long wait would only make
#: a refusal slower to observe.
_ATTEMPTER = r"""
import sys
from pathlib import Path
sys.path.insert(0, {lib!r})
from external_write import lifecycle_lock as ll

root, mode, timeout_s = sys.argv[1], sys.argv[2], float(sys.argv[3])
region = ll.exclusive if mode == "exclusive" else ll.shared
try:
    with region(root, timeout_s=timeout_s):
        print("ACQUIRED")
except ll.LifecycleBusy as exc:
    print("BUSY:" + str(exc)[:200])
except ll.LifecycleIndeterminate as exc:
    print("INDETERMINATE:" + str(exc)[:200])
"""


#: Enters an exclusive region, enters a NESTED one, leaves the nested one, and only THEN
#: announces. So the peer's attempt happens while one region has exited and the outer is still
#: live -- which is the exact window a release-on-first-exit implementation would open.
_NESTED_HOLDER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, {lib!r})
from external_write import lifecycle_lock as ll

root, ready, release = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
with ll.exclusive(root, timeout_s=10.0):
    with ll.exclusive(root, timeout_s=10.0):
        pass
    ready.write_text("inner region exited, outer still held\n", encoding="utf-8")
    deadline = time.time() + 30
    while not release.exists() and time.time() < deadline:
        time.sleep(0.02)
print("OUTER_RELEASED")
"""


class TheLockActuallyExcludesAcrossREALProcesses(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "security").mkdir(parents=True, exist_ok=True)

        self._sig = self.root / "_sig"
        self._sig.mkdir()
        self._ready = self._sig / "ready"
        self._release = self._sig / "release"

        self._holder = self._sig / "_holder.py"
        self._attempter = self._sig / "_attempter.py"
        self._nested_holder = self._sig / "_nested_holder.py"
        self._holder.write_text(_HOLDER.format(lib=str(_AGENTS_LIB)), encoding="utf-8")
        self._attempter.write_text(_ATTEMPTER.format(lib=str(_AGENTS_LIB)), encoding="utf-8")
        self._nested_holder.write_text(
            _NESTED_HOLDER.format(lib=str(_AGENTS_LIB)), encoding="utf-8")

    def _start_holder(self, mode):
        proc = subprocess.Popen(
            [sys.executable, "-B", str(self._holder), str(self.root), mode,
             str(self._ready), str(self._release)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 30
        while not self._ready.exists() and time.time() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate()
                self.fail(f"holder died before acquiring: {out!r} {err[-400:]!r}")
            time.sleep(0.02)
        self.assertTrue(self._ready.exists(), "holder never reported holding the lock")
        return proc

    def _stop_holder(self, proc):
        self._release.write_text("go\n", encoding="utf-8")
        out, err = proc.communicate(timeout=60)
        return out.strip() + err[-400:].strip()

    def _attempt(self, mode, timeout_s=0.5):
        done = subprocess.run(
            [sys.executable, "-B", str(self._attempter), str(self.root), mode, str(timeout_s)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
        return done.stdout.strip() + done.stderr[-400:].strip()

    def test_exclusive_refuses_a_second_exclusive(self):
        holder = self._start_holder("exclusive")
        try:
            self.assertTrue(self._attempt("exclusive").startswith("BUSY:"))
        finally:
            self._stop_holder(holder)

    def test_exclusive_refuses_a_shared_reader(self):
        holder = self._start_holder("exclusive")
        try:
            self.assertTrue(self._attempt("shared").startswith("BUSY:"))
        finally:
            self._stop_holder(holder)

    def test_shared_refuses_an_exclusive_writer(self):
        """The half that makes a shared lock worth taking: a reader holding it stops a mutation
        from starting underneath the read."""
        holder = self._start_holder("shared")
        try:
            self.assertTrue(self._attempt("exclusive").startswith("BUSY:"))
        finally:
            self._stop_holder(holder)

    def test_shared_ADMITS_another_shared_reader(self):
        """A CONTROL, and the one that stops every test above passing for the wrong reason. If
        this module simply refused everything, the three refusals would look like exclusion while
        actually being a broken lock -- and status reads, which are the common case, would all be
        serialized."""
        holder = self._start_holder("shared")
        try:
            self.assertEqual(self._attempt("shared"), "ACQUIRED")
        finally:
            self._stop_holder(holder)

    def test_the_lock_is_released_when_the_holder_exits(self):
        """A CONTROL against a lock that is never released -- which would pass every refusal
        assertion above and brick the project."""
        holder = self._start_holder("exclusive")
        self.assertEqual(self._stop_holder(holder), "HELD_AND_RELEASED")
        self.assertEqual(self._attempt("exclusive"), "ACQUIRED")

    def test_a_dead_holder_does_not_keep_the_lock(self):
        """The kernel releases a ``flock`` when its holder dies, which is the whole reason this
        module needs no staleness sweep. Asserted rather than assumed, because the alternative
        design -- breaking a lock by age -- is only unnecessary if this is true."""
        holder = self._start_holder("exclusive")
        holder.kill()
        holder.communicate(timeout=60)
        deadline = time.time() + 10
        while time.time() < deadline:
            if self._attempt("exclusive") == "ACQUIRED":
                return
            time.sleep(0.1)
        self.fail("the lock survived its holder's death; a crashed process would brick the project")

    def test_leaving_a_NESTED_region_does_not_drop_the_real_lock(self):
        """THE PROPERTY THE DEPTH COUNTER ACTUALLY BUYS, and it is asserted across processes
        because that is the only place it is observable.

        The bookkeeping tests below can only see this module's own view. What matters is that a
        peer is STILL refused after an inner region exits: an implementation that released on the
        first exit would leave the outer caller believing it holds a lock it does not, and its
        remaining writes would race. An in-process assertion on ``held_mode`` cannot distinguish
        that case, because it reads the very bookkeeping that would be wrong.
        """
        holder = subprocess.Popen(
            [sys.executable, "-B", str(self._nested_holder), str(self.root),
             str(self._ready), str(self._release)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 30
            while not self._ready.exists() and time.time() < deadline:
                if holder.poll() is not None:
                    out, err = holder.communicate()
                    self.fail(f"nested holder died: {out!r} {err[-400:]!r}")
                time.sleep(0.02)
            self.assertTrue(self._ready.exists(),
                            "nested holder never reported leaving its inner region")
            self.assertTrue(
                self._attempt("exclusive").startswith("BUSY:"),
                "the real lock was dropped when an INNER region exited, while the outer caller "
                "still believed it held it")
        finally:
            self._release.write_text("go\n", encoding="utf-8")
            holder.communicate(timeout=60)

        self.assertEqual(self._attempt("exclusive"), "ACQUIRED",
                         "the lock was never released even after the OUTER region exited")

    def test_AGE_DOES_NOT_GRANT_a_lock(self):
        """NO STALE-BREAKING BY AGE. The toolkit's upgrade lock must break an old lock because a
        presence-based lockfile cannot detect a dead holder; this lock must NOT, because breaking
        a held lock by age is a fail-open at a safety boundary.

        Probed by backdating the lock file's mtime under a live holder. BOUND, stated rather than
        implied: this proves no threshold at or below the backdated age is honoured. It cannot
        prove the absence of some larger threshold -- for that, read the module.
        """
        holder = self._start_holder("exclusive")
        try:
            path = ll.lock_path(self.root)
            ancient = time.time() - (400 * 24 * 3600)
            os.utime(str(path), (ancient, ancient))
            self.assertTrue(
                self._attempt("exclusive").startswith("BUSY:"),
                "a held lock was granted to a second process because the lock FILE looked old")
        finally:
            self._stop_holder(holder)


class TheProcessLocalBookkeeping(unittest.TestCase):
    """The parts that are genuinely process-local: nesting, the one refused transition, and
    release on an exception path."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "security").mkdir(parents=True, exist_ok=True)

    def test_exclusive_nests_inside_exclusive(self):
        """Without this the reconciler refuses ITSELF: ``flock`` is per open file description, so
        a second ``open()`` in one process is a different description and a non-reentrant
        implementation would deny a nested acquisition. The reconciler is public and reached from
        inside other lifecycle work, so that denial is a brick, not a warning."""
        with ll.exclusive(self.root):
            self.assertEqual(ll.held_mode(self.root), ll.MODE_EXCLUSIVE)
            with ll.exclusive(self.root):
                self.assertEqual(ll.held_mode(self.root), ll.MODE_EXCLUSIVE)
            self.assertEqual(ll.held_mode(self.root), ll.MODE_EXCLUSIVE)
        self.assertIsNone(ll.held_mode(self.root))

    def test_shared_nests_inside_exclusive(self):
        """Already holding the stronger mode; a nested read needs nothing more."""
        with ll.exclusive(self.root):
            with ll.shared(self.root):
                self.assertEqual(ll.held_mode(self.root), ll.MODE_EXCLUSIVE)
        self.assertIsNone(ll.held_mode(self.root))

    def test_shared_nests_inside_shared(self):
        with ll.shared(self.root):
            with ll.shared(self.root):
                self.assertEqual(ll.held_mode(self.root), ll.MODE_SHARED)
        self.assertIsNone(ll.held_mode(self.root))

    def test_THERE_IS_NO_UPGRADE_from_shared_to_exclusive(self):
        """The transition both reviewers independently warned against, refused by name rather
        than merely left undocumented. A caller that reaches for it must release and re-read."""
        with ll.shared(self.root):
            with self.assertRaises(ll.LifecycleIndeterminate):
                with ll.exclusive(self.root):
                    self.fail("a shared holder was allowed to become exclusive in place")
        self.assertIsNone(ll.held_mode(self.root))

    def test_the_module_exposes_no_upgrade_FUNCTION(self):
        """The absence is part of the contract, so it is asserted rather than trusted. A future
        helper named for this would reintroduce exactly the hazard the test above refuses."""
        names = [n for n in dir(ll) if "upgrade" in n.lower() or "promote" in n.lower()]
        self.assertEqual(names, [], f"an upgrade-shaped entry point appeared: {names}")

    def test_the_lock_is_released_when_the_body_raises(self):
        """A leaked depth would make every later acquisition in this process a silent no-op that
        holds nothing -- the fail-open direction, and invisible."""
        class Boom(Exception):
            pass

        with self.assertRaises(Boom):
            with ll.exclusive(self.root):
                raise Boom()
        self.assertIsNone(ll.held_mode(self.root))

        with self.assertRaises(Boom):
            with ll.exclusive(self.root):
                with ll.exclusive(self.root):
                    raise Boom()
        self.assertIsNone(ll.held_mode(self.root))

    def test_held_mode_is_None_before_anything_is_taken(self):
        """A CONTROL: the assertions above read ``held_mode``, so it must not report a mode when
        nothing is held."""
        self.assertIsNone(ll.held_mode(self.root))

    def test_an_unavailable_platform_lock_is_INDETERMINATE_not_busy(self):
        """"Someone else is working, try again" and "this check could not run at all" are
        different facts with different repairs. Collapsing them is how an unrunnable safety check
        comes to read as ordinary contention."""
        original = ll._fcntl
        ll._fcntl = None
        try:
            with self.assertRaises(ll.LifecycleIndeterminate):
                with ll.exclusive(self.root):
                    self.fail("a region was entered with no platform locking available")
        finally:
            ll._fcntl = original
        self.assertIsNone(ll.held_mode(self.root))

    def test_nothing_here_is_NAMED_a_transaction(self):
        """It is a lock, not a transaction: ``flock`` is process serialization, not
        crash-atomicity across several files, and a caller told otherwise would believe four
        writes under one held lock cannot be left half-done by a crash.

        RETARGETED, and the first version is why this docstring says so. It grepped the source
        text for the word and failed on the module's own paragraph EXPLAINING why the word is
        avoided -- flagging the disclaimer as the offence. Prose about the word is exactly what
        should be allowed; what must not exist is a NAME or an OPERATOR-FACING SENTENCE asserting
        the property. So this reads the AST: every identifier this module defines, and every
        string constant long enough to be prose aimed at a person.

        This is also the local case of a standing rule -- a text tool cannot answer a question
        about code structure, and "is anything CALLED a transaction" is a structural question.
        """
        import ast

        source = (_AGENTS_LIB / "external_write" / "lifecycle_lock.py").read_text(
            encoding="utf-8")
        tree = ast.parse(source)

        named = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if "transaction" in node.name.lower():
                    named.append(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if "transaction" in node.id.lower():
                    named.append(node.id)
            elif isinstance(node, ast.arg):
                if "transaction" in node.arg.lower():
                    named.append(node.arg)
        self.assertEqual(named, [], f"something here is named a transaction: {named}")

        # Operator-facing sentences: the messages raised out of this module. A docstring is
        # documentation for a reader of the source and is deliberately not in this population.
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                doc = ast.get_docstring(node, clean=False)
                if doc:
                    docstrings.add(doc)
        claiming = [
            s.value[:90] for s in ast.walk(tree)
            if isinstance(s, ast.Constant) and isinstance(s.value, str)
            and s.value not in docstrings and "transaction" in s.value.lower()
        ]
        self.assertEqual(claiming, [],
                         f"a message this module can raise claims to be a transaction: {claiming}")

    def test_the_transaction_probe_can_actually_FIRE(self):
        """A POSITIVE CONTROL for the test above, because a probe that reports zero is worth
        exactly as much as its ability to report non-zero. Both arms of that test are run against
        synthetic source that should trip each of them."""
        import ast

        named = [
            n.name for n in ast.walk(ast.parse("def lifecycle_transaction():\n    pass\n"))
            if isinstance(n, ast.FunctionDef) and "transaction" in n.name.lower()
        ]
        self.assertEqual(named, ["lifecycle_transaction"])

        tree = ast.parse('raise RuntimeError("this transaction was refused")\n')
        docstrings = {d for d in [ast.get_docstring(tree, clean=False)] if d}
        claiming = [
            s.value for s in ast.walk(tree)
            if isinstance(s, ast.Constant) and isinstance(s.value, str)
            and s.value not in docstrings and "transaction" in s.value.lower()
        ]
        self.assertEqual(claiming, ["this transaction was refused"])


if __name__ == "__main__":
    unittest.main()
