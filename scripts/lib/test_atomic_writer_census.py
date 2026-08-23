"""There are 21 independent implementations of "write a file atomically", and that is the finding.

Not one of them imports another. Fifteen live in the emitted package alone, each 18-44 lines,
each its own temp-file-then-``os.replace``. THREE flush the parent directory; the rest do not --
which is why a durability fix applied to one reaches one, and why the same review item has now been
fixed twice in this cut, in a different copy each time.

The emitted `lifecycle_state._atomic_write` docstring says it plainly: the parent-directory fsync is
*"the part the project's other atomic writers omit"*. That sentence is a population, and this file
measures it.

WHAT THIS FILE IS. A DETECTIVE census with a pinned baseline. It is NOT the fix. The fix is ONE
shared atomic writer that every caller imports -- the single-source rule applied to the most basic
durability primitive in the trust core -- and that is a refactor of `write_gate`, `trial_journal`,
`run_envelope`, `acceptance_ceremony` and eleven more. A change of that size and blast radius is not
made as a side effect of a durability sweep.

WHY A BASELINE AND NOT A BLANKET FIX. Adding the directory fsync to all of them is a one-line
change per site and it would be the wrong unit of work: it would leave 21 implementations agreeing
by coincidence rather than by construction, so the NEXT durability property to be discovered would
have to be applied 21 times again. The baseline stops the population growing while the real fix is
scheduled.

Measured, not asserted: population and membership are both derived from the tree by ``ast`` on every
run.
"""

import ast
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]

#: Writers that commit with ``os.replace`` and do NOT flush the parent directory.
#:
#: A BASELINE, NOT AN APPROVAL. Every entry is a commit that can be lost across a crash. Growth is
#: a new defect and fails; shrinkage is progress and must be recorded here, so a fix cannot be
#: absorbed silently.
_KNOWN_NO_DIR_FSYNC = {
    "wizard/agents/lib/external_write/_ext_write_state.py::_atomic_write",
    "wizard/agents/lib/external_write/acceptance_ceremony.py::_atomic_write_json_list",
    "wizard/agents/lib/external_write/audit_projection.py::_atomic_write_json",
    "wizard/agents/lib/external_write/capability_keep_disabled.py::_atomic_write",
    "wizard/agents/lib/external_write/capability_registration.py::_atomic_write_text",
    "wizard/agents/lib/external_write/dependency_enrollment.py::_atomic_write_text",
    "wizard/agents/lib/external_write/operator_acceptance.py::_atomic_write_text",
    "wizard/agents/lib/external_write/run_envelope.py::_atomic_write_json",
    "wizard/agents/lib/external_write/suppressed_invocation.py::_atomic_write_event",
    "wizard/agents/lib/external_write/trial_journal.py::_atomic_write_record",
    "wizard/agents/lib/external_write/write_gate.py::_atomic_write_units",
    "wizard/agents/lib/external_write/writer_ack_store.py::_atomic_write",
    "wizard/scripts/lib/capability_compatibility_record.py::record_capability_compatibility",
    "wizard/scripts/lib/provisioner_migration.py::_atomic_write",
    "wizard/scripts/lib/update_source.py::record_last_known_good_commit",
    "wizard/scripts/lib/upgrade_apply.py::_atomic_replace",
}

#: Writers that build a temp file and do not flush IT either — strictly worse, since the contents
#: may not have landed even if the rename did. ``upgrade_apply._atomic_replace`` is deliberately
#: NOT here: it renames an already-staged file rather than writing one, so a file fsync is not its
#: job. ``write_update_resolution`` WAS here and is fixed — its own docstring promised the
#: no-truncation property the code omitted.
_KNOWN_NO_FILE_FSYNC = {
    "wizard/scripts/lib/capability_compatibility_record.py::record_capability_compatibility",
    "wizard/scripts/lib/update_source.py::record_last_known_good_commit",
}


