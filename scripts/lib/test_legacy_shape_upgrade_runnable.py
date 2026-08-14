"""PERMANENT GATE: a project carrying the LEGACY adapter shape is scan-clean AND
runnable AFTER a real upgrade.

Why this exists, and why it is not the fresh-emit gate
-----------------------------------------------------
The fresh-emit gate's DOCSTRING claims a newly scaffolded read-dependent
capability is scan-clean AND runnable. Measured, its oracle builds a read facade
and stops there, so `runnable` is claimed wider there than it is checked. That is
recorded, not fixed here -- its scaffolded step raises NotImplementedError by
design, so what to do about it is a design call rather than a repair -- and it is
recorded so a reader does not take the sentence above as a description of what
that gate enforces. Either way it is blind to THIS surface, because it emits
fresh and so never sees a project that already exists.

Nothing asserted that a project carrying the OLDER adapter shape is runnable
after an upgrade, which is the one surface every already-built system lives on.
A migration was written for exactly that shape, was correct, was tested against
copies of real operator adapters, and nothing in any real flow called it: every
existing install stayed broken while every gate stayed green.

Do not split this into separate scan and run tests, and do not simplify the
fixture. Each of these FOUR divergences independently hid the defect above:

  * the read-client builder at MODULE level, not on the registered class;
  * an adapter filename that does NOT match adapters_<capability_id>.py, so
    filename-convention resolution cannot find it;
  * that adapter enrolled in the explicit adapter list, so manifest resolution
    is the only thing that can;
  * one module needing BOTH migrations, so a composition that clobbers one of
    them fails here rather than in production.

A FIFTH fixture property is listed APART from those, because it carries none of
that history: the capability's proposal step takes a parameter the kernel no
longer passes. It hid nothing and cost nothing to learn. It sat inert here until
the runnable test below began CALLING that step, and it is written down
separately because a maintainer reading the four above would otherwise
reasonably conclude that every property of this fixture was bought with a
production failure. This one was not.

What RUNNABLE means here, and where the width stops
---------------------------------------------------
The capability is RUN, through the kernel entrypoint an operator project
actually invokes. Four steps, and this gate reaches all four: the read facade is
built, the proposal step is resolved through the kernel's declaration, that step
is called, and the proposal comes back. This module claimed `runnable` for a
while and checked only the FIRST -- a proper subset, and a gate that is green
about a project that cannot run is the exact shape this module exists to
prevent, one layer further in.

Where the width stops, said plainly so nobody reads more into a green than is
there. The kernel also CHECKS that the resolved step can accept the call before
making it, and THIS GATE DOES NOT FALSIFY THAT CHECK: deleting the whole
bind-and-name-join block leaves every test in this file green, because the
fixture's step binds anyway and the control below is already refused one step
earlier. What this gate does catch is that check CONFIGURED WRONG -- changing
the declared symbol, changing the declared parameter order, or narrowing the
accept-test to an exact parameter list each turn it red. An ABSENT check is the
unit suite's to catch, not this one's.

THIS FIXTURE IS THE SECONDARY CONTROL -- do not read its divergence list as the
defence
-----------------------------------------------------------------------------
The four divergences were each added after something had already got through.
That list is hand-written from the last finding, so it is always one finding
behind, and appending another entry after the next one buys exactly one more
finding of protection. That is the move that produced the green-and-blind gates
this module was written to replace, so a later reader tempted to close a class by
appending to it should read this paragraph as saying: that does not close it.

The load-bearing defence is structural, and it is in the kernel, not here. The
kernel declares in ONE place, as a plain literal, the name and the call shape of
the step it runs, and binds through that declaration instead of spelling the
name again where it uses it. Because the declaration is a literal, a check can
read it straight out of the source without importing operator code -- and one
does, over every non-test module of the kernel package, so a second undeclared
lookup added anywhere in THAT PACKAGE is found whether or not a fixture
exercises it. That is the bound, and it is worth knowing rather than assuming:
the kernel package, not the whole tree.

Neither half replaces the other, and that is the point of keeping both. A
declaration, the code that binds through it, and a check that reads it can all
agree with each other and all be wrong about the same thing, because agreement
among three readings of one statement is not evidence that the statement is
correct. Only running it can tell. Other tests do run the kernel entrypoint,
against capability fixtures they write directly; what is here and not there is a
LEGACY-shape project taken through a real upgrade and only then run.

Run:  python3 -m unittest discover -s wizard/scripts/lib \\
          -p test_legacy_shape_upgrade_runnable.py
"""

