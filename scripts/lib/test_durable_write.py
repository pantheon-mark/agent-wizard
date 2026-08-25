"""ONE durable replacement, and the properties that make it worth sharing.

Each test below pins a property that DIFFERED across the five implementations this module
replaces -- so they are not restatements of `os.replace` semantics, they are the spread that
made five copies a defect rather than a duplication.
"""
import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
_PKG = _AGENTS_LIB / "external_write"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import durable_write  # noqa: E402


class DurableReplace(unittest.TestCase):

    def test_it_writes_the_content_and_creates_missing_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b" / "state.json"
            durable_write.durable_replace(target, '{"x": 1}\n', tmp_prefix=".t.")
            self.assertEqual(target.read_text(encoding="utf-8"), '{"x": 1}\n')

    def test_the_temp_name_is_NOT_derived_from_the_target(self):
        # THE CONCURRENCY PROPERTY. The weakest of the five implementations named its temp
        # `<target>.tmp`, so two writers publishing to one directory chose the SAME temp name
        # and one clobbered the other's half-written bytes before either replaced.
        seen = []
        real = tempfile.mkstemp

        def spy(*a, **kw):
            fd, path = real(*a, **kw)
            seen.append(path)
            return fd, path

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"
            tempfile.mkstemp = spy
            try:
                durable_write.durable_replace(target, "x", tmp_prefix=".mine.")
            finally:
                tempfile.mkstemp = real
            self.assertEqual(len(seen), 1, "the temp file did not come from mkstemp")
            name = os.path.basename(seen[0])
            self.assertTrue(name.startswith(".mine."), name)
            self.assertNotEqual(name, "state.json.tmp")
            self.assertNotIn("state.json", name)

    def test_it_fsyncs_the_PARENT_DIRECTORY_not_only_the_file(self):
        # THE DURABILITY PROPERTY, and the one sixteen writers in this tree still omit. A
        # directory fd is distinguishable from a file fd by `os.fstat` reporting a directory.
        import stat as _stat
        kinds = []
        real = os.fsync

        def spy(fd):
            kinds.append("dir" if _stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return real(fd)

        with tempfile.TemporaryDirectory() as tmp:
            os.fsync = spy
            try:
                durable_write.durable_replace(Path(tmp) / "s.json", "x", tmp_prefix=".t.")
            finally:
                os.fsync = real
        self.assertIn("file", kinds, "the file's own bytes were never fsynced")
        self.assertIn("dir", kinds, "the PARENT DIRECTORY was never fsynced")

    def test_a_failure_removes_the_temp_file_and_propagates(self):
        # THE CLEANUP PROPERTY. The weakest implementation left its temp behind on failure.
        real = os.replace

        def boom(*a, **kw):
            raise OSError("no")

        with tempfile.TemporaryDirectory() as tmp:
            os.replace = boom
            try:
                with self.assertRaises(OSError):
                    durable_write.durable_replace(Path(tmp) / "s.json", "x",
                                                  tmp_prefix=".leak.")
            finally:
                os.replace = real
            leftovers = [p for p in os.listdir(tmp) if p.startswith(".leak.")]
            self.assertEqual(leftovers, [], f"a temp file was left behind: {leftovers}")

    def test_success_leaves_no_temp_file_beside_the_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            durable_write.durable_replace(Path(tmp) / "s.json", "x", tmp_prefix=".t.")
            self.assertEqual(sorted(os.listdir(tmp)), ["s.json"])

    def test_tmp_prefix_is_REQUIRED_and_keyword_only(self):
        # A shared default would put every writer's debris under one name, which is the
        # opposite of why the prefix exists.
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(TypeError):
                durable_write.durable_replace(Path(tmp) / "s.json", "x")  # noqa
            with self.assertRaises(TypeError):
                durable_write.durable_replace(Path(tmp) / "s.json", "x", ".t.")  # noqa


class ThePackagesDurableWritersDELEGATE(unittest.TestCase):
    """STRUCTURAL, not behavioural: a re-spelled copy would pass every test above.

    Five distinct implementations of one durability contract is what this module replaces, so
    the thing worth pinning is that they stopped being distinct -- which no output-comparing
    test can see.
    """

    MIGRATED = {
        "hold_ledger.py": "_atomic_write",
        "lifecycle_state.py": "_atomic_write",
        "trial_executor.py": "_atomic_write_json",
        # ★ ADDED 2026-08-25. It delegated all along and was absent from this set, so this pin
        # covered three of four delegators -- and a build-lead figure of "three delegating callers"
        # was taken FROM here and was wrong. The completeness test below now derives the population
        # from the tree, so a fifth delegator cannot be missed the same way.
        "operator_decision_log.py": "_atomic_write",
    }

    def _fn(self, filename, name):
        tree = ast.parse((_PKG / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        self.fail(f"{filename}::{name} not found")

    def test_the_MIGRATED_enumeration_IS_COMPLETE(self):
        """★ THE ENUMERATION ABOVE IS HAND-AUTHORED, AND IT WAS ONE SHORT.

        `operator_decision_log.py` delegated to the shared core and was absent from `MIGRATED`, so
        this pin was covering three of four delegators while its own docstring said the point was
        pinning that they stopped being distinct. A hand-list of a growing population is the
        "declared set someone must remember to update" shape, and the miss is not hypothetical: a
        build-lead figure of "three delegating callers" was taken FROM this set and was wrong.

        So the set is now checked against the tree rather than trusted. This is NOT tautological --
        `MIGRATED` is hand-authored and the comparison set is derived from source, so a new
        delegator that nobody lists FAILS here instead of silently widening the gap."""
        derived = {}
        for path in sorted(_PKG.glob("*.py")):
            if path.name.startswith("test_") or path.name == "durable_write.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef):
                    continue
                calls = {getattr(c.func, "attr", None) or getattr(c.func, "id", None)
                         for c in ast.walk(node) if isinstance(c, ast.Call)}
                if "durable_replace" in calls:
                    derived.setdefault(path.name, node.name)
        self.assertTrue(derived, "POSITIVE CONTROL: the sweep must find delegators at all")
        self.assertEqual(
            derived, self.MIGRATED,
            "the hand-authored MIGRATED set no longer matches the delegators in the tree: "
            f"missing={sorted(set(derived) - set(self.MIGRATED))} "
            f"stale={sorted(set(self.MIGRATED) - set(derived))}")

    def test_each_migrated_writer_calls_the_shared_core(self):
        for filename, name in self.MIGRATED.items():
            with self.subTest(module=filename):
                fn = self._fn(filename, name)
                called = {n.func.attr for n in ast.walk(fn)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
                called |= {n.func.id for n in ast.walk(fn)
                           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
                self.assertIn("durable_replace", called,
                              f"{filename}::{name} no longer delegates to the shared core")

    def test_no_migrated_writer_still_spells_the_sequence_itself(self):
        for filename, name in self.MIGRATED.items():
            with self.subTest(module=filename):
                fn = self._fn(filename, name)
                spelled = {n.func.attr for n in ast.walk(fn)
                           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                           and isinstance(n.func.value, ast.Name) and n.func.value.id == "os"}
                for banned in ("replace", "fsync"):
                    self.assertNotIn(
                        banned, spelled,
                        f"{filename}::{name} re-spells os.{banned} instead of delegating")

    def test_the_shared_core_markers_are_present_and_ordered(self):
        # The delimiters a cross-tree pin would compare, present before any toolkit copy
        # exists, so adding that copy is a byte-compare rather than a boundary decision.
        text = (_PKG / "durable_write.py").read_text(encoding="utf-8")
        self.assertEqual(text.count("# SHARED CORE"), 1)
        self.assertEqual(text.count("# END SHARED CORE"), 1)
        self.assertLess(text.index("# SHARED CORE"), text.index("# END SHARED CORE"))


if __name__ == "__main__":
    unittest.main()
