"""Tests for the ONE structural-compatibility classifier
(`capability_structural_compatibility.py`).

What is under test, stated as properties rather than as functions:

  1. THE THREE STATES ARE THE KERNEL'S OWN THREE. A capability with no
     proposal step, one carrying the emitter's stub, and one carrying real
     logic classify differently -- absent / placeholder / implemented -- and
     only the last is `structurally_compatible`.
  2. THE PLACEHOLDER IS RECOGNISED FROM THE EMITTER'S OWN DECLARATION. The
     recogniser comes from `capability_code_scaffold.declared_entrypoint_stub`,
     which reads the emitter's own template; no copy of the stub's text lives
     in the classifier, and the fixture used here is produced by calling the
     real emitter rather than hand-written to look like its output.
  3. THE POPULATION IS THE DECLARED INVENTORY, NEVER A FILENAME LISTING. A
     capability module on disk that no descriptor declares is not classified;
     a declared capability with no module on disk IS.
  4. NOTHING PASSES BY DEFAULT. Only a step that was read and found written
     yields `structurally_compatible = True`; every other outcome refuses. The
     ways the question can fail to be answerable are enumerated in
     `_REFUSAL_SCENARIOS` below rather than listed here, so the list cannot
     fall behind the code -- an earlier version of this sentence named four
     and had gone stale by three.

The shapes the fixtures use are the ones MEASURED on a real operator project,
not invented: one real capability has no proposal step at all, and the other
declares it with a THIRD, defaulted parameter (`context=None`) on top of the
two the project passes. A classifier that required an exact parameter list
would refuse that project's only working capability, so the implemented-state
fixture carries that exact shape deliberately.
"""

import ast
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capability_structural_compatibility as csc  # noqa: E402
from capability_code_scaffold import (  # noqa: E402
    CapabilityCodeSpec, render_capability_module,
)

# The kernel module the classifier reads its contract out of, as it lives in
# this repository. Every fixture project below is given a copy of THIS file --
# so the contract under test is the real one, not one written for the test.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_KERNEL_RUNNER_SOURCE = (
    _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write"
    / csc.KERNEL_RUNNER_BASENAME
)


def _spec(capability_id="acme_row_sync"):
    return CapabilityCodeSpec(
        capability_id=capability_id,
        display_name="Acme row sync",
        op_kind="acme.row.sync",
        surface="acme_crm",
        read_only_scope="acme.readonly",
        blast_radius_cap=25,
    )


# A capability with NO proposal step -- the shape one real operator capability
# has today (module constants, a facade builder, an approved-write wrapper, and
# nothing the kernel's proposal step could bind to).
_ABSENT_MODULE = '''"""A capability that never grew a proposal step."""

from typing import Any

OP_KIND = "acme.row.sync"
SURFACE = "acme_crm"


def build_facade(read_only_client: Any) -> Any:
    return read_only_client


def run_approved(envelope: Any, op: Any, receipt: Any) -> Any:
    return None
'''

# A capability whose proposal step is written and carries real logic -- with a
# THIRD, defaulted parameter, exactly as the real operator capability does.
_IMPLEMENTED_MODULE = '''"""A capability whose proposal step is written."""

from typing import Any, Dict, List, Optional

OP_KIND = "acme.row.sync"
SURFACE = "acme_crm"


def propose_operations(facade: Any, batch_id: str,
                       context: Optional[Dict[str, Any]] = None) -> List[Any]:
    """Scan through the facade and propose what should change."""
    rows = facade.list_items()
    if not rows:
        return []
    return [{"batch_id": batch_id, "rows": rows}]
'''


