"""The three hold-class names must be spelled in exactly ONE module.

``HOLD_CONSENT`` / ``HOLD_INTEGRITY`` / ``HOLD_UNKNOWN`` are the vocabulary that BOTH
authorization-affecting consumers key on: the ledger validates every event's ``hold_class``
against them, and the trial classifier returns them as its verdict. A second spelling of that
vocabulary is the "two paths that must agree" shape at an authorization surface -- and this one is
worse than the usual case, because the two definitions AGREE TODAY. Agreement is what makes a
duplicate invisible: it drifts only when someone renames one, and then two readers disagree about
what a hold IS while every test still passes.

WHY THIS FILE EXISTS RATHER THAN A COMMENT. ``hold_ledger.py`` already carried the comment --
verbatim: *"A hold's class. Imported by name from the classifier rather than re-spelled: a second
vocabulary for one concept is how two readers come to disagree."* -- directly above three lines
that re-spelled them, with no import anywhere in the module. **The rule was written down and not
enforced, so what shipped was a false claim about the code sitting on top of the code.** A comment
cannot hold this invariant; a test can.

DIRECTION, and it is deliberately the OPPOSITE of what that comment named. ``hold_ledger``
imports nothing from this package -- its module-scope closure is itself -- so it is the leaf, and
it is also where ``_HOLD_CLASSES`` validates every event. Making the leaf the source is cycle-free
by construction. Pointing the import the other way, as the comment said, would make the module
that owns the journal depend on the module that classifies queue entries.
"""

import ast
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PKG = _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write"

_HOLD_CLASS_NAMES = ("HOLD_CONSENT", "HOLD_INTEGRITY", "HOLD_UNKNOWN")

#: Where the vocabulary is allowed to be spelled. The leaf module -- see the docstring.
_OWNER = "hold_ledger.py"


def _module_scope_definitions(name):
    """Every module-scope ``<name> = "<string literal>"`` across the emitted package, by file.

    ★ ONLY STRING-LITERAL BINDINGS COUNT, and that is the invariant stated precisely rather than
    approximately. The standing rule is *"a re-spelled string LITERAL is a defect"* -- what must
    not exist twice is the spelling. ``HOLD_CONSENT = _hold_ledger.HOLD_CONSENT`` is a RE-EXPORT:
    it reads the owner's value, so it cannot drift, and a rename in the owner propagates through
    it. Counting a re-export as a second definition would forbid the very shape that fixes the
    defect, and would leave no legal way for a second module to expose the vocabulary to its own
    callers.

    Module scope only: a function-local of the same name is not a definition of the vocabulary,
    and firing on one would be pressure to rename something harmless.

    Read with ``ast``, not a text search -- "how many places DEFINE this name" is a structural
    question, and a grep would count every USE as well.
    """
    found = {}
    for path in sorted(_PKG.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign):
                if not (isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)):
                    continue  # a re-export or any computed value is not a spelling
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name:
                        found[path.name] = node.value.value
    return found


