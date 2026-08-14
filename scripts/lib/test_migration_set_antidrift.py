"""Anti-drift: every declared migration is reachable from the real upgrade entry
point, and every remediation mechanism has a test that proves its branch runs.

The failure this prevents
-------------------------
A migration was written, was correct, and nothing called it. Every unit test of
the migration passed. The defect was not in the migration -- it was in the
absence of any assertion that a real flow reaches it. So these tests bind to
``reconcile_upgrade``, the entry point every upgrade path and the standalone
reconcile command funnel through. Binding to the sub-function that iterates the
set would pass even if the entry point stopped calling it, which is exactly the
bug.

The general rule this file enforces, for any remediation added later: the
PRODUCER creates the bad shape, the REAL path runs, and the CONSUMER proves the
branch executed. A mechanism whose consuming branch has never once executed is
indistinguishable from a mechanism that does not exist.

Run:  python3 -m unittest discover -s wizard/scripts/lib \\
          -p test_migration_set_antidrift.py
"""

import ast
import contextlib
import hashlib
import importlib.util
import inspect
import io
import json
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace

_WIZARD = Path(__file__).resolve().parents[2]
_SCRIPTS_LIB = _WIZARD / "scripts" / "lib"
_AGENTS_LIB = _WIZARD / "agents" / "lib"
for _p in (str(_SCRIPTS_LIB), str(_AGENTS_LIB)):
    if _p not in sys.path:
        sys.path.insert(0, str(_p))

import capability_compatibility_record  # noqa: E402
import upgrade_reconcile  # noqa: E402
from adapter_migrations import ADAPTER_MIGRATIONS  # noqa: E402


