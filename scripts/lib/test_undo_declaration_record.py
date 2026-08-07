"""Tests for undo_declaration_record — recording an operator's reviewed answer about an
adapter's undo step.

The property that matters most here is what the module must NOT do. It writes an affirmative
safety declaration, which is the one thing nothing automatic is allowed to decide, so every
test below is a pair: the arm that records and the arm that refuses, differing in exactly one
respect. A single-arm "it refused" assertion cannot tell a token check from a parse failure.

Byte assertions read `encode()`/`read_bytes()` rather than comparing text, so a refusal that
"changed nothing" is a claim about bytes and a line-ending rewrite cannot hide inside it.
"""

import ast
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))

import undo_declaration_record as rec  # noqa: E402
from undo_declaration_migration import (  # noqa: E402
    UNDO_DECLARATION_ATTR, UNDO_DECLARATION_DECLARED, resolve_undo_declaration_site,
)

APPROVAL = "That's an exact restore. Record it as such."


def _module(*, declaration="    UNDO_IS_ABSOLUTE_STATE_RESTORE = False\n",
            second_class=False, registers=True, undo_in_class=True):
    """An adapter module in the shape the emitter produces: a top-level class defining
    ``undo_one``, a module-level ``register_adapter(...)`` call, and the declaration site the
    migration writes."""
    undo = ("    def undo_one(self, unit, undo_ref):\n"
            "        return None\n") if undo_in_class else ""
    text = (
        "from external_write.adapter_registry import register_adapter\n"
        "\n"
        "\n"
        "class InboxLabelsAdapter:\n"
        "    def apply_one(self, unit):\n"
        "        return None\n"
        f"{undo}"
        f"{declaration}"
        "\n"
    )
    if second_class:
        text += (
            "\nclass EstateUpkeepAdapter:\n"
            "    def apply_one(self, unit):\n"
            "        return None\n"
            "    def undo_one(self, unit, undo_ref):\n"
            "        return None\n"
            "    UNDO_IS_ABSOLUTE_STATE_RESTORE = False\n"
            "\n"
        )
    if registers:
        text += "\nregister_adapter('label_change', InboxLabelsAdapter())\n"
        if second_class:
            text += "register_adapter('upkeep', EstateUpkeepAdapter())\n"
    return text