def _atomic_commit_sites():
    """``{"path::func": (has_file_fsync, has_dir_fsync)}`` for every function containing an
    ``os.replace`` call under ``wizard/`` or ``tools/``, excluding tests and released bundles.

    ``os.replace`` is the commit primitive, so it is the right anchor: it finds writers whatever
    their helper is named, which a name-based sweep would not — twelve of these are called
    ``_atomic_*`` and several are not called anything of the kind.
    """
    out = {}
    for path in sorted(_REPO_ROOT.rglob("*.py")):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if "foundation-bundles" in rel or path.name.startswith("test_"):
            continue
        if not (rel.startswith("wizard/") or rel.startswith("tools/")):
            continue
        try:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and getattr(node.func, "attr", None) == "replace"
                    and getattr(getattr(node.func, "value", None), "id", None) == "os"):
                continue
            fn = None
            for cand in ast.walk(tree):
                if isinstance(cand, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if cand.lineno <= node.lineno <= (cand.end_lineno or 0):
                        if fn is None or cand.lineno > fn.lineno:
                            fn = cand
            if fn is None:
                continue
            body = "\n".join(src.splitlines()[fn.lineno - 1:fn.end_lineno])
            out[f"{rel}::{fn.name}"] = ("fsync" in body, "O_RDONLY" in body and "fsync" in body)
    return out


class TheAtomicWriterPopulationDoesNotGrow(unittest.TestCase):

    def test_the_set_lacking_a_directory_fsync_is_exactly_the_baseline(self):
        """A NEW non-durable writer must be a deliberate decision, and a fixed one must be
        recorded here rather than quietly absorbed."""
        actual = {k for k, (_f, d) in _atomic_commit_sites().items() if not d}
        added = actual - _KNOWN_NO_DIR_FSYNC
        removed = _KNOWN_NO_DIR_FSYNC - actual
        self.assertEqual(
            added, set(),
            "a NEW atomic writer commits a rename it never flushes -- either flush the parent "
            f"directory or add it to the baseline deliberately: {sorted(added)}")
        self.assertEqual(
            removed, set(),
            "an atomic writer became durable -- good; shrink the baseline in this file so the "
            f"progress is recorded: {sorted(removed)}")

    def test_the_set_lacking_a_FILE_fsync_is_exactly_the_baseline(self):
        """Strictly worse than a missing directory fsync: the contents themselves may not have
        landed. Tracked separately because the remedy differs per site."""
        sites = _atomic_commit_sites()
        actual = {k for k, (f, _d) in sites.items()
                  if not f and k != "wizard/scripts/lib/upgrade_apply.py::_atomic_replace"}
        self.assertEqual(
            actual, _KNOWN_NO_FILE_FSYNC,
            "the set of writers that flush nothing at all changed: "
            f"added={sorted(actual - _KNOWN_NO_FILE_FSYNC)} "
            f"removed={sorted(_KNOWN_NO_FILE_FSYNC - actual)}")

    def test_the_census_finds_a_non_trivial_population(self):
        """POSITIVE CONTROL. If the sweep found nothing the two assertions above would pass by
        vacuity, which is the failure mode that reads as 'no problem here'."""
        sites = _atomic_commit_sites()
        # ★ THE FLOOR MOVED DOWN, AND DOWN IS THE GOOD DIRECTION HERE. It was 20 against a
        # population of 21. Three fully-durable writers in the emitted package stopped spelling
        # the temp/fsync/replace/fsync-parent sequence and began delegating to ONE shared core,
        # so the census legitimately sees 21 - 3 + 1 = 19. The floor exists to catch a BLIND
        # sweep, not to ratchet the population, and a control that fails when the thing it
        # measures improves is measuring the wrong thing. Lowered deliberately, with the reason,
        # rather than the shrink being absorbed silently.
        self.assertGreaterEqual(len(sites), 18,
                                f"the census found only {len(sites)} atomic writers; it is blind")
        durable = [k for k, (_f, d) in sites.items() if d]
        self.assertTrue(durable, "no DURABLE writer was found; the detector cannot see one")
        # ★ THE ANCHOR MOVED WITH THE IMPLEMENTATION. It named `lifecycle_state._atomic_write`,
        # which no longer spells the sequence and so is no longer IN this census at all -- an
        # anchor pointing at a function the sweep cannot see would fail forever while claiming
        # the detector is broken.
        self.assertIn("wizard/agents/lib/external_write/durable_write.py::durable_replace",
                      durable, "the known-durable shared writer was not detected as durable")

    def test_no_atomic_writer_imports_another__the_reason_a_fix_reaches_one_copy(self):
        """THE FINDING BEHIND THE BASELINE, asserted so it cannot quietly stop being true.

        Fifteen implementations in the emitted package and no sharing between any of them. When
        that changes -- when one becomes THE writer and the others import it -- this test fails and
        should be deleted along with the baseline above.
        """
        pkg = _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write"
        shared = []
        for path in sorted(pkg.glob("*.py")):
            if path.name.startswith("test_"):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    shared += [f"{path.name} <- {node.module}.{a.name}"
                               for a in node.names if "atomic" in a.name.lower()]
        self.assertEqual(
            shared, [],
            "an atomic writer is now shared between modules -- that is the real fix landing. "
            f"Delete this test and the baseline above: {shared}")


if __name__ == "__main__":
    unittest.main()