def _make_project(tmp, capabilities, *, declared=None, with_kernel=True):
    """Build a fixture operator project.

    `capabilities` maps capability_id -> module source (or None to declare the
    capability without writing its module at all). `declared` defaults to every
    key in `capabilities`, so a test that wants the declared inventory and the
    files on disk to DISAGREE says so explicitly.
    """
    root = Path(tmp)
    (root / "agents" / "capabilities").mkdir(parents=True, exist_ok=True)
    (root / "agents" / "lib" / "external_write").mkdir(parents=True, exist_ok=True)
    (root / "security").mkdir(parents=True, exist_ok=True)

    if with_kernel:
        shutil.copyfile(
            _KERNEL_RUNNER_SOURCE,
            root / "agents" / "lib" / "external_write" / csc.KERNEL_RUNNER_BASENAME)

    for capability_id, source in capabilities.items():
        if source is None:
            continue
        (root / "agents" / "capabilities"
         / f"{capability_id}_capability.py").write_text(source, encoding="utf-8")

    ids = list(capabilities) if declared is None else list(declared)
    (root / csc.DESCRIPTOR_SET_REL).write_text(
        json.dumps([{"id": cid} for cid in ids]), encoding="utf-8")
    return root


class TestContractRead(unittest.TestCase):
    """The classifier reads the kernel's own declaration, statically."""

    def test_the_real_kernel_source_yields_the_declared_entrypoint(self):
        """Positive control for every negative below: the real kernel module in
        this repository declares a contract this reader can recover."""
        abi = csc.read_capability_module_abi(
            _KERNEL_RUNNER_SOURCE.read_text(encoding="utf-8"))
        self.assertIsInstance(abi, dict)
        self.assertTrue(abi[csc.ENTRYPOINT_SYMBOL_KEY])
        self.assertIsInstance(abi[csc.ENTRYPOINT_SYMBOL_KEY], str)

    def test_a_kernel_that_declares_nothing_is_refused(self):
        with self.assertRaises(csc.CapabilityCompatibilityError):
            csc.read_capability_module_abi("X = 1\n")

    def test_a_declaration_that_needs_an_interpreter_is_refused(self):
        """A computed value cannot be recovered without running the kernel, and
        running it is the thing this whole approach exists to avoid."""
        with self.assertRaises(csc.CapabilityCompatibilityError):
            csc.read_capability_module_abi(
                f"{csc.ABI_DECLARATION_NAME} = dict(entrypoint_symbol=_x())\n")

    def test_two_declarations_are_refused_rather_than_one_being_picked(self):
        source = (f"{csc.ABI_DECLARATION_NAME} = {{'entrypoint_symbol': 'a'}}\n"
                  f"{csc.ABI_DECLARATION_NAME} = {{'entrypoint_symbol': 'b'}}\n")
        with self.assertRaises(csc.CapabilityCompatibilityError):
            csc.read_capability_module_abi(source)

    def test_source_that_does_not_parse_is_refused(self):
        with self.assertRaises(csc.CapabilityCompatibilityError):
            csc.read_capability_module_abi("def (:\n")

    def test_the_kernel_module_this_reader_names_is_one_the_build_emits(self):
        """The classifier names a kernel file; that name has to be the one the
        build actually ships, or this check reads a file no project has."""
        from agent_emitter import _EXTERNAL_WRITE_LIB_FILES
        self.assertIn(csc.KERNEL_RUNNER_BASENAME, _EXTERNAL_WRITE_LIB_FILES)