def _declared_value(source, class_name="InboxLabelsAdapter"):
    """The literal the class's OWN declaration holds, read from the AST (never a text match:
    a comment mentioning the attribute must not be able to answer this)."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for stmt in node.body:
                if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == UNDO_DECLARATION_ATTR):
                    return getattr(stmt.value, "value", "<not a literal>")
    return "<absent>"


class RecordsOnTheOperatorsWordsTest(unittest.TestCase):
    def test_the_answer_is_recorded_where_the_shared_resolver_reads_it(self):
        src = _module()
        self.assertIs(_declared_value(src), False)
        res = rec.plan_undo_declaration_record(src, operator_approval=APPROVAL)
        self.assertTrue(res.recorded, res.reason)
        self.assertIs(_declared_value(res.source), True)
        # END STATE, through the SAME resolver the migration and the conformance check use —
        # not an enumeration of what was written.
        site = resolve_undo_declaration_site(ast.parse(res.source), "InboxLabelsAdapter")
        self.assertEqual(site.status, UNDO_DECLARATION_DECLARED)
        self.assertEqual(site.declaring_class, "InboxLabelsAdapter")
        # ... and the operator's words are on disk beside it.
        self.assertIn(APPROVAL, res.source)

    def test_the_runtime_reads_the_recorded_value_off_the_class(self):
        # The claim is about what a runtime attribute lookup sees, so execute the rewritten
        # module and look. A static assertion about the literal cannot establish this.
        res = rec.plan_undo_declaration_record(_module(), operator_approval=APPROVAL)
        self.assertTrue(res.recorded, res.reason)
        body = res.source.replace(
            "from external_write.adapter_registry import register_adapter\n", "")
        ns = {"register_adapter": lambda *a, **k: None}
        exec(compile(body, "<recorded>", "exec"), ns)  # noqa: S102 - fixture, not operator code
        self.assertIs(vars(ns["InboxLabelsAdapter"])[UNDO_DECLARATION_ATTR], True)

    def test_no_operator_words_means_no_change(self):
        src = _module()
        for bad in (None, "", "   ", 0, rec.APPROVAL_PLACEHOLDER,
                    "  " + rec.APPROVAL_PLACEHOLDER + "  "):
            with self.subTest(bad=bad):
                res = rec.plan_undo_declaration_record(src, operator_approval=bad)
                self.assertFalse(res.recorded)
                self.assertEqual(res.source.encode(), src.encode())
                self.assertIs(_declared_value(res.source), False)
        good = rec.plan_undo_declaration_record(src, operator_approval=APPROVAL)
        self.assertTrue(good.recorded, good.reason)

    def test_words_that_merely_quote_the_placeholder_are_accepted(self):
        words = f"Yes — I replaced {rec.APPROVAL_PLACEHOLDER} with mine: it restores exactly."
        res = rec.plan_undo_declaration_record(_module(), operator_approval=words)
        self.assertTrue(res.recorded, res.reason)
        self.assertIn(words, res.source)

    def test_a_multi_line_approval_stays_one_comment_and_the_module_still_parses(self):
        res = rec.plan_undo_declaration_record(
            _module(), operator_approval="It restores exactly.\nI checked the code myself.")
        self.assertTrue(res.recorded, res.reason)
        ast.parse(res.source)  # must not raise
        self.assertIn("It restores exactly. I checked the code myself.", res.source)

    def test_crlf_line_endings_are_preserved_in_the_rewritten_region(self):
        src = _module().replace("\n", "\r\n")
        res = rec.plan_undo_declaration_record(src, operator_approval=APPROVAL)
        self.assertTrue(res.recorded, res.reason)
        raw = res.source.encode()
        self.assertIn(f"{UNDO_DECLARATION_ATTR} = True\r\n".encode(), raw)
        # No bare LF survives anywhere: a rewrite that silently normalised the operator's
        # file to LF is a rewrite of bytes nobody asked to change. Counted, not eyeballed.
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))


class RefusesRatherThanGuessingTest(unittest.TestCase):
    def _unchanged(self, src, **kw):
        res = rec.plan_undo_declaration_record(src, operator_approval=APPROVAL, **kw)
        self.assertFalse(res.recorded, res.reason)
        self.assertEqual(res.source.encode(), src.encode())
        return res

    def test_an_already_affirmative_declaration_is_not_overwritten(self):
        src = _module(declaration="    UNDO_IS_ABSOLUTE_STATE_RESTORE = True\n")
        res = self._unchanged(src)
        self.assertIn("already records", res.reason)
        self.assertIs(_declared_value(res.source), True)

    #: The two diagnoses, and the phrase that belongs to ONE of them only.
    #:
    #: Why this shape. Both branches used to be pinned by `assertIn("Repair:", …)` alone,
    #: and a probe proved that swapping the two branch conditions — so a missing site gets
    #: the superseded diagnosis and vice versa — left the whole suite green. `"Repair:"` has
    #: cardinality >=5 over this function's refusal population and `"upgrade"` appears in
    #: BOTH texts, so neither could tell the branches apart. The question to ask of any
    #: assertion is how many of the outcomes it could have received would satisfy it; for
    #: those two the answer was "most of them".
    #:
    #: These anchors are INTERIM and marked so in place: they are refusal PROSE, because
    #: `RecordResult` carries no typed diagnosis field. When one exists, retarget both at it
    #: and delete this table. Each phrase is asserted present in its own branch AND absent
    #: from the other, so a swap fails in two directions rather than one.
    _DIAGNOSIS = {
        "missing": "no place to record this yet",
        "superseded": "overrides the undo step",
    }

    def _pin_diagnosis(self, reason, expected):
        self.assertIn(self._DIAGNOSIS[expected], reason,
                      f"this branch must give the {expected!r} diagnosis")
        for other, phrase in self._DIAGNOSIS.items():
            if other != expected:
                self.assertNotIn(
                    phrase, reason,
                    f"the {expected!r} branch must not give the {other!r} diagnosis — a "
                    "swap of the two branch conditions is exactly what this catches")

    def test_a_missing_declaration_site_refuses_and_names_the_upgrade(self):
        res = self._unchanged(_module(declaration=""))
        self.assertIn("Repair:", res.reason)
        self.assertIn("upgrade", res.reason)
        self._pin_diagnosis(res.reason, "missing")
        # The class named must be the one that DEFINES undo_one — the class an operator
        # would otherwise go looking at the wrong one of.
        self.assertIn("InboxLabelsAdapter", res.reason)

    def test_a_superseded_declaration_refuses_rather_than_recording_where_it_is_not_read(self):
        # The declaration sits on a base; the registered class OVERRIDES undo_one below it, so
        # the runtime does not honour it. Recording there would look right and change nothing.
        src = (
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "\nclass BaseAdapter:\n"
            "    UNDO_IS_ABSOLUTE_STATE_RESTORE = False\n"
            "    def undo_one(self, unit, undo_ref):\n"
            "        return None\n"
            "\n"
            "\nclass InboxLabelsAdapter(BaseAdapter):\n"
            "    def undo_one(self, unit, undo_ref):\n"
            "        return None\n"
            "\n"
            "\nregister_adapter('label_change', InboxLabelsAdapter())\n"
        )
        res = self._unchanged(src)
        self.assertIn("Repair:", res.reason)
        self._pin_diagnosis(res.reason, "superseded")
        # Both classes are named, and in their own roles: the one carrying the stale claim
        # and the one whose override makes it stale. Naming only one sends the reader to the
        # wrong class, which is the entire point of separating these two diagnoses.
        self.assertIn("BaseAdapter", res.reason)
        self.assertIn("InboxLabelsAdapter", res.reason)

    def test_the_two_diagnoses_share_no_anchor(self):
        """The anchors above are only worth their cost if they are disjoint over the two
        outcomes. Measured here rather than assumed: each branch's own phrase must appear in
        its text and in no other branch's."""
        missing = rec.plan_undo_declaration_record(
            _module(declaration=""), operator_approval=APPROVAL)
        superseded_src = (
            "from external_write.adapter_registry import register_adapter\n"
            "\n\nclass BaseAdapter:\n"
            "    UNDO_IS_ABSOLUTE_STATE_RESTORE = False\n"
            "    def undo_one(self, unit, undo_ref):\n        return None\n"
            "\n\nclass InboxLabelsAdapter(BaseAdapter):\n"
            "    def undo_one(self, unit, undo_ref):\n        return None\n"
            "\n\nregister_adapter('label_change', InboxLabelsAdapter())\n")
        superseded = rec.plan_undo_declaration_record(
            superseded_src, operator_approval=APPROVAL)
        self.assertFalse(missing.recorded)
        self.assertFalse(superseded.recorded)
        self.assertNotEqual(missing.reason, superseded.reason)
        for outcome, expected in ((missing, "missing"), (superseded, "superseded")):
            self._pin_diagnosis(outcome.reason, expected)

    def test_a_non_literal_declaration_is_left_exactly_as_it_is(self):
        # Anchored on the phrase that belongs to THIS branch only. "Repair:" is in 9 of
        # this module's 16 distinct refusal texts (measured with `ast`), so it says a
        # refusal fired and nothing about which; the sibling phrases below are asserted
        # absent so a swapped branch condition fails rather than passing quietly.
        src = _module(declaration="    UNDO_IS_ABSOLUTE_STATE_RESTORE = _decide()\n")
        res = self._unchanged(src)
        self.assertIn("Repair:", res.reason)
        # MEASURED, not assumed: a call-valued assignment is still a plain `Assign`, so it
        # reaches the "holds a value this does not replace" branch and NOT the "not a
        # plain assignment" one this test's name suggests. The weak anchor could not tell
        # those apart; pinning it revealed which branch actually answers.
        self.assertIn("not the safe value this expects to replace", res.reason)
        self.assertIn("<not a literal>", res.reason)
        self.assertNotIn("no place to record this yet", res.reason)
        self.assertNotIn("overrides the undo step", res.reason)
        self.assertNotIn("not a plain assignment", res.reason)

    def test_a_module_that_registers_no_adapter_refuses(self):
        self._unchanged(_module(registers=False))

    def test_an_unparseable_module_refuses(self):
        self._unchanged("class Broken(:\n")

    def test_no_undo_step_in_this_module_refuses(self):
        self._unchanged(_module(undo_in_class=False, declaration=""))

    def test_two_registered_classes_refuse_without_a_named_one_and_record_only_it_with(self):
        # The pair that makes this discriminating. Same module both arms; the ONLY difference
        # is whether the class is named. One operator answer is about ONE undo step, so
        # recording both off it would record a judgment nobody was asked for.
        src = _module(second_class=True)
        ambiguous = self._unchanged(src)
        self.assertIn("InboxLabelsAdapter", ambiguous.reason)
        self.assertIn("EstateUpkeepAdapter", ambiguous.reason)

        named = rec.plan_undo_declaration_record(
            src, operator_approval=APPROVAL, class_name="InboxLabelsAdapter")
        self.assertTrue(named.recorded, named.reason)
        self.assertIs(_declared_value(named.source, "InboxLabelsAdapter"), True)
        self.assertIs(_declared_value(named.source, "EstateUpkeepAdapter"), False)

    def test_a_class_name_that_is_not_a_registered_adapter_refuses(self):
        # A mutation battery showed that removing the membership check still refuses — the
        # site resolver's own "no undo step here" path catches it downstream. So "it refused"
        # does not establish this guard. What the guard contributes is the operator's way
        # OUT: a refusal that names the classes they could have meant. That is what is
        # asserted, and it is what the downstream refusal cannot produce.
        res = self._unchanged(_module(second_class=True), class_name="NotAnAdapter")
        self.assertIn("InboxLabelsAdapter", res.reason)
        self.assertIn("EstateUpkeepAdapter", res.reason)
        self.assertIn("Repair:", res.reason)
        # ...and it is THIS branch's refusal, not the sibling that also names both
        # classes: the ambiguous-module one, which fires when no class is named at all.
        # Naming both classes is common to the two, so it cannot separate them.
        self.assertIn("no uniquely-resolved registered adapter class named", res.reason)
        self.assertNotIn("cannot be decided here", res.reason)
        ambiguous = self._unchanged(_module(second_class=True))
        self.assertIn("cannot be decided here", ambiguous.reason)
        self.assertNotIn("no uniquely-resolved registered adapter class named",
                         ambiguous.reason)


