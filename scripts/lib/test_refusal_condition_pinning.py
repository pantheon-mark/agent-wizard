"""A test that asserts a write-gate refusal must say WHICH refusal it got.

WHY THIS EXISTS. A safety test whose only assertion is "the gate refused" keeps
passing when the refusal moves to a different gate. That is not hypothetical: a
contract change that adds a REQUIRED parameter makes every call that omits it
refuse for the new missing-parameter reason, *before* reaching the condition the
test was written to protect. The test still refuses, still passes, and no longer
guards anything. The failure is silent by construction -- the sibling tests that
break LOUDLY (a stale call raising `TypeError`) are the safe ones.

So this is not a style rule about assertion strength. It closes the one failure
mode in this family that no other gate can see: the gate got stricter, every
suite stayed green, and the property under test stopped being tested.

WHAT COUNTS AS PINNING. Every refusal the gate emits carries a stable token in
`detail[write_gate.REFUSAL_CONDITION_KEY]` naming the ONE condition that produced
it, and the ledger decode path adds a second token for its own family. A function
that asserts a refusal must therefore also make an EQUALITY assertion that either
reads that key or names one of the declared conditions -- as the constant or as
the token it declares. Both the `unittest` idiom and a plain `assert` count.
`assertIn` over the reason prose does not, and deliberately so: the reason is a
sentence, the tokens are values, and two of the declared tokens are string
prefixes of each other, so substring matching cannot tell them apart. Nor does
`!=`, which rules one token out and names none.

THE BOUND, STATED PLAINLY. This is a structural check over the test corpus's AST.
It establishes that a pinning assertion is PRESENT in the same function -- not that
the pinned token is the right one for the property the test names. Nothing static
can know that. It is aimed squarely at the silent-vacuity mode above, where the
assertion is absent altogether, and it does not claim to catch a wrong pin.
Someone determined to satisfy it without meaning it can write
`assertEqual(TOKEN, TOKEN)`; that is a deliberate act, not the accident this
catches.
"""

import ast
import sys
import unittest
from pathlib import Path

# Single-home: import from wizard/agents/lib/external_write (canonical location).
_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import write_gate  # noqa: E402

# The two families of typed refusal token, resolved from the gate module's own
# namespace rather than re-spelled here. A token added there joins this check by
# being declared, which is the only way a new condition can be covered without
# someone remembering to update a list.
_CONDITION_CONSTANT_NAMES = frozenset(
    name for name in dir(write_gate)
    if name.startswith("CONDITION_") or name.startswith("LEDGER_REFUSAL_"))

# The key under which the primary token is filed. Read from the module, so a test
# may spell it either as the constant or as the value the constant declares --
# both are the same single source, and neither is re-spelled in this file.
_CONDITION_KEY_NAME = "REFUSAL_CONDITION_KEY"
_CONDITION_KEY_VALUE = write_gate.REFUSAL_CONDITION_KEY

# The VALUES those constants declare. A test that compares against the literal
# token has still said which condition it got, which is the property checked here.
# Spelling it as the constant instead is a separate discipline with its own
# enforcement; flagging a literal here would fail tests that fully satisfy this
# check's own stated property, and a check that over-refuses is not a stricter
# check -- it is a wrong one.
_CONDITION_VALUES = frozenset(
    getattr(write_gate, name) for name in _CONDITION_CONSTANT_NAMES
    if isinstance(getattr(write_gate, name), str))

# Equality-family assertions only. `assertIn` is excluded on purpose (see the
# module docstring): it is substring matching, which is what the tokens exist to
# replace. `assertNotEqual` is excluded because ruling one token out does not say
# which one was received.
_EQUALITY_ASSERTIONS = frozenset((
    "assertEqual", "assertIs", "assertCountEqual", "assertSetEqual",
    "assertDictEqual", "assertListEqual", "assertTupleEqual"))

# The corpus this check quantifies over: the toolkit's own tests and the emitted
# library's tests. Released foundation bundles are deliberately OUT of scope --
# they are frozen snapshots of an already-shipped version, and rewriting one
# would be editing a release.
_SCANNED_DIRS = (
    _REPO_ROOT / "wizard" / "scripts" / "lib",
    _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write",
)


