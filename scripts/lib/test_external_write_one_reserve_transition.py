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
from external_write.consent_narration import (  # noqa: E402
    FORBIDDEN_INTERNAL_TERMS,
)
from test_external_write_write_gate import (  # noqa: E402
    _DeclaredDurableLedger,   # a counter store DECLARING the window survives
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

    def _run(self, d, env, n, store=None, receipt=None, **kw):
        store = {"row{0}".format(i): {"value": "Open"} for i in range(40)} \
            if store is None else store
        op = self._op(n)
        kwargs = dict(read_only_client=_ReadOnlyClient(store),
                      descriptor_set=[self._entry()],
                      envelope_dir=d, ledger_dir=d, project_root=d)
        kwargs.update(kw)
        env2, result = run_enveloped_operation(
            env, op, _receipt(op) if receipt is None else receipt,
            _WriteClient(store), **kwargs)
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
            self.assertEqual(result.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_BLAST_RADIUS_CAP_REACHED)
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
            self.assertEqual(result.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_BLAST_RADIUS_CAP_REACHED)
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
            self.assertEqual(result.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_BLAST_RADIUS_CAP_REACHED)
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
            self.assertEqual(r2.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_BLAST_RADIUS_CAP_REACHED)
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
            self.assertEqual(result.status, "written", result.detail)
            self.assertNotEqual(
                result.detail.get(wg.REFUSAL_CONDITION_KEY),
                wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE,
                "a dry run never reaches the outside system")
            self.assertEqual(store["row0"]["value"], "Open",
                             "a dry run applies nothing, by the adapter's own rule")

    def test_a_direct_live_gate_call_with_no_run_budget_refuses_it_too(self):
        # THE RESIDUAL, CLOSED. This check used to require a run budget to be
        # present before it would look at the counter store at all, so a direct
        # gate call on a live target with a process-local store enforced a
        # per-operation limit that restarted on every invocation — a limit that
        # restarts is a limit that does not exist. "No production caller reaches
        # that state today" is the argument this family has had falsified three
        # times (a fresh build that shared the read gap; a provisioner hook that
        # was None in every deployment; an adapter filename that diverged from
        # the convention every consumer assumed), so the state is refused rather
        # than reasoned about.
        op = self._op(1)
        decision = wg.evaluate_write_gate(
            op, target=wg.LIVE_TARGET, descriptor_set=[self._entry()],
            cap_ledger=wg.InvocationLedger(), capability_id=self.CAP_ID,
            bound_surface=self.SURFACE, n_units=1)
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                         wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE)

    def test_an_absent_counter_store_is_answered_by_the_absent_refusal(self):
        # IMPOSTOR 3, and the ordering it pins. The durability check used to run
        # ABOVE the absent-store check, so a caller that supplied NO store was
        # told its record "is being kept only for as long as this one run of the
        # program" — about a record that does not exist — and handed a repair
        # ("stop supplying your own") addressed to something it had not done.
        # Absence has its own condition and its own sentence.
        op = self._op(1)
        decision = wg.evaluate_write_gate(
            op, target=wg.LIVE_TARGET, descriptor_set=[self._entry()],
            cap_ledger=None, capability_id=self.CAP_ID,
            bound_surface=self.SURFACE, n_units=1, run_ceiling=5)
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                         wg.CONDITION_LEDGER_ABSENT)
        self.assertNotIn("only for as long as this one run",
                         decision.refusal.detail["reason"])

    def test_a_store_declaring_no_durability_at_all_is_refused(self):
        # THE HEADLINE PROPERTY OF THIS CHECK — "declared, never inferred;
        # omission is not standing" — and until now it had no test. The
        # parameter is annotated `Any` precisely so a third implementation is
        # admissible, so the case that matters is a store that answers the
        # question with silence. `getattr(..., None)` is what makes silence
        # refuse; without it a third store acquires disk-authoritative standing
        # by saying nothing.
        class _SilentStore:
            def reserve(self, units, ceilings):  # pragma: no cover - must not run
                raise AssertionError("the gate must refuse before reserving")

        self.assertFalse(hasattr(_SilentStore, "WINDOW_DURABILITY"))
        op = self._op(1)
        decision = wg.evaluate_write_gate(
            op, target=wg.LIVE_TARGET, descriptor_set=[self._entry()],
            cap_ledger=_SilentStore(), capability_id=self.CAP_ID,
            bound_surface=self.SURFACE, n_units=1, run_ceiling=5)
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                         wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE)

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


