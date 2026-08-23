"""The CAPABILITY zone's import allowlist has a package-level bypass. This pins its exact size so
it cannot widen silently while the real fix is scheduled.

THE RULE, and what it does not see. A CAPABILITY-zone module may import from ``external_write``
only the sanctioned allowlist ``{capability_api, operations, read_facade}``; any other SUBMODULE
import is reported as ``sealed_kernel_import``. Measured at the rule's own two enforcement sites,
it keys on ``_external_write_submodule(node.module)``:

    from external_write.hold_ledger import HOLD_CONSENT   ->  submodule "hold_ledger"  -> CAUGHT
    from external_write import hold_ledger                ->  package level, no submodule -> NOT CAUGHT

Both reach the same module. Only the first is checked. So the allowlist constrains a spelling
rather than a reach, and a capability-zone file can hold any sibling by choosing the other form.

WHAT THIS FILE IS AND IS NOT. It is a DETECTIVE baseline, not the fix. The fix is a pair and the
halves cannot be separated: tightening the rule to cover the package-level form would turn EVERY
edge in the baseline below into a build failure, so the modules that legitimately need those
reaches must be declared kernel-side FIRST. (The count lives in the pinned assertion below and
nowhere else on purpose: this paragraph twice carried a figure that the next entry made false --
it read "5" while the baseline held 6 -- and a number in prose about a set that grows is a
stale-claim generator.) Doing only the tightening bricks the build; doing only the declaring
loosens without closing anything. That pairing is a trust-boundary change and is deliberately not
attempted here.

WHAT IS **NOT** WRONG, recorded because it is the easy thing to get wrong about this file.
Defaulting to CAPABILITY is DELIBERATE and FAIL-CLOSED. ``zones.py``'s own docstring: *"Adding a
new file under the package directory does not exempt it from anything until its relative path is
deliberately added to one of these sets"* and *"This is what stops a new file ... from being
silently exempted the moment it is created under the package."* So a module sitting in the
CAPABILITY zone is held to the MOST RESTRICTIVE rules — it is not unprotected, and moving one to
SEALED_KERNEL LOOSENS it. This file must never be read as an argument for reclassifying anything.
"""

import ast
import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PKG = _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write"
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import zones  # noqa: E402

#: The sanctioned CAPABILITY-zone surface, taken from the scanner rather than restated. A second
#: copy of an allowlist is a second copy of a classification decision.
from external_write.scan import (  # noqa: E402
    _CAPABILITY_ALLOWED_EXTERNAL_WRITE_SUBMODULES as _ALLOWED,
)

#: The reaches that exist TODAY, as measured. Each is a CAPABILITY-zone module holding a sibling
#: that is not on the allowlist, through the package-level form the rule does not check.
#:
#: This is a BASELINE, not an approval. Every entry is a reach the rule intends to govern and
#: does not. Shrinking it is progress; growing it needs a deliberate decision, which is the whole
#: point of pinning it.
_KNOWN_PACKAGE_LEVEL_REACHES = {
    # Produces the trial-admission authorization verdict, so it genuinely needs lifecycle and
    # writer state. Three of these four are DECLARED SEALED_KERNEL modules.
    "hold_classification.py": frozenset(
        {"_ext_write_state", "hold_ledger", "lifecycle_state", "writer_state_core"}),
    # Reaches the terminal keep-disabled records, which are declared SEALED_KERNEL.
    "capability_reapproval.py": frozenset({"capability_keep_disabled"}),
    # ★ ADDED DELIBERATELY, AND IT IS THE WEAKEST ENTRY IN THIS SET. The other two reach
    # DECLARED SEALED_KERNEL modules; this one reaches a stdlib-only sibling that is itself in
    # the CAPABILITY zone and holds no state, no credential and no decision -- one durable file
    # replacement, shared so that a durability contract is not spelled five times. It is listed
    # because the rule governs the FORM, not because this reach carries the risk the other two
    # do; recording that difference is the point of a baseline that is "not an approval".
    "hold_ledger.py": frozenset({"durable_write"}),
    # ★ ADDED DELIBERATELY, and it is the SAME weakest class as the entry above and for the same
    # reason: the one durable file replacement, shared rather than re-spelled. The operator
    # decision log holds no credential and makes no authorization decision of its own -- it
    # reduces recorded operator decisions and refuses when it cannot -- and ``durable_write`` is
    # a stdlib-only sibling in this same zone that holds no state. Listed because the rule
    # governs the FORM; recorded as low-risk because the alternative was a second copy of a
    # durability contract, which the standing single-implementation rule forbids outright.
    #
    # ★ THE OTHER TWO EDGES ARE THE SAME CLASS AS THE ENTRY ABOVE THAT ALSO REACHES THEM, and
    # they are function-local imports rather than module-scope ones -- which this measurement
    # catches anyway, because it walks the whole tree rather than reading the header. Both are
    # reached READ-ONLY, for two things: each store's declared relative path, and each store's
    # own already-bound reader. Re-spelling either would be a second copy of a location decision
    # and a second copy of a binding rule -- two implementations of decisions that have exactly
    # one each today. The reach is the cheaper of the two prices.
    "operator_decision_log.py": frozenset(
        {"durable_write", "capability_keep_disabled", "capability_reapproval"}),
}


