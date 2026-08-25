"""One lock module, one `UpgradeLockBusy` class -- pinned, because the tree allows two.

`wizard/scripts/` and `wizard/scripts/lib/` are BOTH on `sys.path`, so `lib/upgrade_lock.py` is
importable as `lib.upgrade_lock` AND as `upgrade_lock`. Those are two module objects holding two
distinct exception classes, neither a subclass of the other -- so an `except` written against one
silently fails to catch the other.

WHY THIS IS PINNED RATHER THAN MERELY NOTED. There are two acquisition sites for this lock:
`lib/run_upgrade.py` (phase bodies) and `wizard_upgrade.py` (the emit-or-skip region). If they
reach the module by different names, the SAME error name means two types. The next obvious
improvement to this area is catching the busy error to replace an operator-facing traceback with a
sentence -- and under two identities that catch would cover only half the raises, silently. That is
a trap laid in the path of the fix, which is exactly the kind this project pins structurally.

This test reads the IMPORT STATEMENTS by `ast` rather than importing and comparing objects: once a
test process has imported both spellings, `sys.modules` holds both and a runtime comparison says
what the test itself caused. The source is the thing that decides.
"""

import ast
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
_ACQUIRERS = ("wizard_upgrade.py", "lib/run_upgrade.py")


def _upgrade_lock_import_names(path: Path):
    """Every module name this file imports `upgrade_lock` symbols FROM."""
    out = []
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.ImportFrom) and n.module and n.module.endswith("upgrade_lock"):
            out.append(n.module)
        elif isinstance(n, ast.Import):
            out.extend(a.name for a in n.names if a.name.endswith("upgrade_lock"))
    return out


class TheLockHasOneModuleIdentity(unittest.TestCase):

    def test_every_acquirer_imports_the_lock_by_the_SAME_module_name(self):
        seen = {}
        for rel in _ACQUIRERS:
            names = _upgrade_lock_import_names(_SCRIPTS / rel)
            self.assertTrue(names, f"POSITIVE CONTROL: {rel} must import the lock at all")
            seen[rel] = sorted(set(names))
        distinct = {n for names in seen.values() for n in names}
        self.assertEqual(
            len(distinct), 1,
            "the lock is imported under more than one module name, so `UpgradeLockBusy` is more "
            f"than one class and an `except` on one will not catch the other: {seen}")

    def test_the_two_spellings_really_are_different_classes(self):
        """The premise. Without it the test above is a style rule rather than a safety one."""
        import sys
        for p in (str(_SCRIPTS), str(_SCRIPTS / "lib")):
            if p not in sys.path:
                sys.path.insert(0, p)
        from upgrade_lock import UpgradeLockBusy as Flat
        from lib.upgrade_lock import UpgradeLockBusy as Pkg
        self.assertIsNot(Flat, Pkg, "if these ever become one object the pin above is unnecessary")
        self.assertFalse(issubclass(Flat, Pkg))
        self.assertFalse(issubclass(Pkg, Flat))


if __name__ == "__main__":
    unittest.main()