import ast
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_WIZARD = Path(__file__).resolve().parents[2]
_SCRIPTS_LIB = _WIZARD / "scripts" / "lib"
_AGENTS_LIB = _WIZARD / "agents" / "lib"
for _p in (str(_SCRIPTS_LIB), str(_AGENTS_LIB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from upgrade_reconcile import reconcile_upgrade  # noqa: E402

_CAPABILITY_ID = "vendor_cleanup"
_OP_KIND = "archive_vendor_record"
_NO_PROPOSAL_STEP_ID = "vendor_cleanup_unmigrated"

#: The adapter as an OLDER build left it: read-client builder at module level,
#: and one required evidence predicate absent so BOTH migrations are needed.
#: Filename is deliberately adapters_legacy_vendor.py -- NOT
#: adapters_vendor_cleanup.py -- so the filename convention cannot resolve it.
_LEGACY_ADAPTER = '''\
"""An adapter as an older build left it."""

from typing import Any

from external_write.adapter_registry import register_adapter
from external_write.contracts import OperationContract, register_contract

OP_KIND = "archive_vendor_record"

register_contract(OperationContract(
    op_kind=OP_KIND,
    writes=(),
    produces=(),
    dependency_set=(),
    verifier_set=(),
    introduces_persistent_binding=False,
    read_only_scope="acme.records.readonly",
))


def build_read_only_client() -> Any:
    """Module level, which is where older builds put it."""
    class _C:
        def list_records(self):
            return ["r1", "r2"]
    return _C()


class LegacyVendorAdapter:
    def plan(self, params: Any) -> Any:
        return []

    def apply_one(self, raw_client: Any, unit: Any) -> Any:
        return None

    def undo_one(self, raw_client: Any, unit: Any) -> Any:
        return None

    def verify_one(self, observer: Any, unit: Any) -> Any:
        return None

    def verify_apply_landed(self, observer: Any, unit: Any) -> bool:
        return True


register_adapter(OP_KIND, LegacyVendorAdapter())
'''

#: THE FIFTH PROPERTY -- on the CALL SHAPE, which is the axis the kernel's own
#: declaration names, rather than another name that happens to be derived from
#: an id. It is NOT one of the four divergences in the module docstring: it hid
#: nothing and was not bought with a production failure. See that docstring for
#: why the two are listed apart.
#:
#: This capability takes a THIRD parameter the kernel does not pass. That is not
#: an invented awkward case: it is what a project built against an older kernel
#: carries, because that kernel DID pass a third argument, and it is the shape a
#: real operator capability has today -- measured, on a copy, at the time this
#: was written. The parameter was retired from the kernel's call; the capability
#: on disk still has it, and still has to run.
#:
#: It became load-bearing only when the runnable test below started CALLING this
#: step. While that test stopped at building a read facade, this shape sat here
#: proving nothing -- the facade builder never looks at the proposal step at
#: all. A gate that read the declared call shape as an exact parameter list
#: would refuse this project; the one below proves it runs.
#:
#: A BOUND, disclosed here rather than left for someone to discover: this module
#: declares no SURFACE, and the kernel's declaration names one. Nothing on the
#: proposal path reads it -- so this fixture is runnable in the proposal sense
#: and this gate is honest about what it proves. Elsewhere the absence is not
#: free: where a run envelope resolves a capability's surface, a missing one is
#: carried forward as a stated reason and refuses at the one gate that consults
#: it. That is a different path, with its own coverage, and this fixture says
#: NOTHING about it either way.
_CAPABILITY = '''\
"""A read-dependent capability, run by the kernel."""

OP_KIND = "archive_vendor_record"


def propose_operations(facade, batch_id, context=None):
    return list(facade.list_records())
'''

#: THE NEGATIVE CONTROL for the runnable test -- neither one of the four
#: divergences nor the fifth property above. Its job is to make the runnable
#: assertion falsifiable by something permanent, instead of by a probe someone
#: has to remember to run.
#:
#: It declares the SAME op_kind as the capability above, so the same adapter and
#: the same read-only facade resolve for it and the facade still builds. It
#: differs in exactly one thing: no proposal step.
#:
#: THAT ATTRIBUTION IS PINNED BY AN ASSERTION, not by this comment. The kernel
#: raises the declaration error for more than one missing declaration -- a
#: capability with no OP_KIND gets the same class, from a site the runner
#: reaches EARLIER than the proposal step. So the control's test asserts that
#: this module's facade builds first, which is only possible once that earlier
#: declaration has been read successfully. Without that assertion an edit to
#: this fixture could make the control pass for the wrong reason, which is the
#: exact failure its own docstring says it was built to exclude.
#:
#: Deliberately ONE difference and not a faithful copy of a real unmigrated
#: module. Real ones also build their own facade at module level -- the shape
#: that predates the kernel injecting one -- and putting that here too would
#: make this differ in two ways at once, leaving the refusal no longer
#: attributable to either. That shape is what the structural-compatibility
#: classifier is about and is covered there; this is a control, and a control
#: varies one thing.
_CAPABILITY_NO_PROPOSAL_STEP = '''\
"""A capability an older build left without the kernel's proposal step."""

OP_KIND = "archive_vendor_record"
'''

#: The sibling read-facade module a real legacy project already carries --
#: this predates and is orthogonal to both migrations under test (any adapter
#: that could ever actually read has always needed a registered contract +
#: a registered ReadFacade class; that is not part of what
#: ADAPTER_MIGRATIONS scaffolds). Named from the CAPABILITY id, which is what
#: an older build's scaffolding did -- never from the adapter's own
#: (non-standard) filename. The kernel no longer cares whether a facade's
#: filename matches the capability id or not; this fixture keeps the
#: id-matching name to prove the conforming case still resolves correctly
#: too, not just the mismatched one.
_LEGACY_READ_FACADE = '''\
"""Read-only facade for vendor_cleanup, as an older build left it."""

from typing import Any

from external_write.read_facade import ReadFacade, register_read_facade

OP_KIND = "archive_vendor_record"


class LegacyVendorReadFacade(ReadFacade):
    read_methods = ("list_records",)

    def list_records(self) -> Any:
        return self._read("list_records")


register_read_facade(OP_KIND, LegacyVendorReadFacade)
'''


class LegacyShapeUpgradeGate(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name) / "project"
        lib = self.root / "agents" / "lib" / "external_write"
        lib.parent.mkdir(parents=True)
        shutil.copytree(_AGENTS_LIB / "external_write", lib,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        caps = self.root / "agents" / "capabilities"
        caps.mkdir(parents=True)

        # Divergence 1 + 4: module-level provisioner, one predicate missing.
        # Divergence 2: filename does not match the capability id.
        (lib / "adapters_legacy_vendor.py").write_text(
            _LEGACY_ADAPTER, encoding="utf-8")
        # Divergence 3: enrolled in the explicit list, which is the ONLY way to
        # resolve it.
        (lib / "operator_adapters.json").write_text(
            json.dumps(["adapters_legacy_vendor"]), encoding="utf-8")
        (caps / f"{_CAPABILITY_ID}_capability.py").write_text(
            _CAPABILITY, encoding="utf-8")
        # The negative control for the runnable test -- see its own comment for
        # why it is not one of the divergences.
        (caps / f"{_NO_PROPOSAL_STEP_ID}_capability.py").write_text(
            _CAPABILITY_NO_PROPOSAL_STEP, encoding="utf-8")
        # The sibling read-facade module -- see _LEGACY_READ_FACADE's own
        # comment for why this is baseline scaffolding, not one of them either.
        (lib / f"read_facades_{_CAPABILITY_ID}.py").write_text(
            _LEGACY_READ_FACADE, encoding="utf-8")

        # Through the REAL upgrade path, not a sub-function.
        self.result = reconcile_upgrade(
            self.root, _WIZARD.parent,
            from_version="v0.20.0", to_version="v0.21.0")

    def _adapter_src(self):
        return (self.root / "agents" / "lib" / "external_write"
                / "adapters_legacy_vendor.py").read_text(encoding="utf-8")

    # ------------------------------------------ property 1: BOTH MIGRATIONS LANDED

    def test_the_provisioner_moved_onto_the_registered_class(self):
        tree = ast.parse(self._adapter_src())
        cls = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.ClassDef) and n.name == "LegacyVendorAdapter")
        self.assertIn("build_read_only_client",
                      {b.name for b in cls.body if isinstance(b, ast.FunctionDef)},
                      "the read-client builder must be a method on the class the "
                      "registry actually captures from")
        self.assertFalse(
            any(isinstance(n, ast.FunctionDef)
                and n.name == "build_read_only_client" for n in tree.body),
            "the module-level function must be gone, not duplicated")

    def test_the_missing_evidence_predicate_was_scaffolded(self):
        tree = ast.parse(self._adapter_src())
        cls = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.ClassDef) and n.name == "LegacyVendorAdapter")
        methods = {b.name for b in cls.body if isinstance(b, ast.FunctionDef)}
        self.assertIn("verify_undo_restored", methods,
                      "the other migration must have landed on the same module")
        self.assertIn("NotImplementedError", self._adapter_src(),
                      "a scaffolded check must FAIL until someone writes it")

    # ----------------------------------------------- property 2: POST-CONDITION

    def test_the_post_condition_comes_back_clean(self):
        self.assertEqual(
            self.result.read_provisioner_violations, [],
            "after a real upgrade of a legacy-shape project the read path must "
            "be conformant")

    def test_no_blocking_read_provisioner_entry_remains(self):
        queue_path = (self.root / "agents" / "handoffs"
                      / "pending_migrations.json")
        queue = json.loads(queue_path.read_text(encoding="utf-8")) \
            if queue_path.exists() else []
        self.assertEqual(
            [e for e in queue if e.get("kind") == "read_provisioner_missing"], [])

    # ---------------------------------------------------- property 3: SCAN-CLEAN

    def test_the_upgraded_project_is_scan_clean(self):
        result = subprocess.run(
            [sys.executable, "agents/lib/external_write/scan.py", "agents/"],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         f"upgraded project must be scan-clean:\n"
                         f"{result.stdout}{result.stderr}")

    # ------------------------------------------------------ property 4: RUNNABLE

    def _run_in_upgraded_tree(self, body):
        """Run ``body`` in a subprocess against the UPGRADED tree, so the
        emitted lib is what executes -- never the build-side copy already
        imported into this process.

        The preamble is spelled once, here, because both the positive case and
        its negative control need exactly the same one and two spellings of it
        could drift apart into two experiments that differ by more than the one
        thing under test."""
        harness = self.root / "_gate_probe.py"
        harness.write_text(
            "import sys\n"
            "sys.path.insert(0, 'agents/lib')\n"
            "from external_write import registered_adapters  # noqa: F401\n"
            "from external_write import adapters_legacy_vendor  # noqa: F401\n"
            "from external_write import capability_runner as CR\n"
            + body,
            encoding="utf-8")
        return subprocess.run([sys.executable, "_gate_probe.py"],
                              cwd=self.root, capture_output=True, text=True)

    def test_the_upgraded_project_can_actually_run_its_capability(self):
        """RUNNABLE at the width this module's own docstring claims: the
        capability is RUN, through the sanctioned kernel entrypoint, end to end.

        This test previously called only the read-facade builder and was named
        for reading. That established that a facade CAN BE BUILT -- a necessary
        step, and a proper subset of running. Everything after it was unproven:
        resolving the capability's proposal step, calling it, and getting the
        proposal back. The defect class this gate exists for is a gate that
        stays green while every existing install is broken, so a gate for
        RUNNABLE that stopped at the first of four steps was that same class,
        one layer in.

        What it does NOT establish, because the module docstring's width note
        applies here specifically: the kernel's check that the resolved step can
        ACCEPT the call is not falsified by this test. The fixture's step binds
        whether or not that check runs. This test does catch that check
        configured wrongly; it does not catch it missing.

        It is deliberately the whole path and not one assertion per step: the
        kernel entrypoint is what an operator project actually invokes, and a
        step proven in isolation is how a migration got written, tested, and
        called by nothing.

        `r1` still has to appear, so the read is still proven -- but now proven
        by the value arriving THROUGH the capability, which is strictly more
        than the facade handing it back to the test."""
        result = self._run_in_upgraded_tree(
            f"ops = CR.run_capability_proposal('.', {_CAPABILITY_ID!r}, "
            "batch_id='gate-batch')\n"
            "print('RUN_OK', list(ops))\n")
        self.assertIn("RUN_OK", result.stdout,
                      "a legacy-shape project must be able to RUN its "
                      "capability through the kernel after a real upgrade:\n"
                      f"{result.stdout}{result.stderr}")
        self.assertIn("r1", result.stdout,
                      "the proposal must carry what the capability read through "
                      f"the injected facade:\n{result.stdout}{result.stderr}")

    def test_a_capability_with_no_proposal_step_is_refused_not_run(self):
        """THE NEGATIVE CONTROL FOR THE TEST ABOVE, and the reason to believe it.

        A gate that only ever runs against an input it accepts cannot show it
        would reject one it should not accept. This runs the SAME kernel
        entrypoint, in the SAME upgraded project, against a capability that
        differs from the working one in exactly one thing: it has no proposal
        step. Same op_kind, so the same adapter and the same read-only facade
        resolve for it.

        Asserted on the exception CLASS, not on its wording. The distinction is
        a product contract, not a string: the kernel raises the DECLARATION
        error when the capability module was found and loaded and is silent
        about something being asked of it, and a plainer error when there is no
        such capability at all. Keying on the class is what separates `the input
        is present and does not conform` from `the input never arrived`.

        THE CLASS ALONE DOES NOT SAY *WHICH* DECLARATION IS MISSING, which is
        why the facade is built here first and that is asserted. The same class
        is raised for a capability that declares no op_kind, from a site the
        runner reaches BEFORE the proposal step -- so on the class alone, a
        later edit to the control fixture could satisfy this test for a reason
        that has nothing to do with a missing proposal step. Building the facade
        requires that earlier declaration to have been read successfully, so the
        facade assertion is what makes the refusal attributable. Without it the
        one-variable design would live only in a comment, and a comment is not
        a control.

        And the refusal must be the kernel's, in plain language, caught as a
        typed exception -- not a traceback out of Python's own argument
        handling, which is what a non-technical operator would otherwise be
        looking at."""
        result = self._run_in_upgraded_tree(
            f"facade = CR.build_capability_read_facade('.', "
            f"{_NO_PROPOSAL_STEP_ID!r})\n"
            "print('CONTROL_FACADE_OK', list(facade.list_records()))\n"
            "try:\n"
            f"    CR.run_capability_proposal('.', {_NO_PROPOSAL_STEP_ID!r}, "
            "batch_id='gate-batch')\n"
            "except Exception as exc:\n"
            "    print('REFUSED', type(exc).__name__, exc)\n"
            "else:\n"
            "    print('RAN')\n")
        self.assertEqual(result.returncode, 0,
                         "the refusal must be a typed, catchable kernel refusal, "
                         "not a crash:\n"
                         f"{result.stdout}{result.stderr}")
        self.assertIn("CONTROL_FACADE_OK", result.stdout,
                      "the control must get all the way through the facade "
                      "build, so that the refusal below cannot be about any "
                      "declaration the kernel reads before the proposal step:\n"
                      f"{result.stdout}{result.stderr}")
        self.assertNotIn("RAN", result.stdout,
                         "a capability with no proposal step must not run:\n"
                         f"{result.stdout}{result.stderr}")
        self.assertIn("REFUSED CapabilityDeclarationError", result.stdout,
                      "the kernel must refuse a PRESENT-but-silent capability "
                      "with the declaration error, which is what distinguishes "
                      "it from a capability that is not in this project at "
                      f"all:\n{result.stdout}{result.stderr}")


if __name__ == "__main__":
    unittest.main()