class MigrationSetIsReachableFromTheRealEntryPoint(unittest.TestCase):

    def test_reconcile_upgrade_calls_the_migration_pass(self):
        """Static binding at the ENTRY POINT. Not at the sub-function: that would
        pass even if the entry point stopped calling it."""
        source = inspect.getsource(upgrade_reconcile.reconcile_upgrade)
        self.assertIn("reconcile_adapter_migrations", source,
                      "the upgrade entry point must invoke the migration pass")

    def test_reconcile_upgrade_calls_the_post_condition(self):
        source = inspect.getsource(upgrade_reconcile.reconcile_upgrade)
        self.assertIn("check_read_provisioner_conformance", source)
        self.assertIn("record_read_provisioner_conformance", source,
                      "the post-condition's verdict must be recorded durably, "
                      "not merely computed")

    def test_reconcile_upgrade_calls_the_undo_declaration_post_condition(self):
        """Cut 1.9's clause-(c) post-condition. Bound at the ENTRY POINT for the
        same reason as the one above: a check the entry point stopped calling is
        indistinguishable from a check that does not exist."""
        source = inspect.getsource(upgrade_reconcile.reconcile_upgrade)
        self.assertIn("check_undo_declaration_conformance", source)
        self.assertIn("record_undo_declaration_conformance", source,
                      "the post-condition's verdict must be recorded durably, "
                      "not merely computed")

    def test_the_upgrade_cli_calls_the_engine_entry_point(self):
        """One funnel. Every CLI path goes through this helper, so binding here
        covers apply, re-apply, and the standalone reconcile command."""
        cli = (_WIZARD / "scripts" / "wizard_upgrade.py").read_text(encoding="utf-8")
        tree = ast.parse(cli)
        called = {
            n.func.id for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        self.assertIn("reconcile_upgrade", called)
        self.assertIn("record_reconcile_incomplete", called,
                      "a reconcile failure must leave durable state")

    def test_every_declared_migration_is_exercised_by_the_pass(self):
        """Not just declared -- actually applied. Runs the REAL pass against a
        module that needs every migration and asserts each one reported an
        outcome. A member nothing applies is a member that does not exist."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name) / "project"
        lib = root / "agents" / "lib" / "external_write"
        lib.parent.mkdir(parents=True)
        shutil.copytree(_AGENTS_LIB / "external_write", lib,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        caps = root / "agents" / "capabilities"
        caps.mkdir(parents=True)
        (lib / "adapters_probe.py").write_text(
            "from typing import Any\n"
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "def build_read_only_client() -> Any:\n"
            "    return object()\n"
            "\n"
            "\n"
            "class ProbeAdapter:\n"
            "    def apply_one(self, raw_client, unit):\n"
            "        return None\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, ProbeAdapter())\n",
            encoding="utf-8")
        (lib / "operator_adapters.json").write_text(
            json.dumps(["adapters_probe"]), encoding="utf-8")
        (caps / "probe_capability.py").write_text(
            "OP_KIND = 'probe.op'\n\n\ndef propose_operations(facade, batch_id):\n"
            "    return []\n", encoding="utf-8")

        _remediated, outcomes, blocking = \
            upgrade_reconcile.reconcile_adapter_migrations(
                root, _WIZARD.parent,
                from_version="v0.20.0", to_version="v0.21.0")
        self.assertIsNone(blocking)
        reported = {o.migration_name for o in outcomes}
        for migration in ADAPTER_MIGRATIONS:
            self.assertIn(migration.name, reported,
                          f"{migration.name} is declared but was never applied")


class UnreachableMechanismRule(unittest.TestCase):
    """The process rule, mechanised: for each remediation this cut adds, the
    producer creates the bad shape, the real path runs, and the consumer proves
    the branch executed."""

    def _project(self, adapter_source, *, op_kind="probe.op"):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name) / "project"
        lib = root / "agents" / "lib" / "external_write"
        lib.parent.mkdir(parents=True)
        shutil.copytree(_AGENTS_LIB / "external_write", lib,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        caps = root / "agents" / "capabilities"
        caps.mkdir(parents=True)
        (lib / "adapters_probe.py").write_text(adapter_source, encoding="utf-8")
        (lib / "operator_adapters.json").write_text(
            json.dumps(["adapters_probe"]), encoding="utf-8")
        (caps / "probe_capability.py").write_text(
            f"OP_KIND = {op_kind!r}\n\n\n"
            "def propose_operations(facade, batch_id):\n    return []\n",
            encoding="utf-8")
        return root

    def _queue(self, root):
        path = root / "agents" / "handoffs" / "pending_migrations.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def test_the_read_provisioner_blocking_branch_executes(self):
        root = self._project(
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "class A:\n    pass\n"
            "\n"
            "\n"
            "class B:\n    pass\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, A())\n"
            "register_adapter('other.op', B())\n")
        upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.20.0", to_version="v0.21.0")
        self.assertTrue(
            [e for e in self._queue(root)
             if e.get("kind") == "read_provisioner_missing"],
            "the post-condition's blocking branch has never executed")

    def test_the_migration_refusal_branch_executes(self):
        root = self._project(
            "from typing import Any\n"
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "def build_read_only_client() -> Any:\n"
            "    return object()\n"
            "\n"
            "\n"
            "class A:\n    pass\n"
            "\n"
            "\n"
            "class B:\n    pass\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, A())\n"
            "register_adapter('other.op', B())\n")
        upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.20.0", to_version="v0.21.0")
        self.assertTrue(
            [e for e in self._queue(root)
             if e.get("kind") == "adapter_migration_refused"],
            "the refusal-routing branch has never executed")

    def test_the_undo_declaration_blocking_branch_executes(self):
        """Cut 1.9 clause (c). The producer creates a capability-declared op_kind
        whose adapter declares nothing AND defines no in-module ``undo_one``, so
        the migration correctly leaves it alone (declaring next to an undo step
        that is not there would be a guess); the REAL entry point runs; the
        consumer proves a durable blocking entry landed. That division of labour
        IS the design -- the migration is best-effort delivery, the
        post-condition is the fail-closed keystone."""
        root = self._project(
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "class A:\n"
            "    def build_read_only_client(self, op):\n"
            "        return object()\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, A())\n")
        upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.22.0", to_version="v0.23.0")
        self.assertTrue(
            [e for e in self._queue(root)
             if e.get("kind", "").startswith("undo_declaration")],
            "the undo-declaration post-condition's blocking branch has never "
            "executed")

    def test_the_undo_declaration_migration_branch_executes(self):
        """The other half: an adapter that CAN be migrated must actually be
        migrated by the real entry point, and must then not also be blocked."""
        root = self._project(
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "class A:\n"
            "    def build_read_only_client(self, op):\n"
            "        return object()\n"
            "\n"
            "    def undo_one(self, raw_client, unit):\n"
            "        return None\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, A())\n")
        upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.22.0", to_version="v0.23.0")
        migrated = (root / "agents" / "lib" / "external_write"
                    / "adapters_probe.py").read_text(encoding="utf-8")
        self.assertIn("UNDO_IS_ABSOLUTE_STATE_RESTORE = False", migrated)
        self.assertEqual(
            [e for e in self._queue(root)
             if e.get("kind", "").startswith("undo_declaration")], [],
            "a successfully migrated adapter must not also be blocked")

    def test_the_unreadable_enrolment_blocking_branch_executes(self):
        root = self._project(
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "class A:\n"
            "    def build_read_only_client(self, op):\n"
            "        return object()\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, A())\n")
        (root / "agents" / "lib" / "external_write"
         / "operator_adapters.json").write_text("{not json", encoding="utf-8")
        upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.20.0", to_version="v0.21.0")
        self.assertTrue(
            [e for e in self._queue(root)
             if e.get("kind") == "adapter_enrolment_unreadable"],
            "the fail-closed enrolment branch has never executed")


class StructuralCompatibilityIsRecordedByTheRealEntryPoint(unittest.TestCase):
    """The structural-compatibility verdict has to be RECORDED by the flow the
    operator actually runs, and these tests bind to that flow rather than to the
    recorder.

    The reason is the same one this file exists for, in its sharpest form yet.
    The emitted battery refuses a capability whose verdict is missing or no longer
    matches, and the sentence it puts in front of the operator names ONE repair:
    have this project updated with the wizard, which records this check. That
    sentence is true only while the update pass records it. A recorder that passes
    every unit test and is called by nothing leaves every one of those refusals
    naming a repair that cannot clear it -- a state the operator has no way out
    of, which is worse than the check not existing.

    So: no test here calls the recorder. Each one runs ``reconcile_upgrade`` --
    the entry point ``upgrade --apply`` and the standalone ``reconcile`` command
    both funnel through -- and looks at what landed on disk afterwards.
    """

    _CAPABILITY_ID = "probe"
    _RECORD_REL = ".wizard/capability-compatibility.json"

    def _project(self, *, descriptor_text=None, adapter_manifest_text=None):
        """A project shaped like one the reconcile really runs against: the real
        emitted lib (so the kernel carries its own declaration of what it calls
        on a capability), one declared capability whose step is written, and one
        enrolled adapter."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name) / "project"
        lib = root / "agents" / "lib" / "external_write"
        lib.parent.mkdir(parents=True)
        shutil.copytree(_AGENTS_LIB / "external_write", lib,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        caps = root / "agents" / "capabilities"
        caps.mkdir(parents=True)
        (lib / "adapters_probe.py").write_text(
            "from typing import Any\n"
            "from external_write.adapter_registry import register_adapter\n"
            "\n"
            "OP_KIND = 'probe.op'\n"
            "\n"
            "\n"
            "def build_read_only_client() -> Any:\n"
            "    return object()\n"
            "\n"
            "\n"
            "class ProbeAdapter:\n"
            "    def apply_one(self, raw_client, unit):\n"
            "        return None\n"
            "\n"
            "    def undo_one(self, raw_client, unit):\n"
            "        return None\n"
            "\n"
            "\n"
            "register_adapter(OP_KIND, ProbeAdapter())\n",
            encoding="utf-8")
        (lib / "operator_adapters.json").write_text(
            json.dumps(["adapters_probe"]) if adapter_manifest_text is None
            else adapter_manifest_text, encoding="utf-8")
        # The step is WRITTEN (it is not the emitter's placeholder), so a verdict
        # recorded about it should say the capability provides what the kernel
        # calls. A test that only ever recorded refusals could not tell a
        # recorded pass from a recorded failure.
        (caps / "probe_capability.py").write_text(
            "OP_KIND = 'probe.op'\n\n\ndef propose_operations(facade, batch_id):\n"
            "    return []\n", encoding="utf-8")
        (root / "security").mkdir(parents=True)
        (root / "security" / "capability_descriptors.json").write_text(
            json.dumps([{"id": self._CAPABILITY_ID}])
            if descriptor_text is None else descriptor_text, encoding="utf-8")
        return root

    def _reconcile(self, root):
        return upgrade_reconcile.reconcile_upgrade(
            root, _WIZARD.parent, from_version="v0.23.0", to_version="v0.24.0")

    def _record(self, root):
        path = root / self._RECORD_REL
        self.assertTrue(
            path.is_file(),
            "the real upgrade entry point recorded nothing: every refusal that "
            "names 'update this project with the wizard, which records this "
            "check' then names a repair that cannot clear it")
        return json.loads(path.read_text(encoding="utf-8"))

    def _queue(self, root):
        path = root / "agents" / "handoffs" / "pending_migrations.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def test_the_real_entry_point_records_the_check_the_battery_reads(self):
        """THE load-bearing one. Nothing here calls the recorder; the real entry
        point runs and the record has to be on disk afterwards."""
        root = self._project()
        self._reconcile(root)
        payload = self._record(root)
        self.assertEqual(payload["schema"], "capability_structural_compatibility-v1")
        entries = [e for e in payload["verdicts"]
                   if e["capability_id"] == self._CAPABILITY_ID]
        self.assertEqual(len(entries), 1,
                         "the declared capability has no recorded verdict")
        self.assertTrue(
            entries[0]["structurally_compatible"],
            "a capability whose step IS written was recorded as not providing it")

    def test_the_verdict_is_bound_to_the_kernel_installed_now(self):
        """ORDERING, asserted rather than reasoned about. The verdict is bound to
        the bytes of the file that runs capabilities, so a verdict recorded
        BEFORE that file is replaced is stale the moment the update finishes.
        Recording after it leaves the recorded digest equal to what is on disk."""
        root = self._project()
        self._reconcile(root)
        entry = self._record(root)["verdicts"][0]
        kernel = root / "agents" / "lib" / "external_write" / "capability_runner.py"
        self.assertEqual(
            entry["abi_source_sha256"],
            hashlib.sha256(kernel.read_bytes()).hexdigest(),
            "the recorded verdict is bound to different bytes than the file this "
            "project would actually run capabilities with")

    def test_a_project_whose_adapter_list_is_unusable_is_still_recorded(self):
        """The reachability case that decided where this call goes. The adapter
        migration pass returns BEFORE its per-adapter loop when the enrolment
        manifest cannot be read -- so anything riding that loop would never run
        for this project, and every capability in it would be refused by a check
        whose named repair had just been performed. Both halves are asserted:
        that this project really does take that early return, and that it is
        recorded anyway."""
        root = self._project(adapter_manifest_text="{not json")
        result = self._reconcile(root)
        self.assertTrue(
            result.adapter_enrolment_blocking_reason,
            "this project was supposed to be one that stops the adapter pass "
            "before it iterates; if it no longer is, this test proves nothing")
        entries = [e for e in self._record(root)["verdicts"]
                   if e["capability_id"] == self._CAPABILITY_ID]
        self.assertEqual(len(entries), 1)

    def test_an_unreadable_capability_list_does_not_abort_the_reconcile(self):
        """The classifier RAISES when it cannot read which capabilities the
        project declares. That must not take the upgrade down with it: the whole
        point of the pass is to leave the project safe, and a project whose
        inventory is damaged is exactly one that needs the rest of the pass to
        have run."""
        root = self._project(descriptor_text="{not json")
        result = self._reconcile(root)  # must not raise
        self.assertIsNotNone(
            result.capability_compatibility_not_recorded,
            "nothing was recorded and the pass reported no problem, which is "
            "indistinguishable from a successful recording")

    def test_a_pass_that_recorded_nothing_is_not_reported_as_a_success(self):
        """``recorded=False`` writes nothing and leaves any earlier record exactly
        as it was, and nothing raises -- so a caller that ignores it turns a
        silent no-op into a reported success. It has to reach the operator on a
        surface that survives the terminal scrolling."""
        root = self._project(descriptor_text="{not json")
        result = self._reconcile(root)
        blocking = [e for e in self._queue(root)
                    if e.get("kind") == "capability_compatibility_not_recorded"]
        self.assertEqual(len(blocking), 1,
                         "nothing durable says the check was not recorded")
        self.assertEqual(blocking[0]["reason"],
                         result.capability_compatibility_not_recorded)
        # The MESSAGE, not a fragment of it: "could not be" also occurs in the
        # adapter-enrolment line this function can render, so a substring that
        # loose could pass on text about something else entirely.
        self.assertIn(result.capability_compatibility_not_recorded,
                      upgrade_reconcile.render_reconcile_result(result),
                      "a durable blocking entry that no surface names is a "
                      "silent switch-off")

    def test_the_not_recorded_entry_really_is_blocking(self):
        """The word "blocking" is checked, not assumed.

        The entry is written onto the shared queue in the belief that the
        project-wide selector picks it up. That selector reads fields, and which
        fields it reads is not something the writing side can assert by intending
        it -- so this drives the real selector and asserts the entry lands in the
        blocking set. Without it, "durable, blocking, visible state" would be a
        claim about another module's behaviour with nothing holding it true."""
        from external_write import _ext_write_state

        root = self._project(descriptor_text="{not json")
        self._reconcile(root)
        blocking = _ext_write_state.blocking_bespoke_writer_migrations(str(root))
        self.assertIn(
            "capability_compatibility_not_recorded",
            {e.get("kind") for e in blocking},
            "the entry is on the queue but the project-wide selector does not "
            "treat it as blocking, so nothing is actually held back")

    def test_the_durable_surface_names_a_step_that_can_be_performed(self):
        """The durable text is NOT the text the terminal printed, and assuming it
        was is how this entry ended up naming nothing.

        The one renderer that turns a queue entry into operator-facing words
        returns the suggested next step and DROPS the reason whenever a next step
        exists. So the durable surface showed "do what the note above says" with
        no note above it, followed by a re-run -- and re-running clears NONE of
        the three causes on its own: the cause's own fix has to happen first.
        That is a blocking entry whose instruction, performed exactly as written,
        leaves the operator where they were.

        The whole reason for writing a durable entry at all is that the printed
        line scrolls away. Keeping the half that cannot be acted on and dropping
        the half that can defeats it, so this asserts the cause AND its fix reach
        the surface that survives."""
        from external_write import _ext_write_state

        root = self._project(descriptor_text="{not json")
        result = self._reconcile(root)
        entry = [e for e in self._queue(root)
                 if e.get("kind") == "capability_compatibility_not_recorded"][0]
        # The REAL renderer, and its non-bypass branch is the one this entry
        # takes -- asserted, because the bypass branch would substitute a fixed
        # sentence and this test would then be about a string nobody reads.
        self.assertFalse(_ext_write_state.is_bypass_writer_entry(entry))
        rendered = _ext_write_state.describe_blocking_entry(entry)
        self.assertIn(
            result.capability_compatibility_not_recorded, rendered,
            "the durable surface drops what went wrong and the fix for it, "
            "leaving an instruction the operator cannot act on")
        self.assertNotIn(
            "note above", rendered,
            "the durable surface points at a note that is not on it")
        # THE OTHER HALF. The assertion above is satisfied by the reason ALONE,
        # so on its own it would still pass for a composition that dropped the
        # re-run clause -- or if the renderer fell back to the reason. Both
        # halves have to arrive: the fix for the cause, and the command that runs
        # the check again once the fix is done.
        self.assertIn(
            "wizard reconcile", rendered,
            "the durable surface names what went wrong but not how to have the "
            "check run again once it is fixed")

    def test_the_not_recorded_entry_clears_once_the_list_is_repaired(self):
        """Set-reconciled, never append-only. An entry that outlives its cause is
        a block the operator cannot lift by doing exactly what they were told --
        a defect this project's other durable recorders each shipped once."""
        root = self._project(descriptor_text="{not json")
        self._reconcile(root)
        (root / "security" / "capability_descriptors.json").write_text(
            json.dumps([{"id": self._CAPABILITY_ID}]), encoding="utf-8")
        result = self._reconcile(root)
        self.assertIsNone(result.capability_compatibility_not_recorded)
        self.assertEqual(
            [e for e in self._queue(root)
             if e.get("kind") == "capability_compatibility_not_recorded"], [],
            "the block survived the repair it named")

    def test_a_project_that_declares_no_capabilities_is_not_blocked(self):
        """THE BOUND ON THE INPUT SET, and it is not an optimisation.

        A project with no capability inventory declares nothing this check can be
        about: the battery that reads the record only ever asks about a declared
        capability, so a project with none has nothing that can be refused for
        want of a record. Treating "nothing was recorded" as a finding there would
        fire on every project that does not write back at all -- every fresh
        build of one included -- and a guard that fires on everything is one
        people learn to click past. The recorder still RUNS; what is bounded is
        what counts as a problem.

        Measured, not hypothesised, and with the population stated: without this
        bound fifteen existing tests went red, of which TWELVE were projects with
        no capability inventory at all -- the shape this test pins. The other
        three declare a capability while carrying no file to run it, and those
        are still reported; their assertions were retargeted at the entries they
        were actually about rather than loosened to tolerate this one."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name) / "project"
        (root / "agents").mkdir(parents=True)
        self.assertFalse(
            (root / "security" / "capability_descriptors.json").exists(),
            "this project was supposed to declare no capabilities")
        result = self._reconcile(root)
        self.assertIsNone(
            result.capability_compatibility_not_recorded,
            "a project that declares no capabilities was reported as having a "
            "problem with a check that cannot be about anything in it")
        self.assertEqual(
            [e for e in self._queue(root)
             if e.get("kind") == "capability_compatibility_not_recorded"], [],
            "a project with nothing to record was given a durable block")
        self.assertEqual(
            upgrade_reconcile.render_reconcile_result(result), "",
            "a project with nothing to report printed something anyway")

    def test_a_recorder_that_raises_is_not_swallowed_into_silence(self):
        """The other failure shape, and the one that would be worse than
        ``recorded=False``: not a returned outcome but an exception.

        The entry point deliberately does NOT catch it. The recorder's contract is
        that it returns rather than raises for anything about the project it is
        given, so an exception out of it means something no sentence written here
        could honestly describe -- and inventing one would be a machine writing an
        operator-facing claim about a failure it does not understand. What matters
        is that the CLI wrapper this runs under, whose name says best-effort, does
        not turn it into silence. It does not: it leaves the same durable blocking
        entry any unfinished reconcile leaves, so the project is held back rather
        than reporting itself normal with nothing recorded."""
        root = self._project()
        spec = importlib.util.spec_from_file_location(
            "wizard_upgrade_under_test", _WIZARD / "scripts" / "wizard_upgrade.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)

        def _boom(_root):
            raise RuntimeError("the recorder itself failed")

        original = capability_compatibility_record.record_capability_compatibility
        capability_compatibility_record.record_capability_compatibility = _boom
        self.addCleanup(setattr, capability_compatibility_record,
                        "record_capability_compatibility", original)

        # THE PATCH-IS-OBSERVED CONTROL, first, and it is not decoration: the
        # entry point resolves the recorder INSIDE the function, so this asserts
        # the substitution actually reaches the call. Without it a green below
        # could just as well mean the real recorder ran and nothing was patched
        # at all.
        with self.assertRaises(RuntimeError):
            self._reconcile(root)

        with contextlib.redirect_stderr(io.StringIO()):
            cli._run_reconcile_best_effort(
                root, _WIZARD.parent,
                SimpleNamespace(from_version="v0.23.0", to_version="v0.24.0",
                                upgrade_id="probe"))
        self.assertEqual(
            len([e for e in self._queue(root)
                 if e.get("kind") == "reconcile_incomplete"]), 1,
            "the wrapper swallowed the failure, leaving nothing durable to say "
            "the check never ran")

    def test_the_entry_point_invokes_the_recorder(self):
        """Static binding at the ENTRY POINT, for the same reason as the three
        post-conditions above: bound at the sub-function, it would still pass with
        the entry point no longer calling it.

        Structural, not textual, and the difference is load-bearing HERE
        specifically: ``record_capability_compatibility`` is a proper substring of
        ``record_capability_compatibility_state``, which this function also calls.
        A substring check would go on passing with the recorder itself gone, which
        is the one thing this test exists to catch. So the called names are read
        off the parsed tree and compared whole."""
        source = textwrap.dedent(
            inspect.getsource(upgrade_reconcile.reconcile_upgrade))
        called = {n.func.id for n in ast.walk(ast.parse(source))
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertIn("record_capability_compatibility", called,
                      "the upgrade entry point must record the check the "
                      "emitted battery reads")
        self.assertIn("record_capability_compatibility_state", called,
                      "a pass that recorded nothing must leave durable state")


if __name__ == "__main__":
    unittest.main()