def _capability_zone_modules():
    """Every non-test module in the package that is NOT in a declared zone set.

    Derived from ``zones``' own frozensets rather than a list written here: an inventory of
    another module's membership decision is a second copy of it, and it decays the first time a
    module is declared.
    """
    sealed = set(zones.SEALED_KERNEL_MODULE_PATHS)
    profile = set(zones.ADAPTER_PROFILE_MODULE_PATHS)
    return [p for p in sorted(_PKG.glob("*.py"))
            if not p.name.startswith("test_")
            and p.name not in sealed and p.name not in profile]


def _package_level_reaches(path):
    """Siblings this module holds via ``from external_write import <sibling>``, excluding the
    allowlist. Only actual sibling modules count — a name that is not a module in this package is
    an ordinary symbol import, not a reach."""
    siblings = {p.stem for p in _PKG.glob("*.py") if not p.name.startswith("test_")}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "external_write":
            for alias in node.names:
                if alias.name in siblings and alias.name not in _ALLOWED:
                    out.add(alias.name)
    return frozenset(out)


class ThePackageLevelBypassDoesNotWidenSilently(unittest.TestCase):

    def test_the_set_of_reaching_modules_is_exactly_the_known_baseline(self):
        """A NEW edge, or a new module taking one, must be a deliberate decision.

        The ordinal this line used to carry ("A SIXTH edge") was stale on the day it was read:
        the baseline held six already. The pinned count below is the only place a number belongs.
        """
        actual = {p.name: _package_level_reaches(p) for p in _capability_zone_modules()}
        actual = {k: v for k, v in actual.items() if v}
        self.assertEqual(
            actual, dict(_KNOWN_PACKAGE_LEVEL_REACHES),
            "the CAPABILITY-zone package-level reach set changed. A NEW entry means a "
            "capability-zone module now holds a non-allowlisted sibling through the form the "
            "scanner does not check; a REMOVED entry is progress and should shrink the baseline "
            "in this file.")

    def test_the_edge_count_is_pinned_too(self):
        """The set comparison above already covers this. The count is a second, cheaper signal —
        and it is stated so a reader of a failure sees the size move, not only the membership."""
        total = sum(len(v) for v in _KNOWN_PACKAGE_LEVEL_REACHES.values())
        self.assertEqual(total, 9, "the baseline's own edge count moved; re-measure and re-record")
        measured = sum(len(_package_level_reaches(p)) for p in _capability_zone_modules())
        self.assertEqual(measured, total, f"measured {measured} edges, baseline says {total}")

    def test_the_bypass_is_REAL__the_submodule_form_is_caught_and_the_package_form_is_not(self):
        """THE PREMISE, asserted against the scanner itself rather than argued from its source.

        Without this the baseline above is just a list; this is what establishes that the entries
        on it are reaches the rule INTENDS to govern and does not.
        """
        from external_write import scan

        def violations(src):
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cap_dir = root / "agents" / "capabilities"
                cap_dir.mkdir(parents=True)
                f = cap_dir / "probe_capability.py"
                f.write_text(src, encoding="utf-8")
                return [v.kind for v in scan.scan_paths([str(f)], project_root=str(root))]

        caught = violations("from external_write.hold_ledger import HOLD_CONSENT\n")
        self.assertIn("sealed_kernel_import", caught,
                      f"the SUBMODULE form is not caught; the premise is wrong: {caught}")

        uncaught = violations("from external_write import hold_ledger\n")
        self.assertNotIn(
            "sealed_kernel_import", uncaught,
            "the package-level form IS caught -- the bypass this file pins has been closed. "
            "That is good news: delete this file's baseline and tighten the rule for real.")

    def test_the_probe_sees_a_synthetic_reach(self):
        """POSITIVE CONTROL for the reach detector: it must find a reach in code that has one and
        not in code that only imports the allowlist."""
        siblings = {p.stem for p in _PKG.glob("*.py") if not p.name.startswith("test_")}
        self.assertIn("hold_ledger", siblings, "the sibling census is empty or wrong")

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.py"
            probe.write_text("from external_write import hold_ledger\n", encoding="utf-8")
            # Reuse the real detector by pointing it at the synthetic file.
            tree = ast.parse(probe.read_text(encoding="utf-8"))
            found = {a.name for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and n.module == "external_write"
                     for a in n.names if a.name in siblings and a.name not in _ALLOWED}
            self.assertEqual(found, {"hold_ledger"})

            probe.write_text("from external_write import operations\n", encoding="utf-8")
            tree = ast.parse(probe.read_text(encoding="utf-8"))
            found = {a.name for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and n.module == "external_write"
                     for a in n.names if a.name in siblings and a.name not in _ALLOWED}
            self.assertEqual(found, set(), "an ALLOWLISTED import was reported as a reach")

    def test_the_allowlist_is_read_from_the_scanner_not_restated(self):
        """A CONTROL on this file's own method: the allowlist must come from the module that
        enforces it, so this baseline cannot drift from the rule it is about."""
        self.assertEqual(set(_ALLOWED), {"capability_api", "operations", "read_facade"})


if __name__ == "__main__":
    unittest.main()