# ==========================================================================
# A PREVIEW SPENDS NOTHING — and the sentence about what the allowance counts
# has to be true of the count it is printed next to.
# ==========================================================================

class TestAPreviewSpendsNoAllowance(_EnvelopeRunFixture):
    """A dry run is a preview of whether the real write WOULD be permitted; the
    adapter guarantees it never reaches the outside system. Collapsing the two
    reservations into one counter briefly made the preview spend the same
    allowance the live write spends, so previewing an operation could refuse the
    operation being previewed. It must not: nothing was changed, so nothing is
    counted."""

    OP_CAP = 2

    def test_a_dry_run_under_an_envelope_reserves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-preview")
            result, store, _ = self._run(d, env, 2, target="dry_run")
            self.assertEqual(result.status, "written", result.detail)
            self.assertTrue(result.detail["dry_run"])
            self.assertEqual(store["row0"]["value"], "Open",
                             "a preview applies nothing")
            self.assertFalse(sorted(Path(d).glob("*.ledger.json")),
                             "a preview writes no count at all")

    def test_previewing_an_operation_does_not_refuse_the_operation(self):
        # THE MEASURED REGRESSION, as a test. Cap 2, granted 5: the live op
        # alone fits. It refused only because the preview's units sat on the
        # same counter.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-preview-then-live")
            store = {"row{0}".format(i): {"value": "Open"} for i in range(40)}
            self.assertEqual(env.ceiling.granted_this_approval, 5)
            preview, _, _ = self._run(d, env, 2, store=store, target="dry_run")
            self.assertEqual(preview.status, "written", preview.detail)
            live, _, _ = self._run(d, env, 2, store=store, target="live")
            self.assertEqual(live.status, "written", live.detail)
            self.assertEqual(store["row0"]["value"], "Complete")
            self.assertEqual(self._record(d)["reserved_units"], 2,
                             "only the live operation's units are counted")

    def test_the_allowance_sentence_does_not_claim_the_items_were_changed(self):
        # THE SENTENCE IS PINNED AGAINST THE SEMANTICS IT SITS NEXT TO, because
        # this error class was fixed one clause away from here and immediately
        # reintroduced. The count is RESERVED, not applied: this run reserves 2
        # units, is then refused by receipt validation with nothing applied, and
        # the reservation stands (the safe direction for a limit). The next
        # operation's refusal reports that count — so a sentence saying the
        # allowance is "counted in items changed" is false about the very number
        # printed beside it.
        with tempfile.TemporaryDirectory() as d:
            self._module(d)
            env = self._mint(d, "run-reserved-not-applied")
            store = {"row{0}".format(i): {"value": "Open"} for i in range(40)}
            refused, _, _ = self._run(
                d, env, 2, store=store, target="live",
                receipt={"approved_operation_digest": "not-this-operation",
                         "expires_at": "2099-01-01T00:00:00Z"})
            self.assertEqual(refused.status, "refused", refused.detail)
            self.assertEqual(store["row0"]["value"], "Open",
                             "nothing was changed by the refused operation")
            self.assertEqual(self._record(d)["reserved_units"], 2,
                             "the reservation stands — this is the count the "
                             "next refusal will report")
            capped, _, _ = self._run(d, env, 1, store=store, target="live")
            self.assertEqual(capped.status, "refused", capped.detail)
            self.assertEqual(capped.detail["units_consumed_before"], 2)
            reason = capped.detail["reason"]
            self.assertNotIn("counted in items changed", reason,
                             "two of these units changed nothing")
            self.assertIn("counted in the items this run has set out to change",
                          reason,
                          "the sentence must name what the count actually is")


