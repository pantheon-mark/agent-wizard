"""Task 5 / Cut 1.6 (bundle v0.20.0) -- kernel-as-runner, the KEYSTONE.

The kernel resolves the adapter, builds the READ-ONLY client, and INJECTS the
resulting facade. Capability code never bootstraps anything, so it never has a
reason to import the adapter -- which is what made the Cut 1.2 boundary rule
unsatisfiable for any writer that had to read (F-VAL19-5).

Two tests carry the design's load:

* ``test_a_capability_cannot_reach_another_capabilitys_surface`` -- gemini's
  regret-mode finding. With a caller-supplied op_kind, a capability built for
  one surface could request a facade for another: write isolation fixed, read
  isolation left horizontally open. Deriving op_kind from the running module
  makes that unrepresentable rather than merely disallowed.
* ``test_a_null_client_is_refused_at_construction`` -- the STEP 0 fold. The old
  behaviour returned a facade wrapping None that died mid-run with a raw
  AttributeError in front of a non-technical operator.

Run:  python3 -m unittest discover -s wizard/scripts/lib -p test_capability_runner.py
"""

import ast
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

# Build-side test, deliberately NOT under agents/lib/external_write/.
# Registering adapters is intrinsic to exercising the runner, and
# `register_adapter` / the adapter registry are precisely what scan.py bans in
# the CAPABILITY zone -- so a test living inside the scanned tree cannot
# exercise this without tripping the build gate (the F-PRE-3 tension, in
# miniature). These test modules are build-only and are never emitted into an
# operator project (verified: absent from the v0.19.0 bundle), so the honest
# home is here alongside test_capability_code_scaffold.py, leaving
# `scan.py agents/` genuinely green rather than exempted.
_WIZARD = Path(__file__).resolve().parents[2]
_AGENTS_LIB = _WIZARD / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

#: The kernel runner's real source file. Read from disk by the tests that are
#: about what the SOURCE says, deliberately NOT via `cr.__file__` -- setUpClass
#: below repoints that at a scratch directory for the whole class, so a test
#: reading it would be reading a file that does not exist.
_RUNNER_SOURCE = _AGENTS_LIB / "external_write" / "capability_runner.py"

import external_write as _ew                               # noqa: E402
from external_write import capability_runner as cr        # noqa: E402
from external_write import contracts as _contracts        # noqa: E402
from external_write import read_facade as _rf             # noqa: E402
from external_write.adapter_registry import register_adapter  # noqa: E402


OP_A = "test_runner_op_a"
OP_B = "test_runner_op_b"
SCOPE = "acme.records.readonly"


class _ClientA:
    def list_records(self):
        return ["a1", "a2"]


class _ClientB:
    def list_records(self):
        return ["SECRET-B"]


class _AdapterA:
    def plan(self, params):
        return []

    def apply_one(self, raw_client, unit):
        pass

    def undo_one(self, raw_client, unit):
        pass

    def verify_one(self, observer, unit):
        return {}

    def build_read_only_client(self, op):
        return _ClientA()


class _AdapterB(_AdapterA):
    def build_read_only_client(self, op):
        return _ClientB()


class _AdapterMissingReader:
    """Registered for its own op_kind but deliberately has NO
    build_read_only_client -- the adapter-SHAPE defect the honest-refusal fix
    (the `provision is None` branch) targets. Does not subclass _AdapterA:
    inheriting would hand it a read-only reader it is meant to lack."""

    def plan(self, params):
        return []

    def apply_one(self, raw_client, unit):
        pass

    def undo_one(self, raw_client, unit):
        pass

    def verify_one(self, observer, unit):
        return {}


_CAPABILITY_SRC = textwrap.dedent('''\
    """A read-dependent capability."""
    OP_KIND = "{op_kind}"


    def propose_operations(facade, batch_id):
        # Reads through the INJECTED facade -- nothing is bootstrapped here.
        return [("proposed", batch_id, tuple(facade.list_records()))]
    ''')