class TestThreeStates(unittest.TestCase):
    """Absent, placeholder and implemented classify differently -- and only the
    last is structurally compatible."""

    def test_a_capability_with_no_proposal_step_is_absent(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _ABSENT_MODULE})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertEqual(verdict.state, csc.ABSENT)
        self.assertFalse(verdict.structurally_compatible)

    def test_the_emitters_own_freshly_scaffolded_stub_is_a_placeholder(self):
        """The fixture is produced by CALLING the emitter, so it is the stub
        the emitter really writes rather than one written to look like it."""
        with TemporaryDirectory() as tmp:
            root = _make_project(
                tmp, {"acme_row_sync": render_capability_module(_spec())})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertEqual(verdict.state, csc.PLACEHOLDER)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_written_proposal_step_is_implemented(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertEqual(verdict.state, csc.IMPLEMENTED)
        self.assertTrue(verdict.structurally_compatible)

    def test_an_extra_defaulted_parameter_does_not_make_it_incompatible(self):
        """The measured real shape. A check keyed on an exact parameter list
        would refuse the only working capability on a real operator project."""
        tree = ast.parse(_IMPLEMENTED_MODULE)
        step = [n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "propose_operations"][0]
        self.assertEqual([a.arg for a in step.args.args],
                         ["facade", "batch_id", "context"])
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            self.assertTrue(
                csc.classify_capability(root, "acme_row_sync").structurally_compatible)

    def test_the_three_states_are_three_different_answers(self):
        """One project, three capabilities, three answers -- the property the
        whole classifier exists for, asserted in one place."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {
                "no_step": _ABSENT_MODULE,
                "fresh_scaffold": render_capability_module(_spec("fresh_scaffold")),
                "written": _IMPLEMENTED_MODULE,
            })
            states = {v.capability_id: v.state
                      for v in csc.classify_declared_capabilities(root)}
            compatible = {v.capability_id: v.structurally_compatible
                          for v in csc.classify_declared_capabilities(root)}
        self.assertEqual(states, {"no_step": csc.ABSENT,
                                  "fresh_scaffold": csc.PLACEHOLDER,
                                  "written": csc.IMPLEMENTED})
        self.assertEqual(compatible, {"no_step": False,
                                      "fresh_scaffold": False,
                                      "written": True})


class TestWhereAStepCountsAsWritten(unittest.TestCase):
    """Which module-scope bindings are seen, and what is said when one is seen
    but cannot be read.

    The rule being enforced is that no refusal may deny a step the operator did
    write -- BOUNDED by what `_bound_names` can see, which its own docstring
    enumerates and which does not cover every way a name can be bound. Where it
    cannot see one, the refusal is wrong in exactly that way; the tests below
    are the forms that were closed, not a proof there are no others."""

    def test_a_step_brought_in_from_another_file_is_not_called_missing(self):
        """`from ._steps import propose_operations` is a step the operator
        wrote. Reporting it ABSENT would tell them to write what they already
        wrote, and the named exits would not clear it."""
        source = ("from ._steps import propose_operations\n\n"
                  "OP_KIND = 'acme.row.sync'\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotEqual(verdict.state, csc.ABSENT)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)
        self.assertIn("brought in from somewhere else", verdict.reason)

    def test_an_aliased_import_of_the_step_is_seen_too(self):
        source = "from ._steps import build_ops as propose_operations\n"
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertIsNone(verdict.state)

    def test_a_star_import_is_not_read_as_having_no_step(self):
        """`from ._steps import *` may well be where the operator's step comes
        from. Nothing here can see whether it does -- but reporting ABSENT would
        deny a step that exists, with exits that would not clear it."""
        source = "from ._steps import *\n\nOP_KIND = 'acme.row.sync'\n"
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotEqual(verdict.state, csc.ABSENT)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)
        self.assertIn("Fix step:", verdict.reason)

    def test_a_star_import_does_not_assert_a_step_the_file_cannot_see(self):
        """★ The certainty, not the direction. Refusing was already right; the
        sentence was not. `from ._steps import *` where `_steps` has no such
        step leaves the operator with NO step -- so a message saying they "do
        have" one states as fact the one thing this cannot establish, since the
        file it would have to read is one this never opens."""
        source = "from ._steps import *\n"
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotIn("does have a step", verdict.reason)
        self.assertIn("may or may not have a step", verdict.reason)

    def test_a_named_import_may_still_say_the_step_is_there(self):
        """The other half of the same rule, so the hedge is not applied where it
        is not owed: `from ._steps import propose_operations` DOES bind the
        name, and this file can see that it does."""
        source = "from ._steps import propose_operations\n"
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertIn("does have a step", verdict.reason)

    def test_a_step_written_under_a_dead_branch_does_not_read_as_written(self):
        """★ THE FALSE GREEN THIS CLASS WAS REBUILT AROUND. An earlier version
        walked into module-level compound statements and vouched for whatever it
        found, so a step under `if False:` classified as written and
        structurally compatible -- while the kernel would find no step at all.
        The verdict must refuse; it must not be `IMPLEMENTED`."""
        source = ("if False:\n"
                  "    def propose_operations(facade, batch_id):\n"
                  "        return []\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotEqual(verdict.state, csc.IMPLEMENTED)
        self.assertFalse(verdict.structurally_compatible)
        self.assertIsNone(verdict.state)
        self.assertIn("Fix step:", verdict.reason)

    def test_a_type_checking_only_step_does_not_read_as_written(self):
        """The same false green in the shape it actually turns up in."""
        source = ("from typing import TYPE_CHECKING\n\n"
                  "if TYPE_CHECKING:\n"
                  "    def propose_operations(facade, batch_id):\n"
                  "        return []\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_step_defined_then_deleted_is_gone(self):
        """`del` after a definition leaves the module with no step. A resolver
        that only accumulated bindings would report the deleted one."""
        source = (_IMPLEMENTED_MODULE + "\n\ndel propose_operations\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertEqual(verdict.state, csc.ABSENT)
        self.assertFalse(verdict.structurally_compatible)

    def test_an_import_fallback_is_refused_honestly_not_called_missing(self):
        """★ THE SHAPE THAT MUST NOT BE OVER-REFUSED. Both arms genuinely bind,
        and this is a legitimate thing to write. What this check cannot do is
        read the body of whichever one wins -- so it refuses, and what it must
        never do is say the step is missing.

        It is told with a hedge ("may or may not"), and for THIS shape the hedge
        is slightly pessimistic: both arms really do bind, so a step will be
        there. Distinguishing "every arm binds" from "one arm binds" needs
        dataflow analysis this does not do, and the honest sentence for the
        class is the cautious one. Asserted as "does not deny the step" rather
        than as an exact phrase, so the wording can be improved without this
        test having to be edited to keep up."""
        source = ("try:\n"
                  "    from ._fast import propose_operations\n"
                  "except ImportError:\n"
                  "    from ._slow import propose_operations\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotEqual(verdict.state, csc.ABSENT)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)
        self.assertNotIn("has no step", verdict.reason)
        self.assertIn("propose_operations", verdict.reason)
        self.assertIn("Fix step:", verdict.reason)

    def test_a_later_unconditional_definition_still_wins(self):
        """A conditional binding earlier in the file is overwritten by an
        unconditional `def` after it, whether or not the conditional ran -- so
        the readable definition is what the kernel gets, and it classifies."""
        source = ("if False:\n"
                  "    propose_operations = None\n\n"
                  + _IMPLEMENTED_MODULE)
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertEqual(verdict.state, csc.IMPLEMENTED)
        self.assertTrue(verdict.structurally_compatible)

    @unittest.skipIf(sys.version_info < (3, 10),
                     "match statements do not parse before 3.10")
    def test_a_step_inside_a_match_case_is_seen(self):
        """The walk reaches `match` bodies without naming the statement type --
        before this it saw nothing there and reported ABSENT, denying a step
        that was written."""
        source = ("import sys\n\n"
                  "match sys.platform:\n"
                  "    case _:\n"
                  "        def propose_operations(facade, batch_id):\n"
                  "            return []\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertNotEqual(verdict.state, csc.ABSENT)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_step_defined_inside_another_function_is_not_the_modules(self):
        """A nested definition binds nothing at module scope. Counting it would
        be inferring a binding from where text happens to sit."""
        source = ("def _factory():\n"
                  "    def propose_operations(facade, batch_id):\n"
                  "        return []\n"
                  "    return propose_operations\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertEqual(verdict.state, csc.ABSENT)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_later_rebinding_wins_over_an_earlier_definition(self):
        """What the kernel would be handed is the last binding, so that is what
        is classified -- and an object installed over a real definition cannot
        be read, so it refuses."""
        source = (_IMPLEMENTED_MODULE
                  + "\n\npropose_operations = staticmethod(propose_operations)\n")
        with TemporaryDirectory() as tmp:
            verdict = csc.classify_capability(
                _make_project(tmp, {"acme_row_sync": source}), "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)


class TestPopulationIsTheDeclaredInventory(unittest.TestCase):
    """The set classified is the declared inventory, never what happens to be
    lying in the capabilities directory."""

    def test_an_undeclared_module_on_disk_is_not_classified(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(
                tmp,
                {"declared_one": _IMPLEMENTED_MODULE,
                 "stray_one": _IMPLEMENTED_MODULE},
                declared=["declared_one"])
            self.assertTrue(
                (root / "agents" / "capabilities" / "stray_one_capability.py").is_file())
            ids = [v.capability_id for v in csc.classify_declared_capabilities(root)]
        self.assertEqual(ids, ["declared_one"])

    def test_a_declared_capability_with_no_module_on_disk_is_classified_absent(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"declared_only": None})
            verdicts = csc.classify_declared_capabilities(root)
        self.assertEqual([v.capability_id for v in verdicts], ["declared_only"])
        self.assertEqual(verdicts[0].state, csc.ABSENT)
        self.assertFalse(verdicts[0].structurally_compatible)

    def test_no_declared_inventory_at_all_is_an_empty_population(self):
        """A project that declares no capabilities has none to block. This is
        the common case for a system that writes back to nothing."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {})
            (root / csc.DESCRIPTOR_SET_REL).unlink()
            self.assertEqual(csc.classify_declared_capabilities(root), [])

    def test_an_unreadable_inventory_refuses_rather_than_reporting_none(self):
        """Reporting "nothing to check" because the inventory could not be read
        is the fail-open direction: it is indistinguishable from a project with
        no capabilities."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (root / csc.DESCRIPTOR_SET_REL).write_text("{not json", encoding="utf-8")
            with self.assertRaises(csc.CapabilityCompatibilityError):
                csc.classify_declared_capabilities(root)

    def test_an_inventory_that_is_not_a_list_refuses(self):
        """Distinct from the malformed case above, and it needs its own test:
        this file reads as perfectly good JSON, so it sails past the parse and
        would otherwise be iterated as whatever it happens to be."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (root / csc.DESCRIPTOR_SET_REL).write_text(
                json.dumps({"id": "acme_row_sync"}), encoding="utf-8")
            with self.assertRaises(csc.CapabilityCompatibilityError):
                csc.classify_declared_capabilities(root)

    def test_an_entry_with_no_usable_id_is_reported_not_dropped(self):
        """A silently skipped entry is a capability nothing can ever block."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {})
            (root / csc.DESCRIPTOR_SET_REL).write_text(
                json.dumps([{"name": "no id here"}]), encoding="utf-8")
            verdicts = csc.classify_declared_capabilities(root)
        self.assertEqual(len(verdicts), 1)
        self.assertIsNone(verdicts[0].state)
        self.assertFalse(verdicts[0].structurally_compatible)

    def test_the_batch_answer_comes_from_the_one_classifier(self):
        """Asserted by patching the resolution point rather than by comparing
        two computed answers, which would pass even if there were two
        classifiers that happened to agree."""
        calls = []
        original = csc.classify_capability

        def _recording(project_root, capability_id):
            calls.append(capability_id)
            return original(project_root, capability_id)

        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"a_cap": _IMPLEMENTED_MODULE,
                                       "b_cap": _ABSENT_MODULE})
            csc.classify_capability = _recording
            try:
                csc.classify_declared_capabilities(root)
            finally:
                csc.classify_capability = original
        self.assertEqual(calls, ["a_cap", "b_cap"])


class TestNothingPassesByDefault(unittest.TestCase):
    """Ways the question can fail to be answerable, and what each one says.

    Not a claim to enumerate them all -- `_REFUSAL_SCENARIOS` is where the
    population lives, and even that is a table someone maintains rather than a
    proof of coverage. These are the individual cases worth their own
    assertion."""

    def test_a_project_with_no_kernel_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE},
                                 with_kernel=False)
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_kernel_that_declares_no_contract_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (root / "agents" / "lib" / "external_write"
             / csc.KERNEL_RUNNER_BASENAME).write_text("X = 1\n", encoding="utf-8")
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_capability_module_that_does_not_parse_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": "def (:\n"})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_proposal_step_that_is_not_an_ordinary_function_refuses(self):
        """Bound to something the source cannot describe: the classifier cannot
        tell whether it is written or a placeholder, so it does not guess."""
        source = ("class _Step:\n"
                  "    def __call__(self, facade, batch_id):\n"
                  "        return []\n\n\n"
                  "propose_operations = _Step()\n")
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": source})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_an_unreadable_capability_module_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            path = root / "agents" / "capabilities" / "acme_row_sync_capability.py"
            path.chmod(0o000)
            try:
                verdict = csc.classify_capability(root, "acme_row_sync")
            finally:
                path.chmod(0o644)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_a_capability_module_directory_that_cannot_be_reached_refuses(self):
        """Absence and inaccessibility are different answers: treating a
        permission error as "no such file" reports a definite state for a
        question that was never asked."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            capabilities_dir = root / "agents" / "capabilities"
            capabilities_dir.chmod(0o000)
            try:
                verdict = csc.classify_capability(root, "acme_row_sync")
            finally:
                capabilities_dir.chmod(0o755)
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)

    def test_an_emitter_that_cannot_describe_its_own_stub_refuses(self):
        """If the emitter stops being able to say what an unwritten step looks
        like, a written one can no longer be told from an unwritten one -- and
        the wrong answer here is the comfortable one, because every capability
        would then read as written. Asserted by patching the point where that
        answer is resolved, not by breaking the emitter's template."""
        original = csc.declared_entrypoint_stub

        def _broken(_symbol):
            raise csc.CapabilityCodeScaffoldError("cannot describe the stub")

        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            csc.declared_entrypoint_stub = _broken
            try:
                verdict = csc.classify_capability(root, "acme_row_sync")
            finally:
                csc.declared_entrypoint_stub = original
        self.assertIsNone(verdict.state)
        self.assertFalse(verdict.structurally_compatible)