# ==========================================================================
# THE GUARDS THE COLLAPSE ADDED THAT HAD NO TEST — silence refuses, and a
# record's count may not be minted as a float, a bool, a string or a negative.
# ==========================================================================

class TestSilenceRefusesAtTheReserve(unittest.TestCase):
    """`_first_exceeded`'s empty-ceiling arm is this module's implementation of
    "nothing may pass by default". A caller with nothing to enforce must not
    reach a reserve at all, so an empty ceiling tuple is a limit of ZERO and not
    "no limit" — and `reserve` is an emitted public method, so a direct caller
    can hand it one."""

    def test_an_empty_ceiling_tuple_is_a_limit_of_zero_not_no_limit(self):
        self.assertEqual(wg._first_exceeded(0, 1, ()),
                         wg.ReserveCeiling(wg.CEILING_OPERATION, 0))

    def test_the_in_memory_reserve_refuses_an_empty_ceiling_tuple(self):
        led = wg.InvocationLedger()
        outcome = led.reserve(1, ())
        self.assertFalse(outcome.reserved)
        self.assertEqual(outcome.refusal, "cap")
        self.assertEqual(outcome.ceiling_exceeded, wg.CEILING_OPERATION)
        self.assertEqual(led.reserved_units, 0,
                         "a refused reservation consumes nothing")

    def test_a_declared_ceiling_with_headroom_still_admits(self):
        # THE IMPOSTOR, and it is what makes the two pins above measure the
        # EMPTY-tuple arm rather than a function that refuses everything: the
        # same call with one declared ceiling that has headroom admits.
        self.assertIsNone(
            wg._first_exceeded(0, 1, (wg.ReserveCeiling("declared", 5),)))
        self.assertTrue(wg.InvocationLedger().reserve(
            1, (wg.ReserveCeiling("declared", 5),)).reserved)

    def test_the_empty_tuple_refuses_a_zero_unit_request_too(self):
        # MEASURED, and it corrects the arm's own docstring rather than the arm.
        # The docstring said it "refuses any POSITIVE request", which reads as
        # though a zero-unit request would be admitted through the empty tuple.
        # It is not: the arm refuses before looking at the request at all, which
        # is the stricter reading and the one the sentence beside it already
        # states — a caller with nothing to enforce must not reach a reserve.
        self.assertEqual(wg._first_exceeded(0, 0, ()),
                         wg.ReserveCeiling(wg.CEILING_OPERATION, 0))


class TestTheRecordsCountCannotBeMintedAsSomethingElse(unittest.TestCase):
    """`encode_ledger_document` is the ONE writer of the payload. The decoder
    refuses a non-integer or negative count on the next read, but a record that
    should never have been written is a record whose own writer let it through,
    and the constructor's contract had no test of its own."""

    def _scope(self):
        return wg.LedgerScope(
            run_id="r", capability_id="c", op_kind="k", contract_hash="ch",
            implementation_hash="ih", reviewed_set_digest="rsd")

    def test_an_integer_count_is_accepted(self):
        # The positive control: the guards below refuse for the value's TYPE and
        # SIGN, not because nothing is acceptable.
        doc = wg.encode_ledger_document(self._scope(), 3)
        self.assertEqual(doc["reserved_units"], 3)
        self.assertEqual(doc["schema"], wg.LEDGER_SCHEMA_V2)

    def test_a_non_integer_count_is_refused_by_type(self):
        for value in (1.0, "3", None, True):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    wg.encode_ledger_document(self._scope(), value)

    def test_a_negative_count_is_refused_by_sign(self):
        with self.assertRaises(ValueError):
            wg.encode_ledger_document(self._scope(), -1)