class TheHoldClassVocabularyHasExactlyOneSpelling(unittest.TestCase):

    def test_each_hold_class_is_defined_in_exactly_one_module(self):
        """THE FINDING. Two modules spell the same three names, and neither imports the other."""
        offenders = {}
        for name in _HOLD_CLASS_NAMES:
            defs = _module_scope_definitions(name)
            if len(defs) > 1:
                offenders[name] = defs
        self.assertEqual(
            offenders, {},
            "a hold-class name is defined in more than one module, so the vocabulary both "
            "authorization consumers key on has two independent spellings: " + repr(offenders))

    def test_the_owner_is_the_module_that_validates_them(self):
        """The single spelling must live in the module that also VALIDATES a hold_class, so the
        definition and its enforcement cannot drift apart."""
        for name in _HOLD_CLASS_NAMES:
            defs = _module_scope_definitions(name)
            self.assertIn(_OWNER, defs,
                          f"{name} is not defined in {_OWNER}: {sorted(defs)}")
        owner_src = (_PKG / _OWNER).read_text(encoding="utf-8")
        self.assertIn("_HOLD_CLASSES", owner_src,
                      f"{_OWNER} does not validate against the vocabulary it owns")

    def test_the_classifier_REACHES_the_vocabulary_through_its_owner(self):
        """Structural, and it is the half a value comparison cannot see: two spellings that AGREE
        pass any equality check. What must hold is that there is only one.

        The classifier may reach the vocabulary either by binding the owner module and reading
        its attributes, or by importing the names. It must NOT bind them to its own literals.
        """
        src = (_PKG / "hold_classification.py").read_text(encoding="utf-8")
        tree = ast.parse(src)

        binds_owner_module = any(
            isinstance(n, ast.ImportFrom) and n.module == "external_write"
            and any(a.name == "hold_ledger" for a in n.names)
            for n in tree.body)
        imports_names = {a.name for n in tree.body if isinstance(n, ast.ImportFrom)
                         for a in n.names} & set(_HOLD_CLASS_NAMES)
        self.assertTrue(
            binds_owner_module or imports_names == set(_HOLD_CLASS_NAMES),
            "hold_classification does not reach the hold-class vocabulary through its owner; "
            "it restates it, which is the defect this file exists to stop")

        # And whatever it exposes must be READ from the owner, never spelled.
        for name in _HOLD_CLASS_NAMES:
            self.assertNotIn(
                "hold_classification.py", _module_scope_definitions(name),
                f"{name} is bound to a string literal in hold_classification")

    def test_the_import_uses_the_PACKAGE_LEVEL_form_the_scanner_permits(self):
        """A submodule import here is a `sealed_kernel_import` violation, not a style nit.

        This module is scanned in the CAPABILITY zone, where the sanctioned external_write
        surface is {capability_api, operations, read_facade} and any other SUBMODULE import is
        the historical bypass shape the rule exists to close. The first version of the
        single-source fix used `from external_write.hold_ledger import ...` and the scanner
        refused it across 8 tests. Pinned here so the correct form is a stated requirement rather
        than something rediscovered from a red suite.
        """
        tree = ast.parse((_PKG / "hold_classification.py").read_text(encoding="utf-8"))
        submodule_imports = [
            n.module for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and n.module
            and n.module.startswith("external_write.")]
        self.assertEqual(
            submodule_imports, [],
            "a CAPABILITY-zone module imported an external_write SUBMODULE, which the scanner "
            f"reports as sealed_kernel_import: {submodule_imports}")

    def test_the_probe_can_SEE_a_duplicate(self):
        """POSITIVE CONTROL. A rule reporting no duplicate is worth nothing unless it can report
        one, so the same analysis is run over synthetic source carrying two definitions."""
        def defs_in(sources, name):
            out = {}
            for fname, text in sources.items():
                for node in ast.parse(text).body:
                    if isinstance(node, ast.Assign):
                        for t in node.targets:
                            if isinstance(t, ast.Name) and t.id == name:
                                out[fname] = getattr(node.value, "value", "?")
            return out

        two = {"a.py": "HOLD_CONSENT = 'consent'\n", "b.py": "HOLD_CONSENT = 'consent'\n"}
        self.assertEqual(len(defs_in(two, "HOLD_CONSENT")), 2,
                         "the analysis cannot see two identical definitions")
        one = {"a.py": "HOLD_CONSENT = 'consent'\n", "b.py": "from a import HOLD_CONSENT\n"}
        self.assertEqual(len(defs_in(one, "HOLD_CONSENT")), 1,
                         "the analysis miscounts an import as a definition")

    def test_a_RE_EXPORT_is_not_counted_as_a_second_spelling(self):
        """POSITIVE CONTROL for the boundary the rule must NOT cross. A re-export reads the
        owner's value, so it cannot drift — counting it would outlaw the shape that fixes the
        defect and leave a second module no legal way to expose the vocabulary."""
        def literal_defs(sources, name):
            out = {}
            for fname, text in sources.items():
                for node in ast.parse(text).body:
                    if isinstance(node, ast.Assign):
                        if not (isinstance(node.value, ast.Constant)
                                and isinstance(node.value.value, str)):
                            continue
                        for t in node.targets:
                            if isinstance(t, ast.Name) and t.id == name:
                                out[fname] = node.value.value
            return out

        reexport = {"owner.py": "HOLD_CONSENT = 'consent'\n",
                    "other.py": "HOLD_CONSENT = _owner.HOLD_CONSENT\n"}
        self.assertEqual(len(literal_defs(reexport, "HOLD_CONSENT")), 1,
                         "a re-export was counted as a second spelling")
        respell = {"owner.py": "HOLD_CONSENT = 'consent'\n",
                   "other.py": "HOLD_CONSENT = 'consent'\n"}
        self.assertEqual(len(literal_defs(respell, "HOLD_CONSENT")), 2,
                         "a genuine re-spelling was not counted")

    def test_a_local_variable_of_the_same_name_is_not_counted(self):
        """POSITIVE CONTROL, other direction: the rule must not fire on something harmless, or it
        would be pressure to rename innocent locals."""
        src = {"m.py": "def f():\n    HOLD_CONSENT = 'consent'\n    return HOLD_CONSENT\n"}
        found = {}
        for fname, text in src.items():
            for node in ast.parse(text).body:      # module scope only
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name) and t.id == "HOLD_CONSENT":
                            found[fname] = 1
        self.assertEqual(found, {}, "a function-local assignment was counted as a definition")