def _kernel_path(root):
    return (root / "agents" / "lib" / "external_write" / csc.KERNEL_RUNNER_BASENAME)


def _s_no_kernel(tmp):
    return csc.classify_capability(
        _make_project(tmp, {"c": _IMPLEMENTED_MODULE}, with_kernel=False), "c")


def _s_kernel_does_not_parse(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    _kernel_path(root).write_text("def (:\n", encoding="utf-8")
    return csc.classify_capability(root, "c")


def _s_kernel_declares_nothing(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    _kernel_path(root).write_text("X = 1\n", encoding="utf-8")
    return csc.classify_capability(root, "c")


def _s_kernel_declares_twice(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    _kernel_path(root).write_text(
        f"{csc.ABI_DECLARATION_NAME} = {{'entrypoint_symbol': 'a'}}\n"
        f"{csc.ABI_DECLARATION_NAME} = {{'entrypoint_symbol': 'b'}}\n",
        encoding="utf-8")
    return csc.classify_capability(root, "c")


def _s_kernel_declaration_is_computed(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    _kernel_path(root).write_text(
        f"{csc.ABI_DECLARATION_NAME} = dict(entrypoint_symbol=_x())\n",
        encoding="utf-8")
    return csc.classify_capability(root, "c")


def _s_kernel_names_no_step(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    _kernel_path(root).write_text(
        f"{csc.ABI_DECLARATION_NAME} = {{'surface_constant': 'SURFACE'}}\n",
        encoding="utf-8")
    return csc.classify_capability(root, "c")


def _s_capability_does_not_parse(tmp):
    return csc.classify_capability(_make_project(tmp, {"c": "def (:\n"}), "c")


def _s_capability_unreadable(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    path = root / "agents" / "capabilities" / "c_capability.py"
    path.chmod(0o000)
    try:
        return csc.classify_capability(root, "c")
    finally:
        path.chmod(0o644)


def _s_capabilities_folder_unreachable(tmp):
    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    folder = root / "agents" / "capabilities"
    folder.chmod(0o000)
    try:
        return csc.classify_capability(root, "c")
    finally:
        folder.chmod(0o755)


def _s_step_is_not_a_function(tmp):
    source = ("class _Step:\n"
              "    def __call__(self, facade, batch_id):\n"
              "        return []\n\n\n"
              "propose_operations = _Step()\n")
    return csc.classify_capability(_make_project(tmp, {"c": source}), "c")


def _s_step_is_imported_from_elsewhere(tmp):
    source = ("from ._steps import propose_operations\n\n"
              "OP_KIND = 'acme.row.sync'\n")
    return csc.classify_capability(_make_project(tmp, {"c": source}), "c")


def _s_step_is_star_imported(tmp):
    return csc.classify_capability(
        _make_project(tmp, {"c": "from ._steps import *\n"}), "c")


def _s_step_is_under_a_dead_branch(tmp):
    source = ("if False:\n"
              "    def propose_operations(facade, batch_id):\n"
              "        return []\n")
    return csc.classify_capability(_make_project(tmp, {"c": source}), "c")


def _s_step_is_an_import_fallback(tmp):
    source = ("try:\n"
              "    from ._fast import propose_operations\n"
              "except ImportError:\n"
              "    from ._slow import propose_operations\n")
    return csc.classify_capability(_make_project(tmp, {"c": source}), "c")


def _s_step_defined_then_deleted(tmp):
    source = _IMPLEMENTED_MODULE + "\n\ndel propose_operations\n"
    return csc.classify_capability(_make_project(tmp, {"c": source}), "c")


def _s_emitter_cannot_describe_its_stub(tmp):
    original = csc.declared_entrypoint_stub

    def _broken(_symbol):
        raise csc.CapabilityCodeScaffoldError("cannot describe the stub")

    root = _make_project(tmp, {"c": _IMPLEMENTED_MODULE})
    csc.declared_entrypoint_stub = _broken
    try:
        return csc.classify_capability(root, "c")
    finally:
        csc.declared_entrypoint_stub = original


def _s_declared_entry_has_no_identity(tmp):
    root = _make_project(tmp, {})
    (root / csc.DESCRIPTOR_SET_REL).write_text(
        json.dumps([{"name": "no id here"}]), encoding="utf-8")
    return csc.classify_declared_capabilities(root)[0]


def _s_absent(tmp):
    return csc.classify_capability(_make_project(tmp, {"c": _ABSENT_MODULE}), "c")


def _s_placeholder(tmp):
    return csc.classify_capability(
        _make_project(tmp, {"c": render_capability_module(_spec("c"))}), "c")


#: Every way this module can refuse, with the state each must report. The list is
#: the test's population, and the population is the whole point -- see the class
#: docstring below.
_REFUSAL_SCENARIOS = (
    ("no kernel at all", _s_no_kernel, None),
    ("kernel does not parse", _s_kernel_does_not_parse, None),
    ("kernel declares nothing", _s_kernel_declares_nothing, None),
    ("kernel declares it twice", _s_kernel_declares_twice, None),
    ("kernel declaration is computed", _s_kernel_declaration_is_computed, None),
    ("kernel names no step", _s_kernel_names_no_step, None),
    ("capability does not parse", _s_capability_does_not_parse, None),
    ("capability unreadable", _s_capability_unreadable, None),
    ("capabilities folder unreachable", _s_capabilities_folder_unreachable, None),
    ("step is not a function", _s_step_is_not_a_function, None),
    ("step is imported from elsewhere", _s_step_is_imported_from_elsewhere, None),
    ("step is star-imported", _s_step_is_star_imported, None),
    ("step is under a dead branch", _s_step_is_under_a_dead_branch, None),
    ("step is an import fallback", _s_step_is_an_import_fallback, None),
    ("emitter cannot describe its stub", _s_emitter_cannot_describe_its_stub, None),
    ("declared entry has no identity", _s_declared_entry_has_no_identity, None),
    ("no step at all", _s_absent, csc.ABSENT),
    ("step defined then deleted", _s_step_defined_then_deleted, csc.ABSENT),
    ("still the emitter's stub", _s_placeholder, csc.PLACEHOLDER),
)


def _refusing_verdict_sites():
    """How many places the module builds a verdict that is not a guaranteed
    pass, counted from its own source. Derived rather than written down, so it
    tracks the code and there is no number here to bump.

    Counts every ``CapabilityCompatibility(...)`` whose ``structurally_compatible``
    is anything OTHER than a literal ``True`` -- rather than only a literal
    ``False``. The narrower form would let a site whose value is computed drop
    out of the count and silently lower the floor below, which is the direction
    that matters: a floor is only worth having if new refusals raise it."""
    tree = ast.parse(Path(csc.__file__).read_text(encoding="utf-8"))
    sites = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "CapabilityCompatibility"):
            continue
        for kw in node.keywords:
            if kw.arg != "structurally_compatible":
                continue
            if not (isinstance(kw.value, ast.Constant) and kw.value.value is True):
                sites += 1
    return sites


class TestEveryRefusalNamesARepair(unittest.TestCase):
    """A blocking condition with no named repair is a state the operator cannot
    leave, so every refusal this module can produce has to name one.

    ★ THE POPULATION IS THE POINT, and this class exists in this shape because
    the previous one did not have it. That version built ONE fixture with a
    healthy kernel and two capabilities, so every verdict it ever saw was ABSENT
    or PLACEHOLDER, and it asserted `"retire" in reason`. No `state=None`
    refusal was examined by any test -- which is precisely how a refusal that
    named no repair at all sat in this module through a 28-test battery and a
    nine-mutation sweep without anything going red. A test whose population
    cannot contain the defect cannot find it, however strong its assertion.

    So the scenarios above are chosen to reach the refusing paths, deliberately
    and broadly -- though the table is maintained by hand and does not PROVE it
    reaches all of them; `test_the_scenario_table_has_not_fallen_far_behind_the_code`
    says exactly how far that goes. The assertion is keyed on the STATE, because
    the two kinds owe different promises: a capability that is absent or
    unfinished owes the operator the two exits (write the step, or retire it),
    while a check that could not run owes a `Fix step:` for the thing that
    stopped it.
    """

    def test_every_refusing_path_names_a_repair(self):
        for label, build, expected_state in _REFUSAL_SCENARIOS:
            with TemporaryDirectory() as tmp:
                verdict = build(Path(tmp))
            self.assertEqual(verdict.state, expected_state, label)
            self.assertFalse(verdict.structurally_compatible, label)
            self.assertTrue(verdict.reason.strip(), label)
            if verdict.state is None:
                self.assertIn("fix step:", verdict.reason.lower(), label)
            else:
                self.assertIn("retire", verdict.reason.lower(), label)
                self.assertIn("write", verdict.reason.lower(), label)

    def test_the_population_actually_contains_both_kinds_of_refusal(self):
        """Guards the guard. If the scenario list ever stops reaching a
        `state=None` refusal, the test above keeps passing while covering only
        the easy half again -- the exact regression this class was rebuilt to
        end."""
        states = set()
        for label, build, _expected in _REFUSAL_SCENARIOS:
            with TemporaryDirectory() as tmp:
                states.add(build(Path(tmp)).state)
        self.assertIn(None, states,
                      "no check-could-not-run refusal in the population")
        self.assertIn(csc.ABSENT, states)
        self.assertIn(csc.PLACEHOLDER, states)

    def test_the_scenario_table_has_not_fallen_far_behind_the_code(self):
        """A FLOOR, and nothing more than a floor -- said exactly, because an
        earlier version of this docstring claimed a detection it does not have.

        WHAT IT CATCHES: the table collapsing. The sibling test above proves
        each KIND of refusal is represented and would still pass with all but
        one `state=None` scenario deleted; this fails once the table drops below
        the number of not-guaranteed-pass verdicts the module builds.

        WHAT IT DOES NOT CATCH, measured rather than assumed: adding ONE
        refusing verdict without a scenario. There is slack, and the slack is
        structural -- several scenarios funnel through the same construction
        site (every kernel-read failure arrives at one of them), so scenarios
        legitimately outnumber sites and the gap is not a defect to close. A
        site can therefore exist with no scenario of its own while this stays
        green; site coverage is not what this measures.

        Both sides are derived, so there is no number in this file to bump when
        either changes. `test_every_refusing_path_names_a_repair` is what
        actually exercises the paths."""
        self.assertGreaterEqual(
            len(_REFUSAL_SCENARIOS), _refusing_verdict_sites(),
            "the scenario table has fallen below the number of refusing "
            "verdicts the module builds -- it has been gutted, or a batch of "
            "refusing paths landed with no scenarios at all")


class TestTheClaimIsBounded(unittest.TestCase):
    """What the verdict is called, and what it is allowed to say."""

    def test_the_verdict_field_is_named_structurally_compatible(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertTrue(hasattr(verdict, "structurally_compatible"))

    def test_the_word_runnable_appears_nowhere_in_this_mechanism(self):
        """The word this mechanism replaces. A check that says "runnable" is
        claiming the capability will run, which nothing this reads establishes
        -- and that overclaim is what this classifier exists to correct."""
        source = Path(csc.__file__).read_text(encoding="utf-8")
        self.assertNotIn("runnable", source.lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