# ==========================================================================
# THE NEW SENTENCES, INSIDE A LEAK SCAN
#
# Three leak scans already exist — over the decoder's conditions, over the gate's
# undecodable sentence, and over the run path's two. NONE of them drives the
# sentences this change wrote, so the guard built for that class did not reach
# them: the durability refusal, both ceiling refusals and the unnamed one, the
# three repair sentences, and the two rewritten surface-binding sentences.
#
# It is a TEST, not an assertion wired into the refusal path. A raising check at a
# refusal site is the defect a refusal exists to avoid — a traceback reaching a
# non-technical operator instead of a sentence — and that idea was declined once
# already for exactly that reason.
#
# SCOPED TO THE SENTENCES THIS CHANGE OWNS, and the scope is stated rather than
# implied: six of the module's other refusal reasons do contain a listed term
# (`op_kind`, `risk_class`, `capability_id`, and two more), all of them older than
# this change. A module-wide scan would fail on those, so widening this one is a
# separate piece of work with its own decision to make about each of the six.
# ==========================================================================

class TestTheNewRefusalSentencesNameNoInternalField(_EnvelopeRunFixture):

    OP_CAP = 25

    def _terms(self):
        terms = tuple(FORBIDDEN_INTERNAL_TERMS)
        # A zero from a scan is as suspect as a zero from a search. Two positive
        # controls: the list is the real one, and it does catch the class of leak
        # this scan exists for.
        self.assertGreaterEqual(len(terms), 30)
        planted = "LedgerScope.contract_hash must be a non-blank string"
        self.assertEqual([t for t in terms if t in planted], ["contract_hash"])
        return terms

    def _refusal_reason(self, **kw):
        op = kw.pop("op", None) or self._op(1)
        kwargs = dict(target=wg.LIVE_TARGET, descriptor_set=[self._entry()],
                      capability_id=self.CAP_ID, bound_surface=self.SURFACE,
                      n_units=1)
        kwargs.update(kw)
        decision = wg.evaluate_write_gate(op, **kwargs)
        self.assertFalse(decision.permitted, kwargs)
        return (decision.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                decision.refusal.detail["reason"])

    def test_no_sentence_this_change_wrote_names_an_internal_field(self):
        terms = self._terms()
        capped_op = _DeclaredDurableLedger()
        capped_op.record(4)
        capped_run = _DeclaredDurableLedger()
        capped_run.record(2)
        cases = [
            # the two rewritten surface-binding sentences
            self._refusal_reason(bound_surface=None),
            self._refusal_reason(op=Operation(
                surface="somewhere_else", op_kind=self.OP_KIND, batch_id="or-1",
                params={"rows": [{"row_id": "row0",
                                  "intended_value": "Complete"}]})),
            # no counter store, and a store that does not survive the invocation
            self._refusal_reason(cap_ledger=None, run_ceiling=5),
            self._refusal_reason(cap_ledger=wg.InvocationLedger(), run_ceiling=5),
            # both ceiling arms, each the binding one
            self._refusal_reason(cap_ledger=capped_op, run_ceiling=100,
                                 descriptor_set=[dict(self._entry(),
                                                      blast_radius_cap=4)]),
            self._refusal_reason(cap_ledger=capped_run, run_ceiling=2),
        ]
        # The population this loop claims to cover, asserted rather than assumed:
        # six distinct conditions/arms, no two the same outcome.
        self.assertEqual(len(cases), 6)
        self.assertEqual(
            [c[0] for c in cases],
            [wg.CONDITION_BOUND_SURFACE_ABSENT, wg.CONDITION_BOUND_SURFACE_MISMATCH,
             wg.CONDITION_LEDGER_ABSENT, wg.CONDITION_LEDGER_NOT_DISK_AUTHORITATIVE,
             wg.CONDITION_BLAST_RADIUS_CAP_REACHED,
             wg.CONDITION_BLAST_RADIUS_CAP_REACHED])
        for condition, reason in cases:
            leaked = [t for t in terms if t in reason]
            self.assertEqual(leaked, [], f"{condition}: {reason}")

    def test_no_repair_sentence_names_an_internal_field(self):
        terms = self._terms()
        for name in (wg.CEILING_RUN_APPROVAL, wg.CEILING_OPERATION, None,
                     "a_third_ceiling"):
            sentence = wg.ceiling_repair_instruction(name)
            self.assertTrue(sentence.strip(), name)
            self.assertEqual([t for t in terms if t in sentence], [], name)

    def test_the_unnamed_ceiling_sentence_names_no_internal_field_either(self):
        # Reached by construction rather than through the gate, because neither
        # implementation of `reserve` in this module produces it — see the arm's
        # own comment for why it exists anyway.
        terms = self._terms()
        outcome = wg.ReserveOutcome(False, 7, "cap")
        decision = wg._reserve_refusal(
            self._op(1), outcome,
            (wg.ReserveCeiling(wg.CEILING_RUN_APPROVAL, 25),), 1)
        reason = decision.refusal.detail["reason"]
        self.assertEqual([t for t in terms if t in reason], [], reason)