class TheOwnersCommentMustNotDescribeAnImportItDoesNotHave(unittest.TestCase):

    def test_the_comment_does_not_claim_an_import_that_is_absent(self):
        """The specific false claim this unit found: a comment asserting the names are "imported
        by name from the classifier" sitting above three re-spellings, in a module that imports
        nothing from the package at all.

        RETARGETED AT A **LIVE** CLAIM, and the first version is why this paragraph exists. It
        asserted the old wording appears nowhere -- and then failed on the fix, because the
        correction QUOTES the superseded sentence rather than deleting it, which is this
        project's standing convention and the reason its records stay auditable. A rule that
        forbids a string cannot tell a claim from a quotation of a retracted claim.

        So the property is narrowed to the one that matters: the sentence may appear, but not as
        something the module is still asserting. A quotation carries a superseding marker beside
        it; a live claim does not.
        """
        src = (_PKG / _OWNER).read_text(encoding="utf-8")
        tree = ast.parse(src)

        CLAIM = "Imported by name from the classifier"
        has_import = any(
            isinstance(n, ast.ImportFrom)
            and (any(a.name in _HOLD_CLASS_NAMES for a in n.names)
                 or any(a.name == "hold_classification" for a in n.names))
            for n in ast.walk(tree))
        if has_import:
            return  # the claim, if present, is simply true

        # Every line carrying the claim must sit in a comment block that also marks it superseded.
        lines = src.splitlines()
        _SUPERSEDED_MARKERS = ("★", "was false", "stood here", "superseded", "no longer")
        live = []
        for i, line in enumerate(lines):
            if CLAIM not in line:
                continue
            # The surrounding comment block: contiguous comment lines around this one.
            lo = i
            while lo > 0 and lines[lo - 1].lstrip().startswith("#"):
                lo -= 1
            hi = i
            while hi + 1 < len(lines) and lines[hi + 1].lstrip().startswith("#"):
                hi += 1
            block = "\n".join(lines[lo:hi + 1])
            if not any(m in block for m in _SUPERSEDED_MARKERS):
                live.append(i + 1)

        self.assertEqual(
            live, [],
            f"{_OWNER} still ASSERTS that the hold classes are imported from the classifier, "
            f"with no such import present, at line(s) {live}")

    def test_the_live_claim_probe_can_FIRE(self):
        """POSITIVE CONTROL for the retargeted rule above. A rule that accepts a quotation must
        still reject the bare claim, or the retarget has simply switched the test off."""
        CLAIM = "Imported by name from the classifier"
        _SUPERSEDED_MARKERS = ("★", "was false", "stood here", "superseded", "no longer")

        def live_lines(text):
            lines = text.splitlines()
            out = []
            for i, line in enumerate(lines):
                if CLAIM not in line:
                    continue
                lo = i
                while lo > 0 and lines[lo - 1].lstrip().startswith("#"):
                    lo -= 1
                hi = i
                while hi + 1 < len(lines) and lines[hi + 1].lstrip().startswith("#"):
                    hi += 1
                if not any(m in "\n".join(lines[lo:hi + 1]) for m in _SUPERSEDED_MARKERS):
                    out.append(i + 1)
            return out

        bare = f"#: A hold's class. {CLAIM} rather than re-spelled.\nHOLD_CONSENT = 'consent'\n"
        self.assertEqual(live_lines(bare), [1],
                         "the rule does not fire on a bare, unqualified claim")
        quoted = (f"#: ★ THE COMMENT THAT STOOD HERE WAS FALSE. It read: \"{CLAIM} rather than\n"
                  "#: re-spelled.\" No such import existed.\nHOLD_CONSENT = 'consent'\n")
        self.assertEqual(live_lines(quoted), [],
                         "the rule fires on a quotation that is explicitly marked superseded")


if __name__ == "__main__":
    unittest.main()