def _register_contract(op_kind):
    """Register a minimal contract for `op_kind`. NOT wrapped in a bare
    except -- a swallowed registration error here would make every test in this
    module pass vacuously, which is exactly how a test suite starts lying."""
    if op_kind in getattr(_contracts, "OPERATION_CONTRACTS", {}):
        return
    _contracts.register_contract(_contracts.OperationContract(
        op_kind=op_kind,
        writes=("__record__",),
        produces=(),
        dependency_set=(),
        verifier_set=("prestate_snapshot_diff_v1",),
        introduces_persistent_binding=False,
        risk_class="reversible_external",
        blast_radius_cap=5,
        read_only_scope=SCOPE,
    ))


def _quietly(fn, *a):
    """Re-registration across tests in one process is benign; a genuine error
    still surfaces through the contract registration above."""
    try:
        fn(*a)
    except Exception:
        pass


def _register_everything():
    """Register both op_kinds' contracts and adapters so a cross-surface
    request is *possible* to attempt -- otherwise the escalation test would
    pass vacuously. Their read facades are declared on disk instead (see
    setUpClass below), because the kernel now resolves a read facade by
    reading what a module on disk declares, not from a call made directly in
    this process."""
    for op_kind, adapter in ((OP_A, _AdapterA()), (OP_B, _AdapterB())):
        _register_contract(op_kind)
        _quietly(register_adapter, op_kind, adapter)


#: A minimal read facade module, written to disk for the kernel to find by
#: reading it -- not just registered in this process. The filename is
#: deliberately unrelated to the op_kind or to any capability id, the same
#: way a real project's facade file is free to be named anything as long as
#: it declares what it provides.
_SCRATCH_FACADE_SRC = textwrap.dedent('''\
    from external_write.read_facade import ReadFacade, register_read_facade

    OP_KIND = "{op_kind}"


    class {class_name}(ReadFacade):
        read_methods = ("list_records",)

        def list_records(self, *a, **k):
            return self._read("list_records", *a, **k)


    register_read_facade(OP_KIND, {class_name})
    ''')


def _write_scratch_read_facade(directory, filename, op_kind, class_name):
    (directory / filename).write_text(
        _SCRATCH_FACADE_SRC.format(op_kind=op_kind, class_name=class_name),
        encoding="utf-8")


class CapabilityRunnerTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # Snapshot the global registries so this module can RESTORE them.
        # These registries are process-global and shared with every other test
        # module; leaking test op_kinds into them caused a real cross-module
        # failure (test_external_write_contracts asserts every REGISTERED
        # contract references a registered verifier, and picked up ours). A
        # test that mutates global state must put it back, or it turns an
        # unrelated suite red depending on discovery order.
        cls._contracts_before = dict(_contracts.OPERATION_CONTRACTS)
        cls._facades_before = dict(_rf._READ_FACADE_REGISTRY)

        # The kernel resolves a read facade by scanning the directory its own
        # module file lives in, then importing whichever file on disk there
        # declares the op_kind it needs. A bare register_read_facade() call
        # made directly in this process, with nothing backing it on disk, is
        # invisible to that scan -- so, for the duration of this test class,
        # `capability_runner`'s own reported location and `external_write`'s
        # own import search path both point at a scratch directory carrying
        # real declarations for OP_A / OP_B. Restored in tearDownClass.
        # Each mutation below registers its own cleanup immediately, via
        # addClassCleanup -- so if a LATER line in this method raises (a
        # write failing, or _register_everything() itself), whatever was
        # already set up here is still guaranteed to be undone. Cleanups
        # run after tearDownClass regardless of whether setUpClass raised,
        # as long as they were registered before the failure.
        cls._facade_dir = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls._facade_dir, ignore_errors=True)
        orig_cr_file = cr.__file__
        cr.__file__ = str(cls._facade_dir / "capability_runner.py")
        cls.addClassCleanup(setattr, cr, "__file__", orig_cr_file)
        _ew.__path__.append(str(cls._facade_dir))
        cls.addClassCleanup(_ew.__path__.remove, str(cls._facade_dir))

        _write_scratch_read_facade(
            cls._facade_dir, "runner_test_facade_one.py", OP_A, "_ScratchFacadeA")
        _write_scratch_read_facade(
            cls._facade_dir, "runner_test_facade_two.py", OP_B, "_ScratchFacadeB")

        _register_everything()

    @classmethod
    def tearDownClass(cls):
        _contracts.OPERATION_CONTRACTS.clear()
        _contracts.OPERATION_CONTRACTS.update(cls._contracts_before)
        _rf._READ_FACADE_REGISTRY.clear()
        _rf._READ_FACADE_REGISTRY.update(cls._facades_before)

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        (self.root / "agents" / "capabilities").mkdir(parents=True)

    def _write_capability(self, capability_id, op_kind):
        p = self.root / "agents" / "capabilities" / f"{capability_id}_capability.py"
        p.write_text(_CAPABILITY_SRC.format(op_kind=op_kind), encoding="utf-8")
        return p

    # --------------------------------------------------------------- keystone

    def test_a_read_dependent_capability_runs_with_an_injected_facade(self):
        """The whole point: a capability that must READ now works, having
        imported nothing it is not allowed to import."""
        self._write_capability("cap_a", OP_A)
        ops = cr.run_capability_proposal(self.root, "cap_a", batch_id="batch-1")
        self.assertEqual(ops, [("proposed", "batch-1", ("a1", "a2"))])

    def test_the_capability_source_names_no_adapter_and_builds_no_client(self):
        """Structural: the emitted shape has no reason to reach the adapter."""
        src = self._write_capability("cap_a", OP_A).read_text(encoding="utf-8")
        self.assertNotIn("adapters_", src)
        self.assertNotIn("build_read_only_client", src)
        self.assertNotIn("build_facade", src)

    # ------------------------------------------- horizontal read escalation

    def test_a_capability_cannot_reach_another_capabilitys_surface(self):
        """GEMINI'S REGRET-MODE FINDING. op_kind is derived from the running
        capability's own module, never from a caller argument -- so cap_a can
        only ever receive cap_a's surface. If this ever fails, read isolation
        has been left horizontally open while write isolation looks fine."""
        self._write_capability("cap_a", OP_A)
        self._write_capability("cap_b", OP_B)

        facade_a = cr.build_capability_read_facade(self.root, "cap_a")
        self.assertEqual(list(facade_a.list_records()), ["a1", "a2"])
        self.assertNotIn("SECRET-B", list(facade_a.list_records()))

        facade_b = cr.build_capability_read_facade(self.root, "cap_b")
        self.assertEqual(list(facade_b.list_records()), ["SECRET-B"])

        # NOTE: deliberately NO signature introspection here. Asserting "op_kind
        # is not a parameter" via __code__ trips scan.py's
        # introspection_escape_hatch rule in this CAPABILITY-zoned file, and the
        # two behavioural assertions above already prove the property: if
        # op_kind resolution collapsed to a caller/global value, facade_b would
        # return A's records and this test would fail.

    # ----------------------------------------------------------- fail-closed

    def test_a_null_client_is_refused_at_construction(self):
        """STEP 0 fold. The old behaviour returned a facade wrapping None whose
        first read raised a raw AttributeError mid-run."""
        with self.assertRaises(_rf.ReadFacadeEligibilityError):
            _rf.build_read_facade(OP_A, None)

    def test_an_unknown_capability_refuses_in_plain_language(self):
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.run_capability_proposal(self.root, "nope", batch_id="b")
        self.assertIn("nope", str(ctx.exception))
        self.assertNotIn("Traceback", str(ctx.exception))

    def test_a_capability_without_an_op_kind_refuses(self):
        p = self.root / "agents" / "capabilities" / "cap_x_capability.py"
        p.write_text("def propose_operations(facade, batch_id):\n    return []\n",
                     encoding="utf-8")
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.run_capability_proposal(self.root, "cap_x", batch_id="b")
        self.assertNotIn("Traceback", str(ctx.exception))

    def test_an_op_kind_with_no_adapter_refuses_rather_than_returning_none(self):
        """The F-STEP0-1 shape -- no usable provisioner behind the op_kind. It
        must refuse with a reason, never hand back a dead facade."""
        op_kind = "test_runner_op_noadapter"
        _register_contract(op_kind)
        self._write_capability("cap_np", op_kind)
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.build_capability_read_facade(self.root, "cap_np")
        self.assertNotIn("Traceback", str(ctx.exception))

    def test_a_missing_provisioner_names_the_adapter_not_a_rebuild(self):
        """The misdirection: this is an adapter-shape problem, and the rebuild
        flow has no guidance for it, so telling the operator to rebuild the
        capability sends them in a circle."""
        op_kind = "test_runner_op_missing_reader"
        _register_contract(op_kind)
        _quietly(register_adapter, op_kind, _AdapterMissingReader())
        self._write_capability("cap_missing_reader", op_kind)
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.build_capability_read_facade(self.root, "cap_missing_reader")
        message = str(ctx.exception)
        self.assertIn("adapter", message.lower())
        self.assertIn("read-only reader", message)
        self.assertNotIn("it needs to be rebuilt", message)

    def test_a_missing_registration_still_says_rebuild(self):
        """When nothing is registered at all, a rebuild IS the remedy -- the
        honest-refusal fix must not blur the two cases together."""
        op_kind = "test_runner_op_never_registered"
        _register_contract(op_kind)
        self._write_capability("cap_unregistered", op_kind)
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.build_capability_read_facade(self.root, "cap_unregistered")
        self.assertIn("rebuilt", str(ctx.exception))

    def test_nothing_loaded_and_nothing_handles_this_are_different_sentences(self):
        """The refusal an operator actually met, and why it was a trap.

        A capability that had just been built correctly, and had just passed its
        structural checks, was told it "is not wired up to anything that can talk
        to the outside system yet -- it needs to be rebuilt". Nothing was wrong
        with it: the process had loaded no connector, so the lookup found
        nothing and the kernel reported that absence as a fact about the
        capability. The named repair produced the identical sentence forever.

        Two different facts, so: two different sentences, and only one of them
        names a rebuild -- because only one of them is about the capability."""
        from external_write import adapter_registry as _ar
        op_kind = "test_runner_op_split_refusal"
        _register_contract(op_kind)
        self._write_capability("cap_split", op_kind)

        # Fact 1 -- connectors ARE loaded; none of them handles this op_kind.
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.build_capability_read_facade(self.root, "cap_split")
        unhandled = str(ctx.exception)

        # Fact 2 -- nothing is loaded at all. Emptied AFTER the call above has
        # already made the kernel run its loader once, so the kernel's own
        # loader call cannot refill it: loading is idempotent through Python's
        # import machinery, and a module already imported registers nothing a
        # second time. (Restored unconditionally -- these registries are
        # process-global and shared with every other test module.)
        saved = dict(_ar._DISPATCH_REGISTRY)

        def _restore():
            _ar._DISPATCH_REGISTRY.clear()
            _ar._DISPATCH_REGISTRY.update(saved)

        self.addCleanup(_restore)
        _ar._DISPATCH_REGISTRY.clear()
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.build_capability_read_facade(self.root, "cap_split")
        nothing_loaded = str(ctx.exception)

        self.assertNotEqual(
            unhandled, nothing_loaded,
            "an empty registry and an unhandled op_kind must not share a sentence")
        # The one that IS about the capability names the op_kind nothing handles
        # and names the rebuild.
        self.assertIn(op_kind, unhandled)
        self.assertIn("rebuilt", unhandled)
        # The one that is NOT about the capability must not send the operator to
        # a repair that cannot clear it.
        self.assertNotIn("needs to be rebuilt", nothing_loaded)
        self.assertIn("will not change this answer", nothing_loaded)
        # And the sentence that conflated them is gone from both.
        for message in (unhandled, nothing_loaded):
            self.assertNotIn("is not wired up to anything", message)

    def test_the_kernel_loads_the_connectors_itself_before_it_looks_one_up(self):
        """The ordering, not merely the presence, and asserted against a channel
        this test controls rather than through an import.

        "Did the connectors get loaded" cannot be answered by importing the
        loader and looking at the registry: once anything earlier in this
        process has imported it, that answer is the same whether or not the
        kernel asked. So the kernel's own two references are replaced with
        recorders, and what is checked is that it asks for the loading BEFORE it
        asks what handles the op_kind -- the order being the whole point, since
        loading afterwards would answer the question against the empty
        registry."""
        order = []
        real_load = cr.ensure_adapters_registered
        real_get = cr.get_dispatch

        def _recording_load():
            order.append("load")
            return real_load()

        def _recording_get(op_kind):
            order.append("get")
            return real_get(op_kind)

        cr.ensure_adapters_registered = _recording_load
        cr.get_dispatch = _recording_get
        self.addCleanup(setattr, cr, "ensure_adapters_registered", real_load)
        self.addCleanup(setattr, cr, "get_dispatch", real_get)

        self._write_capability("cap_order", OP_A)
        cr.build_capability_read_facade(self.root, "cap_order")

        self.assertEqual(
            order[:2], ["load", "get"],
            "the kernel must load this project's connectors before it asks "
            f"which one handles the capability's op_kind; saw {order}")

    def test_an_unfinished_capability_refuses_in_plain_language(self):
        p = self.root / "agents" / "capabilities" / "cap_todo_capability.py"
        p.write_text(
            f'OP_KIND = "{OP_A}"\n\n\n'
            'def propose_operations(facade, batch_id):\n'
            '    raise NotImplementedError("TODO")\n', encoding="utf-8")
        with self.assertRaises(cr.CapabilityRunnerError) as ctx:
            cr.run_capability_proposal(self.root, "cap_todo", batch_id="b")
        self.assertIn("placeholder", str(ctx.exception))
        self.assertNotIn("Traceback", str(ctx.exception))

    # --------------------------------------- the declared capability-module ABI

    def _write_raw_capability(self, capability_id, source):
        """Write a capability module whose body this test controls exactly --
        for the cases where the SHAPE of the proposal step is what is under
        test, not what it returns.

        Pops the module stem in cleanup because ``sys.modules`` is
        process-global and the kernel imports by stem: without this a later
        test writing a DIFFERENT body under the same stem would be served this
        one out of the import cache and would pass on the cache rather than on
        its own source."""
        stem = f"{capability_id}_capability"
        path = self.root / "agents" / "capabilities" / f"{stem}.py"
        path.write_text(source, encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        return path

    def test_a_wrong_arity_proposal_step_is_refused_with_the_arity_named(self):
        """THE BINDING TEST. The kernel calls the proposal step with a call
        shape the declaration spells out; a capability whose step cannot accept
        that shape must be refused BY the declaration, before it is called.

        Without this the kernel calls a one-parameter step with two arguments
        and a raw ``TypeError`` -- a Python traceback -- lands in front of a
        non-technical operator, which is the failure mode this package's
        refusals exist to prevent. The refusal has to NAME the arity, because
        "it does not accept what it is handed" without a number tells the
        person asking for a rebuild nothing about what to ask for."""
        self._write_raw_capability("cap_arity", (
            f'OP_KIND = "{OP_A}"\n\n\n'
            'def propose_operations(facade):\n'
            '    return []\n'))
        with self.assertRaises(cr.CapabilityDeclarationError) as ctx:
            cr.run_capability_proposal(self.root, "cap_arity", batch_id="b")
        message = str(ctx.exception)
        declared = len(cr.CAPABILITY_MODULE_ABI["entrypoint_positional_params"])
        self.assertIn(f"exactly {declared} things", message)
        self.assertIn("needs 1", message)
        self.assertIn("propose_operations(facade)", message)
        self.assertIn("cap_arity", message)
        self.assertNotIn("Traceback", message)

    def test_an_unreadable_proposal_step_refuses_rather_than_being_called(self):
        """Silence refuses. A step whose shape cannot be read is not a step
        known to be fine -- calling it anyway is the fail-open direction, and
        the raw error from trying to read it is another traceback in front of
        the operator.

        Both shapes below are here because reading a signature can fail two
        ways, and the runner catches both for the same reason. What is asserted
        is the OPERATOR-FACING outcome, never which internal error fired: that
        varies by interpreter, measured rather than assumed, and a test keyed on
        it would be asserting a property of CPython rather than of this kernel.

        The fixtures deliberately do NOT use a built-in callable, for the same
        reason. An earlier draft of this test used one, and it passed on 3.9 and
        failed on 3.12, where that built-in has since gained a readable
        signature -- the fixture's premise, not the kernel, was what changed."""
        cases = {
            "cap_unreadable_raises": (
                'class _Step:\n'
                '    def __call__(self, *a, **k):\n'
                '        return []\n\n'
                '    @property\n'
                '    def __signature__(self):\n'
                '        raise ValueError("cannot be described")\n\n\n'
                'propose_operations = _Step()\n'),
            "cap_unreadable_malformed": (
                'class _Step:\n'
                '    __signature__ = "not something that describes a call"\n\n'
                '    def __call__(self, *a, **k):\n'
                '        return []\n\n\n'
                'propose_operations = _Step()\n'),
        }
        for capability_id, body in cases.items():
            with self.subTest(capability=capability_id):
                self._write_raw_capability(
                    capability_id, f'OP_KIND = "{OP_A}"\n\n\n' + body)
                with self.assertRaises(cr.CapabilityDeclarationError) as ctx:
                    cr.run_capability_proposal(
                        self.root, capability_id, batch_id="b")
                message = str(ctx.exception)
                self.assertIn("cannot be read", message)
                self.assertNotIn("Traceback", message)

    def test_an_extra_defaulted_parameter_still_runs_and_is_never_passed(self):
        """TWO properties, and both are load-bearing for a REAL capability on a
        REAL operator project -- this shape is not hypothetical, it was read off
        a real operator project's own capability module.

        1. A proposal step carrying an extra parameter WITH A DEFAULT accepts
           the kernel's call, so it must keep running. Checking the parameter
           list for an exact match instead of checking that the call can be made
           would refuse a working capability -- a gate that breaks the estate to
           enforce a cosmetic property.
        2. The kernel passes EXACTLY what the declaration names: no third
           positional argument, no keyword arguments. The sentinel default is
           what makes this discriminating -- a plain `None` default could not
           tell "not passed" from "passed as None". That real capability
           confines what it proposes to a small practice set precisely BECAUSE
           the kernel hands it nothing to widen the scope with, so this is a
           behaviour some capability code is entitled to rely on, not an
           incidental detail of the call."""
        self._write_raw_capability("cap_extra", (
            f'OP_KIND = "{OP_A}"\n\n'
            '_NOT_PASSED = object()\n\n\n'
            'def propose_operations(facade, batch_id, context=_NOT_PASSED,'
            ' **keywords):\n'
            '    return [(batch_id, context is _NOT_PASSED, sorted(keywords),\n'
            '             tuple(facade.list_records()))]\n'))
        ops = cr.run_capability_proposal(self.root, "cap_extra", batch_id="b")
        self.assertEqual(ops, [("b", True, [], ("a1", "a2"))])

    def test_the_declaration_is_a_literal_readable_without_running_anything(self):
        """The declaration's whole point is that a build-time check can hold
        operator code to the same contract WITHOUT importing operator code. That
        only works while every value in it is a plain literal, so this reads the
        kernel's source with `ast` -- importing nothing -- and takes the
        declaration the way such a check would."""
        tree = ast.parse(_RUNNER_SOURCE.read_text(encoding="utf-8"))
        assignments = [
            node for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "CAPABILITY_MODULE_ABI"
                    for t in node.targets)
        ]
        self.assertEqual(len(assignments), 1,
                         "the declaration must be assigned exactly once, at "
                         "module level, or a reader cannot say which one is it")
        try:
            statically = ast.literal_eval(assignments[0].value)
        except ValueError as exc:
            self.fail("the declaration is no longer a plain literal, so a "
                      "check that reads it without running anything cannot "
                      f"take it: {exc}")
        self.assertEqual(statically, cr.CAPABILITY_MODULE_ABI)
        self.assertEqual(statically["entrypoint_positional_params"],
                         ("facade", "batch_id"))

    def test_the_kernel_spells_the_proposal_step_in_exactly_one_place(self):
        """The name is DECLARED, not spelled at the site that uses it.

        Censused over the WHOLE kernel package, not just the runner's own file.
        The property is only worth having package-wide: a second
        `getattr(module, "propose_operations")` added to any sibling module
        would re-open exactly the undeclared lookup this declaration replaced,
        and a check scoped to one file would stay green through it. A gate whose
        name claims more than its body checks is its own defect.

        Counted over the AST rather than the text, so the prose that quotes the
        name in docstrings -- which is how the declaration explains itself, and
        how several sibling modules refer to it -- is not miscounted as a
        spelling. Only a Constant whose value IS the symbol counts."""
        symbol = cr.CAPABILITY_MODULE_ABI["entrypoint_symbol"]
        lib = _AGENTS_LIB / "external_write"
        sources = sorted(p for p in lib.rglob("*.py")
                         if not p.name.startswith("test_"))
        # Assert the census actually has something to look at before reading a
        # result off it: an empty file list would make the count below zero and
        # the whole test vacuous.
        self.assertGreater(len(sources), 1,
                           "the kernel package census found no source files")
        spellings = []
        for path in sources:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            spellings.extend(
                f"{path.name}:{node.lineno}" for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and node.value == symbol)
        self.assertEqual(
            len(spellings), 1,
            f"`{symbol}` is spelled {len(spellings)} times across the "
            f"{len(sources)} modules of the kernel package "
            f"({', '.join(spellings) or 'nowhere'}); it belongs in the "
            "declaration only")
        # The file, deliberately NOT the line: a line number written into an
        # assertion is a stale-claim generator the moment anything above it moves.
        self.assertEqual(spellings[0].split(":")[0], _RUNNER_SOURCE.name)

    def test_a_refusal_never_states_a_count_that_contradicts_its_own_sentence(self):
        """A refusal is read by someone who cannot check it. The gate is a
        question about SHAPE, and a count is a different question, so quoting a
        count unconditionally can print a number that contradicts the sentence
        carrying it -- "we pass 2, yours needs 2", about a step that cannot be
        handed 2. Two numbers that disagree in one operator sentence is a product
        defect, not a wording preference.

        Both shapes below were measured, not imagined: each one requires or
        accepts a count that reads as agreeing with the declaration while still
        being unable to take the call."""
        declared = len(cr.CAPABILITY_MODULE_ABI["entrypoint_positional_params"])
        shapes = {
            "cap_kwonly": "def propose_operations(*, facade, batch_id):\n"
                          "    return []\n",
            "cap_kwargs": "def propose_operations(**kw):\n"
                          "    return []\n",
            "cap_swallows_kw": "def propose_operations(facade, *, batch_id):\n"
                               "    return []\n",
        }
        for capability_id, body in shapes.items():
            with self.subTest(capability=capability_id):
                self._write_raw_capability(
                    capability_id, f'OP_KIND = "{OP_A}"\n\n\n' + body)
                with self.assertRaises(cr.CapabilityDeclarationError) as ctx:
                    cr.run_capability_proposal(
                        self.root, capability_id, batch_id="b")
                message = str(ctx.exception)
                # The declared arity is still named -- that half is always true.
                self.assertIn(f"exactly {declared} things", message)
                # ...and the contradicting half is not printed.
                self.assertNotIn(f"needs {declared}", message)
                self.assertNotIn("Traceback", message)

    def test_a_swapped_parameter_order_is_refused_rather_than_misbound(self):
        """The hole binding alone cannot see. `propose_operations(batch_id,
        facade)` ACCEPTS the declared call and then reads the run label as though
        it were the read-only view of the outside system. Nothing raises at the
        boundary; the first symptom is a raw error thrown from inside capability
        code, at an operator, which is the exact failure this declaration exists
        to convert into a plain refusal.

        A declaration that stored a call shape and enforced nothing about it
        would be a surface asserting more than it proves."""
        self._write_raw_capability("cap_swapped", (
            f'OP_KIND = "{OP_A}"\n\n\n'
            'def propose_operations(batch_id, facade):\n'
            '    return list(facade.list_records())\n'))
        with self.assertRaises(cr.CapabilityDeclarationError) as ctx:
            cr.run_capability_proposal(self.root, "cap_swapped", batch_id="b")
        message = str(ctx.exception)
        self.assertIn("the right way round", message)
        self.assertIn("propose_operations(batch_id, facade)", message)
        for name in cr.CAPABILITY_MODULE_ABI["entrypoint_positional_params"]:
            self.assertIn(f"`{name}`", message,
                          "the repair must name the inputs to rename to")
        self.assertNotIn("Traceback", message)

    def test_a_step_taking_its_inputs_through_star_args_still_runs(self):
        """The name join must not refuse what it cannot have an opinion about.
        A step with no named positional parameters has no order to get wrong, so
        there is nothing for the join to disagree with and it must not invent a
        disagreement -- refusing here would be the over-strict direction that
        breaks working capabilities."""
        self._write_raw_capability("cap_star", (
            f'OP_KIND = "{OP_A}"\n\n\n'
            'def propose_operations(*args):\n'
            '    return [(len(args), tuple(args[0].list_records()), args[1])]\n'))
        ops = cr.run_capability_proposal(self.root, "cap_star", batch_id="b")
        self.assertEqual(ops, [(2, ("a1", "a2"), "b")])

    def test_the_call_site_passes_exactly_the_declared_arguments(self):
        """The declaration governs the CALL, not merely the check. If the two
        drifted apart, the kernel would verify one shape and then make another
        -- and the check would be worse than useless, because it would report
        the call as verified."""
        tree = ast.parse(_RUNNER_SOURCE.read_text(encoding="utf-8"))
        runner = [node for node in tree.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == "run_capability_proposal"]
        self.assertEqual(len(runner), 1)
        calls = [node for node in ast.walk(runner[0])
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == "propose"]
        # Assert the selection is non-empty BEFORE reading anything off it: an
        # empty list would make every assertion below pass vacuously.
        self.assertEqual(len(calls), 1,
                         "expected exactly one call of the bound proposal step")
        declared = cr.CAPABILITY_MODULE_ABI["entrypoint_positional_params"]
        self.assertEqual(len(calls[0].args), len(declared))
        # Counting arg NODES is not counting arguments. `propose(facade, *rest)`
        # also has two of them and passes an unknown number of things -- so the
        # count above is only meaningful once every node is known to be one plain
        # argument. Without this the guard can pass while the call it guards has
        # stopped matching the declaration.
        self.assertEqual([type(node).__name__ for node in calls[0].args],
                         ["Name"] * len(declared),
                         "every argument must be one plain name; a starred or "
                         "computed argument makes the count above meaningless")
        self.assertEqual(calls[0].keywords, [])


if __name__ == "__main__":
    unittest.main()
