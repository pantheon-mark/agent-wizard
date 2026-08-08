"""ONE reserve transition, both ceilings named, incremented once — and a live
gated write that refuses a counter store which does not survive the invocation.

Why this file exists. Until now the blast-radius counter was reserved TWICE for
one operation against the SAME window file: the run path reserved the planned
units against the run's approved budget, then the write gate's live funnel
reserved the same units again against the capability's per-operation limit.
Two reservations were tolerable only because each used its own dictionary KEY —
and that key was ``f"{op.surface}::{op.op_kind}"``, built from a plain string on
the operation, so the count a limit was enforced against was selected by the
caller. Deleting the key leaves ONE counter, and one counter incremented twice
for one operation would charge 2n against ceilings of n: every real operation
would refuse. So the key's deletion and the collapse are one change, and these
are its tests.

WHAT THE TESTS PIN, AND WHY EACH PIN IS NOT VACUOUS. The refusal population on
this path is large and ``detail["gate"]`` is a single literal shared across it,
so a test asserting "it refused" is satisfied by most outcomes it could have
received. Every assertion below pins a TYPED discriminator — which ceiling was
exceeded, or which condition refused — and every pin is put through the
IMPOSTORS: the sibling outcomes are run against it and required not to satisfy
it.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

import ast
import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import contracts as contracts_mod  # noqa: E402
from external_write import write_gate as wg  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402
from external_write.operations import Operation, EffectUnit  # noqa: E402
from external_write.adapter_registry import (  # noqa: E402
    register_adapter, unregister_adapter,
)
from external_write.read_facade import (  # noqa: E402
    ReadFacade, register_read_facade, unregister_read_facade,
)
from external_write.run_envelope import (  # noqa: E402
    mint_run_envelope, run_enveloped_operation,
)


# --------------------------------------------------------------------------
# Fixture — a real adapter, a real read facade, real mint + receipt, so every
# assertion below is measured through the sanctioned entry point rather than
# through a hand-built stand-in for it.
# --------------------------------------------------------------------------

class _WriteClient:
    def __init__(self, store):
        self._store = store

    def write_row(self, row_id, value):
        self._store[row_id] = {"value": value}


class _ReadOnlyClient:
    def __init__(self, store):
        self._store = store

    def read_row(self, row_id):
        return dict(self._store.get(row_id, {}))


class _Facade(ReadFacade):
    read_methods = ("read_row",)

    def read_row(self, row_id):
        return self._read("read_row", row_id)


class _RowsAdapter:
    def plan(self, params):
        params = params or {}
        return [EffectUnit(unit_id=r["row_id"], target_ref=r)
                for r in params.get("rows", [])]

    def apply_one(self, raw_client, unit):
        raw_client.write_row(unit.unit_id, unit.target_ref["intended_value"])

    def undo_one(self, raw_client, unit):
        pass

    def verify_one(self, observer, unit):
        observed = observer.read_row(unit.unit_id)
        return {"value": observed.get("value"),
                "intended_value": unit.target_ref["intended_value"]}

    def verify_apply_landed(self, evidence):
        return (evidence.poststate.get("value")
                == evidence.poststate.get("intended_value"))


def _receipt(op):
    return {"approved_operation_digest": op.digest(),
            "expires_at": "2099-01-01T00:00:00Z"}


class _EnvelopeRunFixture(unittest.TestCase):
    """One gated (``irreversible_external``) op_kind, one accepted descriptor, one
    capability module on disk declaring the surface — the shape the sanctioned
    live path actually requires. Subclasses vary ONE thing each."""

    OP_KIND = "_one_reserve_probe"
    SURFACE = "one_reserve_surface"
    CAP_ID = "one_reserve_cap"
    RISK_CLASS = "irreversible_external"
    OP_CAP = 25

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(),
            dependency_set=(), verifier_set=(),
            introduces_persistent_binding=False,
            risk_class=self.RISK_CLASS,
            requires_accepted_phase=(self.RISK_CLASS != "reversible_external"),
            blast_radius_cap=self.OP_CAP, read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _Facade)
        register_adapter(self.OP_KIND, _RowsAdapter())

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)
        unregister_adapter(self.OP_KIND)
        unregister_read_facade(self.OP_KIND)

    def _module(self, d):
        caps = Path(d) / "agents" / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        stem = self.CAP_ID + "_capability"
        (caps / (stem + ".py")).write_text(
            'OP_KIND = "{0}"\nSURFACE = "{1}"\n'.format(self.OP_KIND, self.SURFACE),
            encoding="utf-8")
        self.addCleanup(sys.modules.pop, stem, None)
        self.addCleanup(
            lambda p=str(caps): sys.path.remove(p) if p in sys.path else None)

    def _entry(self):
        return {"id": self.CAP_ID, "name": self.CAP_ID, "action_class": "delete",
                "risk_class": self.RISK_CLASS, "recovery_profile_ref": None,
                "declared_test_target": "copy",
                "blast_radius_cap": self.OP_CAP, "accepted": True}

    def _op(self, n, batch="or-1"):
        rows = [{"row_id": "row{0}".format(i), "intended_value": "Complete"}
                for i in range(n)]
        return Operation(surface=self.SURFACE, op_kind=self.OP_KIND,
                         batch_id=batch, params={"rows": rows})

    def _mint(self, d, run_id, population=50):
        reviewed = [{"unit_id": "row{0}".format(i), "prestate_digest": "d",
                     "intended_mutation": {"value": "Complete"},
                     "category": "status", "protected_status": False}
                    for i in range(40)]
        res = mint_run_envelope(
            run_id=run_id, capability_id=self.CAP_ID, op_kind=self.OP_KIND,
            contract_hash="ch", implementation_hash="ih", reviewed_set=reviewed,
            population_count=population, stratification_summary={},
            operator_approval_verbatim="yes",
            consent_sentence_shown="Apply changes.",
            approved_at="2026-07-19T22:45:48Z", envelope_dir=d)
        self.assertTrue(res.accepted, res.reason)
        return res.envelope

    def _run(self, d, env, n, store=None, **kw):
        store = {"row{0}".format(i): {"value": "Open"} for i in range(40)} \
            if store is None else store
        op = self._op(n)
        kwargs = dict(read_only_client=_ReadOnlyClient(store),
                      descriptor_set=[self._entry()],
                      envelope_dir=d, ledger_dir=d, project_root=d)
        kwargs.update(kw)
        env2, result = run_enveloped_operation(
            env, op, _receipt(op), _WriteClient(store), **kwargs)
        return result, store, env2

    def _record(self, d):
        paths = sorted(Path(d).glob("*.ledger.json"))
        self.assertEqual(len(paths), 1,
                         "exactly one window file expected: {0}".format(paths))
        return json.loads(paths[0].read_text(encoding="utf-8"))


# ==========================================================================
# Deliverable 1 + 3 — ONE counter, incremented ONCE for one operation
# ==========================================================================

class TestOneOperationIncrementsTheCounterOnce(_EnvelopeRunFixture):

    def test_the_record_holds_one_reserved_units_integer_equal_to_the_planned_units(self):
        # THE MEASUREMENT THAT DISCRIMINATES. Two reservations for one operation
        # against one counter would store 2n. A count keyed per operation would
        # store a mapping. Only one transition storing the planned units once
        # satisfies BOTH assertions.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-once")
            result, store, _ = self._run(d, env, 3)
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(store["row0"]["value"], "Complete")
            doc = self._record(d)
            self.assertEqual(doc["reserved_units"], 3,
                             "one operation of 3 units must reserve 3, not 6")
            self.assertNotIn("counts", doc,
                             "the per-operation key map is deleted, not renamed")

    def test_a_second_operation_accumulates_on_the_same_counter(self):
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-twice")
            store = {"row{0}".format(i): {"value": "Open"} for i in range(40)}
            # granted_this_approval is 5 for a gated op_kind at this population
            # (measured, not assumed: min(population, 5)), so 2 + 3 is the whole
            # budget and neither call may refuse.
            self.assertEqual(env.ceiling.granted_this_approval, 5)
            r1, _, _ = self._run(d, env, 2, store=store)
            r2, _, _ = self._run(d, env, 3, store=store)
            self.assertEqual((r1.status, r2.status), ("written", "written"),
                             (r1.detail, r2.detail))
            self.assertEqual(self._record(d)["reserved_units"], 5)


class TestBothCeilingsAreNamedByTheOneTransition(_EnvelopeRunFixture):
    """The two limits used to be enforced by two reservations under two keys with
    two different refusal sentences in two modules. They are now ONE transition
    over ONE counter, so the refusal has to say WHICH ceiling stopped it — and
    that has to be a typed value, because both refusals share one gate literal."""

    OP_CAP = 4          # the per-operation limit is the SMALLER one here

    def test_the_operation_ceiling_refusal_names_the_operation_ceiling(self):
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-opcap")
            # granted_this_approval is 5 here and the op cap is 4, so 5 planned
            # units exceed the OPERATION ceiling and not the run's budget: the
            # binding ceiling is unambiguous, which is what makes the pin below
            # a pin on one outcome rather than on either of two.
            self.assertEqual(env.ceiling.granted_this_approval, 5)
            self.assertLess(self.OP_CAP, env.ceiling.granted_this_approval)
            result, store, _ = self._run(d, env, 5)
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["ceiling_exceeded"],
                             wg.CEILING_OPERATION)
            self.assertEqual(result.detail["ceiling_limit"], 4)
            self.assertEqual(store["row0"]["value"], "Open",
                             "nothing may be applied")
            self.assertFalse(sorted(Path(d).glob("*.ledger.json")),
                             "a refused reservation writes nothing")

    def test_the_run_approval_ceiling_refusal_names_the_run_approval_ceiling(self):
        # THE IMPOSTOR FOR THE PIN ABOVE, run in the same shape: the only thing
        # that changes is WHICH ceiling is the smaller one, so a pin that could
        # not tell them apart would be satisfied by both.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-granted", population=3)
            granted = env.ceiling.granted_this_approval
            self.assertEqual(granted, 3, "population 3 grants 3")
            self.assertLess(granted, self.OP_CAP,
                            "the run's budget must be the binding ceiling here")
            result, store, _ = self._run(d, env, 4)
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail["ceiling_exceeded"],
                             wg.CEILING_RUN_APPROVAL)
            self.assertEqual(result.detail["ceiling_limit"], 3)
            self.assertNotEqual(result.detail["ceiling_exceeded"],
                                wg.CEILING_OPERATION)
            self.assertEqual(store["row0"]["value"], "Open")

    def test_when_both_ceilings_are_exceeded_the_tighter_one_is_named(self):
        # THE CASE NO OTHER TEST REACHES, and a mutation battery is how that was
        # found: with only one ceiling ever exceeded, "name the smallest limit"
        # and "name the largest" are the same instruction, so the tie-break was
        # unfalsifiable for want of an input rather than for want of a guard.
        # Here BOTH are exceeded and their limits differ, so exactly one of the
        # two possible rules can satisfy this.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-both", population=5)
            granted = env.ceiling.granted_this_approval
            self.assertEqual(granted, 5)
            self.assertLess(self.OP_CAP, granted, "the two limits must differ")
            result, _store, _ = self._run(d, env, 6)
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(sorted(result.detail["ceilings"].values()),
                             [self.OP_CAP, granted],
                             "both ceilings must be in play for this to measure "
                             "the tie-break at all")
            self.assertEqual(result.detail["ceiling_exceeded"],
                             wg.CEILING_OPERATION,
                             "the TIGHTER limit is the one named")
            self.assertEqual(result.detail["ceiling_limit"], self.OP_CAP)

    def test_the_two_ceiling_names_are_distinct_tokens(self):
        # A discriminator whose two values are equal discriminates nothing.
        self.assertNotEqual(wg.CEILING_RUN_APPROVAL, wg.CEILING_OPERATION)


class TestTheRunApprovalCeilingStillBindsAnUngatedOpKind(_EnvelopeRunFixture):
    """THE PROPERTY THE PLACEMENT DECISION TURNS ON. Five of the ten shipped
    op_kinds are ``reversible_external``, which this gate does not cap — for
    those the run's approved budget is the ONLY blast-radius bound there is.
    Placing the one transition anywhere the ungated permit does not reach would
    delete that bound, silently, for half the shipped op_kinds."""

    RISK_CLASS = "reversible_external"
    OP_CAP = None

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(),
            dependency_set=(), verifier_set=(),
            introduces_persistent_binding=False,
            risk_class="reversible_external", read_only_scope="fixture.readonly")
        register_read_facade(self.OP_KIND, _Facade)
        register_adapter(self.OP_KIND, _RowsAdapter())

    def test_an_ungated_op_kind_still_consumes_and_still_hits_the_budget(self):
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-ungated", population=6)
            self.assertEqual(env.ceiling.granted_this_approval, 6)
            store = {"row{0}".format(i): {"value": "Open"} for i in range(40)}
            r1, _, _ = self._run(d, env, 4, store=store)
            self.assertEqual(r1.status, "written", r1.detail)
            self.assertEqual(self._record(d)["reserved_units"], 4,
                             "an ungated op_kind must still consume the budget")
            r2, _, _ = self._run(d, env, 4, store=store)
            self.assertEqual(r2.status, "refused",
                             "4 + 4 > 6 must refuse on the run's own budget")
            self.assertEqual(r2.detail["ceiling_exceeded"],
                             wg.CEILING_RUN_APPROVAL)
            self.assertEqual(self._record(d)["reserved_units"], 4,
                             "a refusal increments nothing")


# ==========================================================================
# Deliverable 2 — the dynamic key is DELETED as an enforcement input, on BOTH
# implementations. Asked of the code's STRUCTURE with `ast`/`inspect`, because a
# text search cannot answer whether a parameter exists.
# ==========================================================================

class TestTheDynamicKeyIsGoneFromBothImplementations(unittest.TestCase):

    def _module_tree(self):
        src = Path(wg.__file__).read_text(encoding="utf-8")
        return ast.parse(src), src

    def test_no_ledger_key_helper_is_defined_anywhere_in_the_gate(self):
        tree, _src = self._module_tree()
        names = [n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        # Positive control: the query DOES find functions in this module, so a
        # zero below is an absence and not a broken query.
        self.assertIn("resolve_effective_cap", names)
        self.assertNotIn("_ledger_key", names)
        self.assertFalse(hasattr(wg, "_ledger_key"))

    def test_neither_reserve_takes_a_key(self):
        for cls in (wg.InvocationLedger, wg.PersistentInvocationLedger):
            params = list(inspect.signature(cls.reserve).parameters)
            self.assertNotIn("key", params, cls.__name__)
            self.assertIn("units", params, cls.__name__)
            self.assertIn("ceilings", params, cls.__name__)

    def test_neither_ledger_exposes_a_keyed_counter(self):
        for cls in (wg.InvocationLedger, wg.PersistentInvocationLedger):
            self.assertFalse(hasattr(cls, "count"),
                             "{0} still exposes a keyed count".format(cls.__name__))
            self.assertNotIn("key", list(inspect.signature(cls.record).parameters))

    def test_the_in_memory_window_is_still_this_instances_lifetime(self):
        # The in-memory ledger's per-instance window is a DOCUMENTED decision,
        # not a defect: one trial invocation is one window because each carries
        # its own freshly typed approval. Deleting the key must not change it.
        a = wg.InvocationLedger()
        b = wg.InvocationLedger()
        a.record(2)
        self.assertEqual(a.reserved_units, 2)
        self.assertEqual(b.reserved_units, 0,
                         "a second instance is a second window, deliberately")


# ==========================================================================
# Deliverable 4 — a live gated write refuses a counter store that does not
# survive the invocation. Keyed on the EFFECTIVE TARGET, never on the class.
# ==========================================================================

class TestALiveGatedWriteRefusesAProcessLocalCounterStore(_EnvelopeRunFixture):
    """``run_enveloped_operation`` accepts ``cap_ledger`` and uses whatever it is
    handed, constructing the disk-authoritative window only when handed nothing.
    So an agent-authored caller could supply a process-local counter and the
    limit would restart on every invocation — the reset defect one layer out.

    THE REFUSAL KEYS ON THE EFFECTIVE TARGET. A process-local window is
    legitimate on the trial path (one invocation is one window there, backed by
    a freshly typed approval) and on a dry run (which never reaches the outside
    system). A refusal keyed on the ledger's class would break both."""

    def test_a_live_target_refuses_a_process_local_counter_store(self):
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-inmem")
            result, store, _ = self._run(
                d, env, 1, target="live", cap_ledger=wg.InvocationLedger())
            self.assertEqual(result.status, "refused", result.detail)
            self.assertEqual(result.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE)
            self.assertEqual(store["row0"]["value"], "Open",
                             "nothing may be applied")

    def test_the_same_run_with_no_supplied_ledger_is_written(self):
        # THE FALSIFIER FOR THE CHECK ABOVE, and the fresh-emit shape: the
        # scaffold forwards None, the disk-authoritative window is constructed
        # for the caller, and this must NOT fire. Three consecutive cuts in this
        # family shipped a fail-closed check that fired on every fresh build.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-none")
            result, store, _ = self._run(d, env, 1, target="live")
            self.assertEqual(result.status, "written", result.detail)
            self.assertEqual(store["row0"]["value"], "Complete")

    def test_a_dry_run_still_accepts_a_process_local_counter_store(self):
        # IMPOSTOR 1. The sanctioned standing-automation primitive passes
        # dry_run and a process-local counter; it must be untouched.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-dry")
            result, store, _ = self._run(
                d, env, 1, target="dry_run", cap_ledger=wg.InvocationLedger())
            self.assertNotEqual(
                result.detail.get(wg.REFUSAL_CONDITION_KEY),
                wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE,
                "a dry run never reaches the outside system")
            self.assertEqual(store["row0"]["value"], "Open",
                             "a dry run applies nothing, by the adapter's own rule")

    def test_the_live_bounded_trial_target_still_accepts_a_process_local_store(self):
        # IMPOSTOR 2, at the gate itself, because the trial's own entry point
        # does not run under an envelope. The trial target is live-bounded and
        # reaches the same funnel; its per-invocation window is deliberate.
        op = self._op(1)
        decision = wg.evaluate_write_gate(
            op, target=wg.TRIAL_TARGET, descriptor_set=[dict(
                self._entry(), accepted=False,
                declared_test_target=wg.TRIAL_TARGET)],
            cap_ledger=wg.InvocationLedger(), capability_id=self.CAP_ID,
            bound_surface=self.SURFACE, n_units=1)
        self.assertTrue(decision.permitted,
                        decision.refusal.detail if decision.refusal else None)

    def test_the_durability_is_a_declared_value_on_each_implementation(self):
        # Never inferred from the class's position in an inheritance chain: the
        # gate joins on a declared value, and silence is not disk-authoritative.
        self.assertEqual(wg.PersistentInvocationLedger.WINDOW_DURABILITY,
                         wg.WINDOW_DURABILITY_DISK_AUTHORITATIVE)
        self.assertEqual(wg.InvocationLedger.WINDOW_DURABILITY,
                         wg.WINDOW_DURABILITY_PROCESS_LOCAL)
        self.assertNotEqual(wg.WINDOW_DURABILITY_DISK_AUTHORITATIVE,
                            wg.WINDOW_DURABILITY_PROCESS_LOCAL)


if __name__ == "__main__":
    unittest.main()