class RecordCliTest(unittest.TestCase):
    """The command is the operator's reach; a transform nothing invokes is not reachable."""

    def setUp(self):
        self._td = TemporaryDirectory()
        self.path = Path(self._td.name) / "adapters_inbox.py"
        self.path.write_text(_module(), encoding="utf-8")

    def tearDown(self):
        self._td.cleanup()

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, str(Path(rec.__file__)), rec.FLAG_MODULE, str(self.path), *args],
            capture_output=True, text=True)

    def test_the_command_records_the_answer_in_the_file(self):
        r = self._cli(rec.FLAG_APPROVAL, APPROVAL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIs(_declared_value(self.path.read_text(encoding="utf-8")), True)

    def test_the_command_refuses_its_own_rendered_blank_and_writes_nothing(self):
        before = self.path.read_bytes()
        r = self._cli(rec.FLAG_APPROVAL, rec.APPROVAL_PLACEHOLDER)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_the_command_is_not_in_the_automatic_migration_set(self):
        # A transform that writes an affirmative safety declaration must never be reachable by
        # an engine that iterates a set. Asserted against the registry itself, not by reading
        # for an absent import.
        import adapter_migrations
        registered = adapter_migrations.ADAPTER_MIGRATIONS
        names = [getattr(m, "name", getattr(m, "__name__", str(m))) for m in registered]
        self.assertNotIn("undo_absolute_state_record", names)
        for m in registered:
            fn = getattr(m, "transform", m)
            self.assertIsNot(fn, rec.plan_undo_declaration_record)


if __name__ == "__main__":
    unittest.main()