def _trailing_name(node):
    """`x` -> 'x'; `a.b.x` -> 'x'; anything else -> None.

    Matching the trailing segment is what lets a test reach a constant either
    bare or through its module alias without this check caring which import
    style the file uses.
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _subscript_key(node):
    """The key expression of a subscript, across the 3.8/3.9+ AST shapes."""
    key = node.slice
    if key.__class__.__name__ == "Index":  # pre-3.9 wrapper, gone in 3.9+
        key = getattr(key, "value", key)
    return key


def _reads_the_condition_key(node):
    """True if `node` is `<mapping>[KEY]` or `<mapping>.get(KEY)` for the
    condition key -- spelled as the constant or as the value it declares."""
    key = None
    if isinstance(node, ast.Subscript):
        key = _subscript_key(node)
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get" and node.args):
        key = node.args[0]
    if key is None:
        return False
    if _trailing_name(key) == _CONDITION_KEY_NAME:
        return True
    return isinstance(key, ast.Constant) and key.value == _CONDITION_KEY_VALUE


def _is_false_literal(node):
    return isinstance(node, ast.Constant) and node.value is False


def _names_a_condition(node):
    """True if `node` names one of the declared refusal conditions -- as the
    constant, or as the literal token that constant declares."""
    if _trailing_name(node) in _CONDITION_CONSTANT_NAMES:
        return True
    return isinstance(node, ast.Constant) and node.value in _CONDITION_VALUES


def _bare_assert_is_a_refusal(test):
    """True if a plain `assert` statement's expression asserts a REFUSAL.

    Covers `assert d.permitted is False`, `== False`, and `assert not d.permitted`.
    The unittest idiom is not the only one in this ecosystem -- an operator project
    running the emitted gate writes plain asserts -- and a check that cannot see a
    whole idiom is blind in exactly the way this module exists to prevent.
    """
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _trailing_name(test.operand) == "permitted"
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        if not isinstance(test.ops[0], (ast.Is, ast.Eq)):
            return False
        left, right = test.left, test.comparators[0]
        return ((_trailing_name(left) == "permitted" and _is_false_literal(right))
                or (_trailing_name(right) == "permitted" and _is_false_literal(left)))
    return False


def _bare_assert_pins(test):
    """True if a plain `assert` statement's expression identifies WHICH condition.

    Equality only. `!=` rules one token out and names none, so it does not pin --
    the same reason `assertNotEqual` is excluded above.
    """
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
        return False
    if not isinstance(test.ops[0], (ast.Is, ast.Eq)):
        return False
    for side in (test.left, test.comparators[0]):
        for inner in ast.walk(side):
            if _names_a_condition(inner):
                return True
            if _reads_the_condition_key(inner):
                return True
    return False


def refusal_assertion_lines(func):
    """Lines in `func` asserting that a gate decision REFUSED.

    Joins on `GateDecision.permitted`, the field the gate declares, rather than
    on anything about how the local variable holding the decision is named.
    """
    lines = []
    for node in ast.walk(func):
        if isinstance(node, ast.Assert) and _bare_assert_is_a_refusal(node.test):
            lines.append(node.lineno)
            continue
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        method, args = node.func.attr, node.args
        if method == "assertFalse" and args and _trailing_name(args[0]) == "permitted":
            lines.append(node.lineno)
        elif method in ("assertIs", "assertEqual") and len(args) >= 2:
            first, second = args[0], args[1]
            if ((_trailing_name(first) == "permitted" and _is_false_literal(second))
                    or (_trailing_name(second) == "permitted" and _is_false_literal(first))):
                lines.append(node.lineno)
    return sorted(lines)


def hands_the_condition_to_its_caller(func):
    """True if `func` RETURNS the refusal condition rather than asserting it.

    A shared helper that runs the gate and returns the token is not ducking the
    question -- it is moving it one frame up, to the test that knows which
    condition its own case should produce. That pattern is in use here and is
    stronger than a per-helper assertion, because one caller can pin a whole
    ordered list of conditions in a single equality.

    THE BOUND: this check does not follow the returned value to the call site,
    so it establishes that the helper hands the token over, not that somebody
    catches it. Returning the reason PROSE does not satisfy it -- prose is the
    thing the tokens replaced.
    """
    for node in ast.walk(func):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        for inner in ast.walk(node.value):
            if _reads_the_condition_key(inner):
                return True
    return False


def pins_the_condition(func):
    """True if `func` makes an equality-family assertion that identifies WHICH
    refusal condition was received, or hands that token to its caller."""
    if hands_the_condition_to_its_caller(func):
        return True
    for node in ast.walk(func):
        if isinstance(node, ast.Assert) and _bare_assert_pins(node.test):
            return True
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _EQUALITY_ASSERTIONS:
            continue
        operands = list(node.args) + [kw.value for kw in node.keywords]
        for operand in operands:
            for inner in ast.walk(operand):
                if _names_a_condition(inner):
                    return True
                if _reads_the_condition_key(inner):
                    return True
    return False


def unpinned_refusal_assertions(paths):
    """[(path, function name, first refusal-assertion line)] for every function
    that asserts a refusal without saying which one."""
    offenders = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            lines = refusal_assertion_lines(func)
            if lines and not pins_the_condition(func):
                offenders.append((path, func.name, lines[0]))
    return offenders


def _corpus():
    return sorted(p for d in _SCANNED_DIRS for p in d.glob("test_*.py"))


class DetectorTests(unittest.TestCase):
    """The detector's own positive and negative controls.

    Without these, a corpus sweep that finds nothing is indistinguishable from a
    detector that cannot find anything -- the same vacuous green this whole check
    exists to rule out.
    """

    def _func(self, source):
        return ast.parse(source).body[0]

    WEAK = (
        "def test_it(self):\n"
        "    decision = evaluate_write_gate(op, target=LIVE_TARGET)\n"
        "    self.assertFalse(decision.permitted)\n")

    def test_POSITIVE_CONTROL_a_bare_refusal_assertion_is_detected(self):
        func = self._func(self.WEAK)
        self.assertEqual(refusal_assertion_lines(func), [3])
        self.assertFalse(pins_the_condition(func))

    def test_the_permitted_field_is_what_marks_a_refusal_assertion(self):
        """NEGATIVE CONTROL: a function asserting something else entirely is not
        swept in, so the corpus result is not just 'every test'."""
        func = self._func("def test_it(self):\n    self.assertFalse(x.enabled)\n")
        self.assertEqual(refusal_assertion_lines(func), [])

    def test_a_permit_assertion_is_not_a_refusal_assertion(self):
        func = self._func("def test_it(self):\n    self.assertTrue(d.permitted)\n")
        self.assertEqual(refusal_assertion_lines(func), [])

    def test_assertIs_False_and_assertEqual_False_are_refusal_assertions_too(self):
        """Both argument orders, so the shape is not evaded by writing it
        backwards."""
        for source in (
                "def t(self):\n    self.assertIs(d.permitted, False)\n",
                "def t(self):\n    self.assertEqual(d.permitted, False)\n",
                "def t(self):\n    self.assertIs(False, d.permitted)\n"):
            with self.subTest(source=source):
                self.assertEqual(refusal_assertion_lines(self._func(source)), [2])

    def test_pinning_by_the_key_constant_satisfies_the_check(self):
        func = self._func(
            "def t(self):\n"
            "    self.assertFalse(d.permitted)\n"
            "    self.assertEqual(d.refusal.detail[wg.REFUSAL_CONDITION_KEY],\n"
            "                     wg.CONDITION_TARGET_ABSENT)\n")
        self.assertTrue(pins_the_condition(func))

    def test_pinning_by_the_keys_declared_value_satisfies_the_check(self):
        func = self._func(
            "def t(self):\n"
            "    self.assertFalse(d.permitted)\n"
            "    self.assertEqual(d.refusal.detail[%r], wg.CONDITION_TARGET_ABSENT)\n"
            % (_CONDITION_KEY_VALUE,))
        self.assertTrue(pins_the_condition(func))

    def test_pinning_a_ledger_family_token_satisfies_the_check(self):
        func = self._func(
            "def t(self):\n"
            "    self.assertFalse(d.permitted)\n"
            "    self.assertEqual(d.refusal.detail['ledger_condition'],\n"
            "                     wg.LEDGER_REFUSAL_UNPARSEABLE)\n")
        self.assertTrue(pins_the_condition(func))

    def test_a_SUBSTRING_match_on_the_reason_prose_does_NOT_count(self):
        """The exact shape that let a refusal move gates unnoticed."""
        func = self._func(
            "def t(self):\n"
            "    self.assertFalse(d.permitted)\n"
            "    self.assertIn('paused', d.refusal.detail['reason'])\n")
        self.assertTrue(refusal_assertion_lines(func))
        self.assertFalse(pins_the_condition(func))

    def test_merely_MENTIONING_a_token_outside_an_equality_assertion_does_not_count(self):
        func = self._func(
            "def t(self):\n"
            "    expected = wg.CONDITION_TARGET_ABSENT\n"
            "    self.assertFalse(d.permitted)\n")
        self.assertFalse(pins_the_condition(func))

    def test_asserting_NOT_a_token_does_not_say_which_one_was_received(self):
        func = self._func(
            "def t(self):\n"
            "    self.assertFalse(d.permitted)\n"
            "    self.assertNotEqual(d.refusal.detail[wg.REFUSAL_CONDITION_KEY],\n"
            "                        wg.CONDITION_TARGET_ABSENT)\n")
        self.assertFalse(pins_the_condition(func))

    def test_a_helper_that_RETURNS_the_token_has_handed_the_pin_upward(self):
        func = self._func(
            "def _refusal(self, **kw):\n"
            "    d = wg.evaluate_write_gate(op, **kw)\n"
            "    self.assertFalse(d.permitted)\n"
            "    return d.refusal.detail[wg.REFUSAL_CONDITION_KEY]\n")
        self.assertTrue(refusal_assertion_lines(func))
        self.assertTrue(hands_the_condition_to_its_caller(func))
        self.assertTrue(pins_the_condition(func))

    def test_a_helper_that_returns_only_the_reason_PROSE_has_not(self):
        """The discriminating half of the pair above: same shape, and what it
        hands back cannot tell two refusals apart."""
        func = self._func(
            "def _reason(self, ds):\n"
            "    d = _gate(ds)\n"
            "    self.assertFalse(d.permitted)\n"
            "    return d.refusal.detail['reason']\n")
        self.assertTrue(refusal_assertion_lines(func))
        self.assertFalse(hands_the_condition_to_its_caller(func))
        self.assertFalse(pins_the_condition(func))

    # ---- the plain-`assert` idiom -------------------------------------------
    # These shapes are taken from a real project running the emitted gate, not
    # invented here: that is where the idiom actually occurs, and a fixture
    # written to match this file's own assumptions could not have revealed it.

    def test_POSITIVE_CONTROL_a_bare_assert_refusal_is_detected(self):
        for source in (
                "def t(self):\n    assert d.permitted is False\n",
                "def t(self):\n    assert d.permitted == False\n",
                "def t(self):\n    assert not d.permitted\n",
                "def t(self):\n    assert d.permitted is False, 'live must be refused'\n"):
            with self.subTest(source=source):
                self.assertEqual(refusal_assertion_lines(self._func(source)), [2])

    def test_a_bare_assert_permit_is_not_a_refusal(self):
        """NEGATIVE CONTROL for the shape above."""
        for source in ("def t(self):\n    assert d.permitted is True\n",
                       "def t(self):\n    assert d.permitted\n"):
            with self.subTest(source=source):
                self.assertEqual(refusal_assertion_lines(self._func(source)), [])

    def test_a_bare_assert_on_the_condition_pins_it(self):
        func = self._func(
            "def t(self):\n"
            "    assert d.permitted is False\n"
            "    assert _refusal_condition(d) == wg.CONDITION_CAPABILITY_NOT_ACCEPTED\n")
        self.assertTrue(refusal_assertion_lines(func))
        self.assertTrue(pins_the_condition(func))

    def test_a_bare_assert_that_only_rules_a_condition_OUT_does_not_pin(self):
        """The discriminating case, and it is live in a real project: asserting
        the refusal was NOT some particular condition still names none of them."""
        func = self._func(
            "def t(self):\n"
            "    assert d.permitted is False\n"
            "    assert _refusal_condition(d) != wg.CONDITION_CAPABILITY_IDENTITY_ABSENT\n")
        self.assertTrue(refusal_assertion_lines(func))
        self.assertFalse(pins_the_condition(func))

    def test_the_declared_token_set_is_read_from_the_gate_and_is_not_empty(self):
        """A token set that came back empty would make every pin unrecognisable
        and every function an offender -- loud, but for the wrong reason."""
        self.assertIn("CONDITION_TARGET_ABSENT", _CONDITION_CONSTANT_NAMES)
        self.assertIn("LEDGER_REFUSAL_UNPARSEABLE", _CONDITION_CONSTANT_NAMES)
        self.assertGreater(len(_CONDITION_CONSTANT_NAMES), 20)


class CorpusTests(unittest.TestCase):

    def test_the_corpus_is_non_empty_and_contains_refusal_assertions(self):
        """POSITIVE CONTROL for the sweep below. `Ran 0 files -- clean` is a
        vacuous pass, so the sweep's zero has to be a measured zero."""
        corpus = _corpus()
        self.assertGreater(len(corpus), 100, "corpus glob found almost nothing")
        total = sum(len(refusal_assertion_lines(func))
                    for path in corpus
                    for func in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                    if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)))
        self.assertGreater(total, 50,
                           "the sweep found hardly any refusal assertions to check")

    def test_every_refusal_assertion_says_WHICH_refusal_it_got(self):
        offenders = unpinned_refusal_assertions(_corpus())
        if offenders:
            listing = "\n".join(
                "  %s:%d  %s" % (p.relative_to(_REPO_ROOT), line, name)
                for p, name, line in offenders)
            self.fail(
                "%d function(s) assert that the write gate refused without "
                "asserting WHICH condition refused. Such a test keeps passing "
                "when the refusal moves to a different gate, which is how a "
                "safety test stops guarding its property in silence. Add an "
                "equality assertion on "
                "detail[write_gate.REFUSAL_CONDITION_KEY] (or the ledger "
                "family's own token):\n%s" % (len(offenders), listing))


if __name__ == "__main__":
    unittest.main()