class TestAnUnnamedCeilingNamesNothing(_EnvelopeRunFixture):
    """`ReserveOutcome` keeps a three-argument construction working and the counter
    store is joined on a DECLARED property rather than a type, so a third store is
    an invited shape. When one refuses on a ceiling without saying which, the
    refusal must not invent the answer: the arms this replaces named the
    per-operation limit and reported its limit as ZERO."""

    def _unnamed(self):
        return wg._reserve_refusal(
            self._op(1), wg.ReserveOutcome(False, 7, "cap"),
            (wg.ReserveCeiling(wg.CEILING_RUN_APPROVAL, 25),), 1)

    def test_no_ceiling_is_named_and_no_limit_is_invented(self):
        detail = self._unnamed().refusal.detail
        self.assertEqual(detail[wg.REFUSAL_CONDITION_KEY],
                         wg.CONDITION_BLAST_RADIUS_CAP_REACHED)
        self.assertNotIn("ceiling_exceeded", detail)
        self.assertNotIn("ceiling_limit", detail)
        self.assertNotIn("blast_radius_cap", detail)
        self.assertNotIn("(0 item(s))", detail["reason"])
        # What IS known is still reported: the limits in force and the count read.
        self.assertEqual(detail["ceilings"], {wg.CEILING_RUN_APPROVAL: 25})
        self.assertEqual(detail["units_consumed_before"], 7)

    def test_a_named_ceiling_still_reports_its_own_limit(self):
        # THE IMPOSTOR. Same construction, one respect different: the outcome names
        # the ceiling. The fields the arm above omits must be present and true, so
        # the omission above is the unnamed case and not a field that was deleted.
        decision = wg._reserve_refusal(
            self._op(1),
            wg.ReserveOutcome(False, 7, "cap", None, wg.CEILING_RUN_APPROVAL),
            (wg.ReserveCeiling(wg.CEILING_RUN_APPROVAL, 25),), 1)
        detail = decision.refusal.detail
        self.assertEqual(detail["ceiling_exceeded"], wg.CEILING_RUN_APPROVAL)
        self.assertEqual(detail["ceiling_limit"], 25)
        self.assertEqual(detail["blast_radius_cap"], 25)
        self.assertIn("(25 item(s))", detail["reason"])

    def test_a_named_ceiling_that_is_not_in_force_invents_no_limit_either(self):
        # The second half of the same defect: the name was looked up in the
        # ceilings that were passed and a miss produced ZERO. A store naming a
        # ceiling nobody declared is as unanswerable as one naming none.
        detail = wg._reserve_refusal(
            self._op(1),
            wg.ReserveOutcome(False, 7, "cap", None, "a_third_ceiling"),
            (wg.ReserveCeiling(wg.CEILING_RUN_APPROVAL, 25),), 1).refusal.detail
        self.assertNotIn("ceiling_limit", detail)
        self.assertNotIn("(0 item(s))", detail["reason"])


if __name__ == "__main__":
    unittest.main()
