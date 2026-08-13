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
  4. NOTHING PASSES BY DEFAULT. Every way the question can fail to be
     answerable -- no kernel, a kernel that declares no contract, an
     unreadable or unparseable capability module, a proposal step that is not
     an ordinary function -- yields `structurally_compatible = False`.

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
    """Every way the question can fail to be answerable refuses."""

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

    def test_every_refusal_says_what_to_do_about_it(self):
        """A blocking condition with no named repair is a state the operator
        cannot leave."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {
                "no_step": _ABSENT_MODULE,
                "fresh_scaffold": render_capability_module(_spec("fresh_scaffold")),
            })
            for verdict in csc.classify_declared_capabilities(root):
                self.assertFalse(verdict.structurally_compatible)
                self.assertTrue(verdict.reason.strip())
                self.assertIn("retire", verdict.reason.lower(), verdict.capability_id)


class TestTheClaimIsBounded(unittest.TestCase):
    """What the verdict is called, and what it is allowed to say."""

    def test_the_verdict_field_is_named_structurally_compatible(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            verdict = csc.classify_capability(root, "acme_row_sync")
        self.assertTrue(hasattr(verdict, "structurally_compatible"))

    def test_the_word_runnable_appears_nowhere_in_this_mechanism(self):
        """The word this mechanism replaces. A check that says "runnable" is
        claiming the capability will run, which nothing read from source can
        establish -- and that overclaim is what this classifier exists to
        correct."""
        source = Path(csc.__file__).read_text(encoding="utf-8")
        self.assertNotIn("runnable", source.lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
