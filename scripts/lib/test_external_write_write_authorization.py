"""Tests for the AUTHORIZE/EXECUTE SPLIT — `external_write.write_authorization`.

The seam under test:

    plan -> preflight -> authorize through the EXISTING live-bounded funnel
         -> AuthorizedPlan -> ordinary executor OR journaled trial executor

Three properties matter more than the rest, and each has its own class below.

1. THE PREFLIGHT IS UNAVOIDABLE, not merely present. A gate that exists off the
   enforced path is worth nothing, and that is the failure this package has
   shipped repeatedly: a provisioner hook that was None in every deployment, a
   migration function with no callers, a trust primitive that was a wrapper
   nobody called — each green because a test proved the FUNCTION worked. So the
   tests here do not merely check that the preflight answers correctly when
   called. They check, structurally, that the real flow cannot reach an executor
   without it: exactly one construction site for the authorization carrier, one
   caller of the preflight, a private construction token, and fail-closed
   post-conditions re-validated on the carrier at consumption time.

2. THERE IS EXACTLY ONE AUTHORIZATION IMPLEMENTATION. Any second copy IS the
   defect class — "two paths that must agree" has caused four of the last five
   defects in this family. Proven by AST over the real package source (a text
   search cannot answer a question about code structure), not by reading.

3. NOTHING IS RELAXED FOR A TRIAL. No cap is duplicated, no ledger is
   duplicated, no flag relaxes enforcement. A trial traverses the gate's
   existing live-bounded branch and is still refused without a declaration,
   without a ledger, over the cap, while paused, and without a valid receipt.
   The one relaxation is the one that branch already grants to every caller:
   `accepted: true` is not required pre-acceptance, but a DECLARATION is.

The journaled trial executor itself is a separate concern and does not exist
yet. `_TrialExecutorDouble` below is a TEST DOUBLE — it lives in this file only,
proves the carrier is consumable by a second executor, and asserts the shape the
real one will consume. Nothing in the package's production code refers to it.

Uses stub clients only; no network, and no test here touches the real project's
ambient `.wizard/paused-mechanisms` state.
"""

import ast
import copy
import dataclasses
import json
import pickle
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import adapters as adapters_mod  # noqa: E402
from external_write import scan, zones  # noqa: E402
from external_write import trial_eligibility as te  # noqa: E402
from external_write import write_authorization as wa  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write.adapter_registry import (  # noqa: E402
    get_dispatch, register_adapter, unregister_adapter,
)
from external_write.contracts import (  # noqa: E402
    OPERATION_CONTRACTS, OperationContract, WRITE_AFFECTING_MODULES,
    register_contract,
)
from external_write.lifecycle_test_fixtures import (  # noqa: E402
    hermetic_paused_mechanisms,
)
from external_write.operations import EffectUnit, Operation  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    COPY_SURFACE, LIVE_BOUNDED_TEST_TARGETS, InvocationLedger,
)

_EXTERNAL_WRITE_DIR = _AGENTS_LIB / "external_write"
# The module under test, spelled as the guards below report paths: relative to
# the `wizard/` distribution root, so a same-named file elsewhere is distinct.
_WA_REL = "agents/lib/external_write/write_authorization.py"


# ---------------------------------------------------------------------------
# Fixtures: a trial-eligible adapter shape, and the surfaces around it.
#
# The fixture reproduces the CONTRACT SHAPE of a compliant adapter (absolute
# prior-state restore, both evidence predicates, an undo_ref per unit). It is
# not a claim about any real operator-authored adapter: only ONE shipped
# op_kind is fully trial-eligible today, and this file never asserts otherwise.
# ---------------------------------------------------------------------------

class _RecordingClient:
    """Write-capable stand-in. Records every mutation so a test can assert that
    a refusal really did write NOTHING, rather than trusting that it didn't."""

    def __init__(self):
        self.applied = []
        self.undone = []

    def set_exact_labels(self, message_id, label_ids):
        self.applied.append((message_id, list(label_ids)))

    def restore_exact_labels(self, message_id, label_ids):
        self.undone.append((message_id, list(label_ids)))


class _CompliantAdapter:
    """Trial-eligible against every preflight clause: an undo_ref per unit, both
    evidence predicates as real callables, and an absolute prior-state restore
    declared on the same class that defines the `undo_one` it describes."""

    UNDO_IS_ABSOLUTE_STATE_RESTORE = True

    def plan(self, params):
        units = []
        for m in (params or {}).get("messages", []):
            mid = m["message_id"]
            units.append(EffectUnit(
                unit_id=mid,
                target_ref={"message_id": mid},
                undo_ref={"message_id": mid,
                          "prior_label_ids": list(m.get("prior_label_ids", ()))},
            ))
        return units

    def apply_one(self, raw_client, unit):
        raw_client.set_exact_labels(unit.target_ref["message_id"], ["TRASH"])

    def undo_one(self, raw_client, unit):
        raw_client.restore_exact_labels(unit.undo_ref["message_id"],
                                        unit.undo_ref["prior_label_ids"])

    def verify_one(self, observer, unit):
        return {"current_label_ids": list(observer.get_message(unit.unit_id))}

    def verify_apply_landed(self, evidence):
        return bool(evidence.poststate.get("is_trashed"))

    def verify_undo_restored(self, evidence):
        return bool(evidence.poststate.get("matches_prestate"))


class _UnreversibleAdapter(_CompliantAdapter):
    """Identical in every respect EXCEPT that its plan carries no undo_ref, so
    exactly ONE preflight clause refuses it. Used to prove a refusal comes from
    the preflight and not from some other part of the flow."""

    def plan(self, params):
        return [EffectUnit(unit_id=m["message_id"],
                           target_ref={"message_id": m["message_id"]},
                           undo_ref=None)
                for m in (params or {}).get("messages", [])]


class _TrialExecutorDouble:
    """TEST DOUBLE for the journaled trial executor that does not exist yet.

    Its only purpose is to prove the seam: a second executor can consume the
    SAME `AuthorizedPlan` the ordinary executor consumes, and it has no other
    source of units, dispatch or authority. It deliberately reads everything off
    the plan — it never re-plans, never re-resolves the dispatch, and never
    consults the gate itself.

    It also asserts what the real executor will be built to assert: it refuses
    anything that is not a trial-intent plan. That check lives HERE, in a
    double, rather than as a zero-caller guard in production code.
    """

    def __init__(self):
        self.journal = []

    def execute(self, plan, raw_client):
        if not isinstance(plan, wa.AuthorizedPlan):
            raise AssertionError("a trial executor takes an AuthorizedPlan")
        if plan.intent != wa.EXECUTION_INTENT_TRIAL:
            raise AssertionError("not a trial-intent plan")
        for unit in plan.units:
            # A real executor writes this entry to disk BEFORE the mutation.
            self.journal.append({"unit_id": unit.unit_id,
                                 "capsule": plan.recovery_capsules[unit.unit_id],
                                 "state": "apply_intended"})
            plan.dispatch.apply_one(plan.dispatch.instance, raw_client, unit)
            self.journal[-1]["state"] = "apply_attempted"
        return self.journal


def _receipt(op, *, valid=True):
    import hashlib
    digest = hashlib.sha256(op.canonical_repr().encode()).hexdigest()
    delta = timedelta(seconds=900) if valid else timedelta(seconds=-900)
    expires_at = (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"approved_operation_digest": digest, "expires_at": expires_at}


# The capability's declared IDENTITY. Deliberately NOT `SURFACE`: the gate selects a
# descriptor entry by the running capability's identity, so a fixture whose entry id and
# operation surface are the same string cannot distinguish an identity join from a
# surface join, and would keep passing if the join regressed to the surface.
CAPABILITY_ID = "fixture_capability"


def _entry(*, id=CAPABILITY_ID, risk_class="sensitive_data",
           blast_radius_cap=25, declared_test_target="native_undo",
           recovery_profile_ref=None, accepted=False):
    return {"id": id, "name": id, "action_class": "modify",
            "risk_class": risk_class, "recovery_profile_ref": recovery_profile_ref,
            "declared_test_target": declared_test_target,
            "blast_radius_cap": blast_radius_cap, "accepted": accepted}


_UNSET = object()


def _ledger_units(ledger_dir):
    """The `reserved_units` of every durable window record in `ledger_dir`.

    Filtered on the package's own declared suffix, never on "every file present":
    the store writes a sibling lock beside each record, and a reader that decoded
    that as JSON would die on it -- an instrument defect that reads as a mechanism
    defect. An absent directory answers `[]`, which is the correct observation for
    a refusal that constructed nothing."""
    d = Path(ledger_dir)
    if not d.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8"))["reserved_units"]
            for p in sorted(d.iterdir())
            if p.name.endswith(write_gate.LEDGER_FILE_SUFFIX)]


class _Base(unittest.TestCase):
    """Registration hygiene: the adapter + contract registries are module-global,
    so every fixture registration is undone on teardown."""

    OP_KIND = "fixture.authorization.set_exact_labels"
    SURFACE = "fixture_surface"

    def setUp(self):
        self.client = _RecordingClient()
        self.ledger = InvocationLedger()
        # A trial's blast-radius record is CONSTRUCTED by the kernel now, so every
        # trial authorized in this file writes one. Two things follow, and both are
        # done here rather than per test:
        #
        #   * the ambient default is patched, because it is RELATIVE and would
        #     otherwise resolve against the working directory of the test run. That
        #     is not hypothetical -- the first run of this change created
        #     `wizard/scripts/lib/security/invocation_ledgers/<hash>.ledger.json`
        #     inside the repository;
        #   * the name patched is the one the CODE READS. `write_authorization`
        #     imports the default by value at module scope, so patching
        #     `write_gate.DEFAULT_LEDGER_DIR` rebinds a name nothing under test
        #     consults -- which is exactly how that stray record came to be written
        #     while the test believed it was isolated.
        _ambient = tempfile.TemporaryDirectory()
        self.addCleanup(_ambient.cleanup)
        self.ledger_dir = _ambient.name
        _patch = mock.patch.object(wa, "DEFAULT_LEDGER_DIR", _ambient.name)
        _patch.start()
        self.addCleanup(_patch.stop)

    def register(self, adapter=None, *, op_kind=None, risk_class="sensitive_data",
                 blast_radius_cap=25):
        op_kind = op_kind or self.OP_KIND
        register_adapter(op_kind, adapter if adapter is not None else _CompliantAdapter())
        self.addCleanup(unregister_adapter, op_kind)
        register_contract(OperationContract(
            op_kind=op_kind, writes=("labels",), produces=(),
            dependency_set=WRITE_AFFECTING_MODULES,
            verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False,
            risk_class=risk_class, requires_accepted_phase=True,
            blast_radius_cap=blast_radius_cap))
        self.addCleanup(OPERATION_CONTRACTS.pop, op_kind, None)
        return get_dispatch(op_kind)

    def op(self, *, op_kind=None, surface=None, n=1):
        return Operation(
            surface=surface if surface is not None else self.SURFACE,
            object_id="m1", field="labels", new_value="TRASH",
            op_kind=op_kind or self.OP_KIND, batch_id="b1",
            params={"messages": [{"message_id": f"m{i}",
                                  "prior_label_ids": ["INBOX"]}
                                 for i in range(1, n + 1)]})

    def capsules(self, op):
        dispatch = get_dispatch(op.op_kind)
        return {u.unit_id: {"unit_id": u.unit_id, "undo_ref": u.undo_ref}
                for u in dispatch.plan(dispatch.instance, op.params)}

    def authorize_trial(self, op, *, descriptor_set=_UNSET, cap_ledger=_UNSET,
                        receipt=_UNSET, capsules=_UNSET, target="native_undo",
                        paused_root=None, capability_id=CAPABILITY_ID,
                        bound_surface=_UNSET, run_ceiling=None,
                        ledger_dir=_UNSET, project_root=_UNSET):
        # `_UNSET` (not None) marks "use the working default", so a test can pass
        # an explicit None to exercise an ABSENT ledger / receipt — the fail-safe
        # branch a None-means-default helper would have quietly filled in.
        #
        # `run_ceiling` defaults to None because a trial runs under NO envelope:
        # nothing has granted this invocation a run budget, which is the trial
        # path's real shape. A test naming one is exercising the other ceiling.
        #
        # `ledger_dir` is passed through ONLY when a test names one, so a test
        # that does not care about it sends no keyword at all. That keeps the
        # helper usable against a build where the parameter does not exist yet,
        # which is what lets the reds above be assertions of ours rather than a
        # missing-argument error.
        kwargs = {}
        if ledger_dir is not _UNSET:
            kwargs["ledger_dir"] = ledger_dir
        # `project_root` is threaded the same way and for the same reason: a test that
        # does not care about the hold policy sends no keyword, so it keeps working
        # against a build where the parameter does not exist. A test that DOES care
        # names a temp project, never the ambient default -- which is relative, so it
        # would otherwise read whatever queue happens to sit under the working
        # directory of the test run.
        if project_root is not _UNSET:
            kwargs["project_root"] = project_root
        return wa.authorize_operation(
            op, _receipt(op) if receipt is _UNSET else receipt,
            intent=wa.EXECUTION_INTENT_TRIAL, target=target,
            descriptor_set=[_entry()] if descriptor_set is _UNSET else descriptor_set,
            # `_UNSET` now means NO store at all, not the in-memory default it
            # used to mean: a trial that supplies one is refused, and the kernel
            # constructs the authoritative one. A test that wants to exercise the
            # refusal passes one explicitly.
            cap_ledger=None if cap_ledger is _UNSET else cap_ledger,
            recovery_capsules=(self.capsules(op) if capsules is _UNSET
                               else capsules),
            paused_root=paused_root, capability_id=capability_id,
            bound_surface=(op.surface if bound_surface is _UNSET else bound_surface),
            run_ceiling=run_ceiling, **kwargs)

    def assertRefused(self, authorization, *, contains=None):
        self.assertFalse(authorization.authorized,
                         "expected a refusal; the operation was AUTHORIZED")
        self.assertIsNone(authorization.plan)
        self.assertEqual(authorization.refusal.status, "refused")
        if contains is not None:
            self.assertIn(contains, authorization.refusal.detail["reason"])
        return authorization.refusal


# ---------------------------------------------------------------------------
# 1. THE PREFLIGHT IS UNAVOIDABLE — structural, not behavioural
# ---------------------------------------------------------------------------

_WIZARD_ROOT = _AGENTS_LIB.parents[1]
_PARSED_PRODUCTION_MODULES = None


def _production_modules():
    """Every production Python module under `wizard/` — the WHOLE distribution
    subtree, recursively, not just the emitted package directory.

    Two exclusions, both deliberate and both narrow:
      * `foundation-bundles/` — released bundle templates are FROZEN copies of a
        past cut. They legitimately still contain the pre-split
        `adapters._validate_receipt` and their own gate call, and rewriting a
        released bundle is exactly what must never happen.
      * `test_*.py` — a test may legitimately construct or call anything.

    Everything else is in scope, including build-side scripts and scan fixtures:
    the single-implementation property is a claim about the whole subtree, and a
    guard scoped to one directory would not notice a second gate call, preflight
    call or carrier construction placed anywhere else. Returns `(relpath, tree)`
    pairs, parsed once and reused.
    """
    global _PARSED_PRODUCTION_MODULES
    if _PARSED_PRODUCTION_MODULES is None:
        parsed = []
        for path in sorted(_WIZARD_ROOT.rglob("*.py")):
            rel = path.relative_to(_WIZARD_ROOT).as_posix()
            if rel.startswith("foundation-bundles/") or path.name.startswith("test_"):
                continue
            # A file that cannot be parsed is a FAILURE of the guard, never a
            # silently skipped module: skipping is how a scanner goes blind.
            parsed.append((rel, ast.parse(path.read_text(encoding="utf-8"))))
        _PARSED_PRODUCTION_MODULES = parsed
    return _PARSED_PRODUCTION_MODULES


def _called_names(tree):
    """Every simple/attribute call NAME in `tree` (`f(...)` -> "f";
    `m.f(...)` -> "f"), by AST — never a text search."""
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            names.add(func.id)
        elif isinstance(func, ast.Attribute):
            names.add(func.attr)
    return names


def _modules_calling(name):
    return [rel for rel, tree in _production_modules()
            if name in _called_names(tree)]


def _modules_naming(identifier):
    """Every production module whose AST contains `identifier` as a Name or
    Attribute node — i.e. actually references the symbol, not merely mentions it
    in a docstring or comment."""
    hits = []
    for rel, tree in _production_modules():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Name) and node.id == identifier) or \
                    (isinstance(node, ast.Attribute) and node.attr == identifier):
                hits.append(rel)
                break
    return hits


def _modules_constructing(identifier):
    """Every production module that CONSTRUCTS `identifier` — i.e. names it in a
    call position (`AuthorizedPlan(...)`), by AST.

    Distinct from `_modules_naming` on purpose. Referencing the carrier (an
    `isinstance` fail-closed check, a type annotation) is what a consumer of an
    authorization does; CONSTRUCTING it is what only the authorizer may do.
    """
    hits = []
    for rel, tree in _production_modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Name) and func.id == identifier) or \
                    (isinstance(func, ast.Attribute) and func.attr == identifier):
                hits.append(rel)
                break
    return hits


def _modules_subclassing(identifier):
    """Every production module that names `identifier` in a `ClassDef.bases`
    position — i.e. SUBCLASSES it, by AST.

    A subclass is an ORDINARY route into existence, alongside a direct call and
    the reconstruction protocols, and it is the worst-behaved of those: an
    overriding `__post_init__` never runs the token check at all, so the resulting
    object carries none of the carrier's invariants while still satisfying
    `isinstance(plan, AuthorizedPlan)` in every consumer. It is invisible to
    `_modules_constructing` (a class base is not a call) and invisible to the
    construction-token test (the token is never named). Hence its own probe.

    Anti-drift over this package's own source, not a completeness claim: see
    `write_authorization`'s DISCLOSED BOUND for why in-process reflection routes
    cannot be enumerated, and why nothing here should try.
    """
    hits = []
    for rel, tree in _production_modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                if (isinstance(base, ast.Name) and base.id == identifier) or \
                        (isinstance(base, ast.Attribute) and base.attr == identifier):
                    hits.append(rel)
                    break
            if hits and hits[-1] == rel:
                break
    return hits


class SingleAuthorizationImplementationTests(unittest.TestCase):
    """Review focus: is there exactly ONE authorization implementation? Every
    assertion here is made by parsing the real package source."""

    def test_the_write_gate_is_called_from_exactly_one_production_module(self):
        # The gate call is the heart of authorization. Two callers would be two
        # authorization implementations that must agree, however similar they
        # looked on the day they were written.
        self.assertEqual(_modules_calling("evaluate_write_gate"),
                         [_WA_REL])

    def test_the_trial_preflight_has_exactly_one_production_caller(self):
        # The anti-zero-caller assertion: the preflight shipped with NO
        # production caller at all, which is this codebase's most-repeated
        # defect shape. This asserts both directions — it is called, and it is
        # called from exactly one place.
        self.assertEqual(_modules_calling("check_trial_eligibility"),
                         [_WA_REL])

    def test_receipt_validation_has_exactly_one_implementation(self):
        # It used to live in adapters.py, where only run_operation could reach
        # it; a trial executor would have needed its own copy.
        defs = []
        for rel, tree in _production_modules():
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and "receipt" in node.name \
                        and "valid" in node.name:
                    defs.append(f"{rel}:{node.name}")
        self.assertEqual(defs, [f"{_WA_REL}:validate_receipt"])

    def test_the_authorization_carrier_is_constructed_in_exactly_one_place(self):
        tree = ast.parse((_EXTERNAL_WRITE_DIR / "write_authorization.py")
                         .read_text(encoding="utf-8"))
        authorize = next(n for n in ast.walk(tree)
                         if isinstance(n, ast.FunctionDef)
                         and n.name == "authorize_operation")
        inside = sum(1 for n in ast.walk(authorize)
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id == "AuthorizedPlan")
        whole_module = sum(1 for n in ast.walk(tree)
                           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                           and n.func.id == "AuthorizedPlan")
        self.assertEqual(inside, 1)
        self.assertEqual(whole_module, 1,
                         "AuthorizedPlan is constructed somewhere other than "
                         "inside authorize_operation")
        # And brought into existence nowhere else in the package at all, by
        # EITHER route.
        #
        # RETARGETED (Cut 1.9 Task 3), and the retarget then CORRECTED after
        # review. This was `_modules_naming("AuthorizedPlan") == [_WA_REL]` -- "no
        # other module NAMES the carrier" -- which was a workable proxy for "no
        # other module brings one into existence" only while nothing consumed the
        # carrier. The carrier exists precisely to be consumed, and a consumer
        # handed one must be able to refuse anything else: the trial write-ahead
        # journal opens only from an `isinstance(plan, AuthorizedPlan)` that
        # passes. That reference is a fail-closed check, not a construction site,
        # and forbidding it would push consumers toward duck-typing whatever they
        # are handed -- the opposite of what this guard is for.
        #
        # The first retarget replaced the naming check with the CALL check alone,
        # which lost a shape the naming check had covered: a production module
        # could subclass the carrier and override `__post_init__`, and a class
        # base is not a call. Both of THOSE routes are asserted now, separately,
        # because they fail differently -- see `_modules_subclassing`.
        #
        # Neither assertion is a completeness claim, and this pair must never be
        # read as one. They are build-time ANTI-DRIFT checks over this package's
        # own source: they catch a carrier brought into existence off the
        # sanctioned path by a future author in good faith. In-process reflection
        # defeats them by construction and is disclosed as a within-ceiling bound
        # in `write_authorization`'s DISCLOSED BOUND -- which is also why no test
        # here counts remaining routes.
        self.assertEqual(_modules_constructing("AuthorizedPlan"), [_WA_REL])
        self.assertEqual(
            _modules_subclassing("AuthorizedPlan"), [],
            "a production module subclasses the authorization carrier. An "
            "overriding __post_init__ never runs the token check, so the "
            "subclass instance carries NONE of the carrier's invariants while "
            "still satisfying isinstance() in every consumer")

    def test_the_carrier_refuses_to_be_subclassed_at_all(self):
        """The structural half of the subclass route: `__init_subclass__` removes
        it rather than watching for it.

        The AST assertion above is a detective control over this package's own
        source. This one is the preventive control, and it holds for a subclass
        defined anywhere -- including in code this repo never parses. Both are
        kept: if a future author deletes `__init_subclass__`, the AST assertion
        still trips on any in-package use of the reopened route.
        """
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            class _ForgedPlan(wa.AuthorizedPlan):
                def __post_init__(self, issued_by):
                    return
        self.assertIn("subclass", str(ctx.exception).lower())

    def test_subclassing_is_refused_even_without_overriding_post_init(self):
        """Refused at class-creation time, so it cannot depend on what the
        subclass happens to override -- a subclass that merely adds a field would
        also reach `__post_init__` with a token it does not hold, but a subclass
        that overrides it would not, and the guard must not have to tell them
        apart."""
        with self.assertRaises(wa.AuthorizationRequiredError):
            class _Extended(wa.AuthorizedPlan):
                pass

    def test_the_construction_token_is_named_in_exactly_one_module(self):
        self.assertEqual(_modules_naming("_ISSUED_BY_AUTHORIZE"), [_WA_REL])

    def test_authorization_re_implements_no_cap_and_no_ledger(self):
        tree = ast.parse((_EXTERNAL_WRITE_DIR / "write_authorization.py")
                         .read_text(encoding="utf-8"))
        called = _called_names(tree)
        # RETARGETED, and read the direction before reading this as a weakening.
        # `PersistentInvocationLedger` and `LedgerScope` LEFT this list because
        # authorization is now required to CONSTRUCT the trial's durable store --
        # a caller that brings its own can bring one pointed at a fresh directory,
        # which resets the count. What must still never appear here is the
        # process-local store, any counting or capping of its own, and the funnel's
        # internals. `InvocationLedger` is the sharper of the two names and STAYS
        # forbidden: building one here would put a limit that restarts every
        # invocation behind a live write.
        for forbidden in ("reserve", "record", "InvocationLedger",
                          "resolve_effective_cap",
                          "_effective_cap", "_enforce_live_funnel"):
            self.assertNotIn(forbidden, called,
                             f"{forbidden} is called here; the cap, the count "
                             "and the funnel belong to the shared gate alone")
        # And the converse, so this test cannot pass by the construction simply
        # having been deleted: the durable store IS constructed here, through the
        # package's own one constructor and its own one scope type.
        for required in ("PersistentInvocationLedger", "LedgerScope"):
            self.assertIn(required, called,
                          f"{required} is no longer constructed here; the trial's "
                          "counter store would then be a caller's again")
        defined = {n.name for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        for forbidden in ("reserve", "record", "count", "InvocationLedger"):
            self.assertNotIn(forbidden, defined)

    def test_no_trial_mode_flag_exists_on_the_authorization_surface(self):
        import inspect
        params = inspect.signature(wa.authorize_operation).parameters
        for banned in ("trial", "is_trial", "trial_mode", "skip_preflight",
                       "force", "bypass"):
            self.assertNotIn(banned, params)
        # Intent is a two-valued vocabulary, not a boolean, and neither value
        # relaxes anything (see the enforcement-parity tests below).
        self.assertEqual(set(wa.EXECUTION_INTENTS),
                         {wa.EXECUTION_INTENT_ORDINARY, wa.EXECUTION_INTENT_TRIAL})

    def test_authorization_cannot_even_name_a_write_capable_client(self):
        # Credential isolation: the write client is resolved inside the adapter
        # EXECUTION path, keyed by the registered adapter's captured
        # provisioner. An authorization surface that accepted one would be a
        # place a caller could inject it.
        import inspect
        params = set(inspect.signature(wa.authorize_operation).parameters)
        self.assertEqual(params & {"client", "raw_client", "write_client"}, set())
        tree = ast.parse((_EXTERNAL_WRITE_DIR / "write_authorization.py")
                         .read_text(encoding="utf-8"))
        called = _called_names(tree)
        self.assertNotIn("provision_write_client", called)

    def test_run_operation_authorizes_through_that_one_implementation(self):
        # Not an inspection: the real ordinary path is driven and the single
        # implementation is observed being called with the ordinary intent. A
        # run_operation that kept its own inline gate call would still pass
        # every behavioural test in this file, and fail this one.
        with mock.patch.object(adapters_mod, "authorize_operation",
                               wraps=wa.authorize_operation) as spy:
            op = Operation(surface="google_sheets", object_id="obj:1",
                           field="Status", new_value="Complete",
                           op_kind="set_status", batch_id="b1")

            class _Client:
                def write(self, object_id, field, value):
                    self.v = value

                def read(self, object_id, field):
                    return getattr(self, "v", None)

            result = adapters_mod.run_operation(op, _receipt(op), _Client())
        self.assertEqual(result.status, "written")
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(spy.call_args.kwargs["intent"],
                         wa.EXECUTION_INTENT_ORDINARY)


class CarrierCannotBeForgedTests(_Base):
    """The carrier's own fail-closed post-conditions. Each case reaches for the
    module-private token deliberately — that is the ONLY way to exercise these
    branches, and reaching a private name is precisely the disclosed ceiling
    (build-time enforcement plus operator-as-approver, never a runtime sandbox).
    """

    def _plan_kwargs(self, op, **overrides):
        verdict = te.check_trial_eligibility(
            op.op_kind,
            get_dispatch(op.op_kind).plan(get_dispatch(op.op_kind).instance,
                                          op.params),
            self.capsules(op))
        kwargs = dict(op=op, intent=wa.EXECUTION_INTENT_TRIAL,
                      target="native_undo", resolved_target="native_undo",
                      dispatch=get_dispatch(op.op_kind),
                      units=tuple(verdict.units), gate_audit=None,
                      trial_verdict=verdict,
                      recovery_capsules=self.capsules(op),
                      attempt_id="trial-fixture-attempt",
                      issued_by=wa._ISSUED_BY_AUTHORIZE)
        kwargs.update(overrides)
        return kwargs

    def test_a_plan_built_without_the_token_cannot_exist(self):
        self.register()
        op = self.op()
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(**self._plan_kwargs(op, issued_by=None))
        self.assertIn("authorize_operation", str(ctx.exception))
        # Not even with a plausible-looking stand-in token.
        with self.assertRaises(wa.AuthorizationRequiredError):
            wa.AuthorizedPlan(**self._plan_kwargs(op, issued_by=object()))

    def test_a_trial_plan_with_no_verdict_cannot_exist(self):
        self.register()
        with self.assertRaises(wa.AuthorizationRequiredError):
            wa.AuthorizedPlan(**self._plan_kwargs(self.op(), trial_verdict=None))

    def test_a_trial_plan_carrying_an_INELIGIBLE_verdict_cannot_exist(self):
        self.register(_UnreversibleAdapter())
        op = self.op()
        dispatch = get_dispatch(op.op_kind)
        units = dispatch.plan(dispatch.instance, op.params)
        ineligible = te.check_trial_eligibility(op.op_kind, units, {})
        self.assertFalse(ineligible.eligible)
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(
                op=op, intent=wa.EXECUTION_INTENT_TRIAL, target="native_undo",
                resolved_target="native_undo", dispatch=dispatch,
                units=tuple(units), gate_audit=None, trial_verdict=ineligible,
                recovery_capsules={}, issued_by=wa._ISSUED_BY_AUTHORIZE)
        self.assertIn("ELIGIBLE", str(ctx.exception))

    def test_units_cannot_be_swapped_after_the_preflight_blessed_them(self):
        """The check-then-swap. Holding the token is not enough: the plan's units
        must be exactly the units the verdict carries."""
        self.register()
        op = self.op(n=2)
        swapped = (EffectUnit(unit_id="not-reviewed", target_ref={}, undo_ref={}),)
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(**self._plan_kwargs(op, units=swapped))
        self.assertIn("EXACTLY the units", str(ctx.exception))
        with self.assertRaises(wa.AuthorizationRequiredError):
            wa.AuthorizedPlan(**self._plan_kwargs(op, units=()))

    def test_a_verdict_earned_by_another_op_kind_does_not_authorize_this_one(self):
        self.register()
        other = "fixture.authorization.other_kind"
        self.register(op_kind=other)
        op = self.op()
        borrowed = te.check_trial_eligibility(
            other,
            get_dispatch(other).plan(get_dispatch(other).instance, op.params),
            self.capsules(op))
        self.assertTrue(borrowed.eligible, borrowed.reason_text())
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(**self._plan_kwargs(op, trial_verdict=borrowed,
                                                  units=tuple(borrowed.units)))
        self.assertIn("never authorizes another", str(ctx.exception))

    def test_a_trial_plan_on_a_non_live_bounded_target_cannot_exist(self):
        self.register()
        op = self.op()
        for bad in ("live", "copy", "dry_run", "bounded_sample", None,
                    "native_undo "):
            with self.subTest(resolved_target=bad):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    wa.AuthorizedPlan(**self._plan_kwargs(op, resolved_target=bad))

    def test_a_trial_plan_without_a_dispatch_or_capsules_cannot_exist(self):
        self.register()
        op = self.op()
        with self.assertRaises(wa.AuthorizationRequiredError):
            wa.AuthorizedPlan(**self._plan_kwargs(op, dispatch=None))
        for bad in (None, [], "capsules"):
            with self.subTest(recovery_capsules=bad):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    wa.AuthorizedPlan(**self._plan_kwargs(op,
                                                          recovery_capsules=bad))

    def test_an_ordinary_plan_may_not_carry_a_trial_verdict(self):
        self.register()
        op = self.op()
        # `attempt_id=None` so the VERDICT is the only trial-shaped thing on the
        # plan. Leaving the fixture's attempt id in place would over-determine
        # the refusal, and this test would keep passing if the verdict rule were
        # deleted.
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(**self._plan_kwargs(
                op, intent=wa.EXECUTION_INTENT_ORDINARY, attempt_id=None))
        self.assertIn("verdict", str(ctx.exception))

    def test_an_unrecognized_intent_cannot_be_carried(self):
        self.register()
        op = self.op()
        for bad in ("TRIAL", "trial_mode", "", None, True):
            with self.subTest(intent=bad):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    wa.AuthorizedPlan(**self._plan_kwargs(op, intent=bad,
                                                          trial_verdict=None))

    def test_a_trial_plan_without_an_attempt_identity_cannot_exist(self):
        """The attempt identity is what the durable one-shot record is named
        for. A trial plan without one could be spent any number of times,
        because nothing on disk would collide."""
        self.register()
        op = self.op()
        for bad in (None, "", "   ", 7, True, ["a"]):
            with self.subTest(attempt_id=bad):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    wa.AuthorizedPlan(**self._plan_kwargs(op, attempt_id=bad))

    def test_an_ordinary_plan_may_not_carry_an_attempt_identity(self):
        """The same present-IFF-trial discipline `trial_verdict` already has:
        an ordinary plan carrying one would let a consumer read a trial attempt
        off a plan that never went through the preflight."""
        self.register()
        op = self.op()
        with self.assertRaises(wa.AuthorizationRequiredError):
            wa.AuthorizedPlan(**self._plan_kwargs(
                op, intent=wa.EXECUTION_INTENT_ORDINARY, trial_verdict=None,
                recovery_capsules=None, resolved_target="bounded_sample",
                target="bounded_sample", attempt_id="trial-forged"))


class CarrierCannotBeRECONSTRUCTEDTests(_Base):
    """A construction guard that only covers `Cls(...)` is not a construction
    guard. Python offers several other ways to bring a dataclass instance into
    existence from one that already exists, and a legitimately-authorized plan
    WILL be handed to a trial executor — so every one of those routes has to
    refuse rather than silently yield an unblessed carrier.

    Each test here corresponds to a route that worked before this round.
    """

    def _authorized_ordinary_plan(self, *, n=1):
        # RETARGETED: this used `native_undo`, which an ORDINARY authorization
        # may no longer name at all (the trial target belongs to the trial
        # protocol). `bounded_sample` is the other live-bounded target — the
        # same funnel, the same plan shape, and an ordinary write under it does
        # exactly what that declaration describes.
        self.register()
        op = self.op(n=n)
        authorization = wa.authorize_operation(
            op, _receipt(op), target="bounded_sample",
            descriptor_set=[_entry(declared_test_target="bounded_sample", accepted=True)],
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(authorization.authorized, authorization.refusal)
        return op, authorization.plan

    def test_a_plan_never_exposes_the_construction_token(self):
        """The most direct route of all: read the token off a plan you were
        legitimately handed, then construct anything. A holder of a plan must
        not be able to recover the token from it."""
        _op, plan = self._authorized_ordinary_plan()
        self.assertIsNot(getattr(plan, "issued_by", None), wa._ISSUED_BY_AUTHORIZE)
        self.assertNotIn(wa._ISSUED_BY_AUTHORIZE, vars(plan).values())
        # It is not a retained FIELD either, which is what stops
        # `dataclasses.replace` carrying it forward (see the next test).
        self.assertNotIn("issued_by", [f.name for f in dataclasses.fields(plan)])

    def test_dataclasses_replace_cannot_swap_a_plans_contents(self):
        """`replace` builds a NEW instance from an existing one's fields. While
        the token was an ordinary field it was carried forward automatically, so
        the identity check passed for a caller holding no token at all."""
        _op, plan = self._authorized_ordinary_plan(n=2)
        forged = EffectUnit(unit_id="not-reviewed", target_ref={}, undo_ref={})
        for label, changes in (
            ("units", {"units": (forged,)}),
            ("dispatch", {"dispatch": object()}),
            ("resolved_target", {"resolved_target": "live"}),
            ("op", {"op": self.op(op_kind="fixture.authorization.other_kind")}),
        ):
            with self.subTest(swapped=label):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    dataclasses.replace(plan, **changes)

    def test_dataclasses_replace_cannot_escalate_an_ordinary_plan_to_a_trial(self):
        """The worst of the routes: an ordinary authorization — which never runs
        the preflight — turned into a trial authorization, with a hand-built
        verdict and no token held."""
        op, plan = self._authorized_ordinary_plan()
        dispatch = get_dispatch(op.op_kind)
        units = tuple(dispatch.plan(dispatch.instance, op.params))
        hand_built = te.TrialEligibility(op_kind=op.op_kind, eligible=True,
                                        refusals=(), units=units)
        with self.assertRaises(wa.AuthorizationRequiredError):
            dataclasses.replace(
                plan, intent=wa.EXECUTION_INTENT_TRIAL, trial_verdict=hand_built,
                units=units, resolved_target="native_undo",
                recovery_capsules=self.capsules(op))

    def test_copy_and_deepcopy_cannot_produce_a_plan(self):
        """`copy` reconstructs without running `__post_init__` at all, so it
        produced a carrier that had never been validated — and, combined with
        `object.__setattr__`, one that could then be rewritten freely."""
        _op, plan = self._authorized_ordinary_plan()
        with self.assertRaises(wa.AuthorizationRequiredError):
            copy.copy(plan)
        with self.assertRaises(wa.AuthorizationRequiredError):
            copy.deepcopy(plan)

    def test_pickling_cannot_produce_a_plan(self):
        """An authorization is not a portable document. Serializing one would
        let it be revived in another process, at another time, with the
        registry in another state — none of which the gate ever saw."""
        _op, plan = self._authorized_ordinary_plan()
        with self.assertRaises(wa.AuthorizationRequiredError):
            pickle.dumps(plan)

    def test_a_plans_dispatch_must_be_the_one_the_registry_holds(self):
        """`dispatch is None` was not enough: a plan carrying a DIFFERENT
        adapter's dispatch would apply the preflight-blessed units through
        someone else's `apply_one`."""
        self.register()
        other = "fixture.authorization.other_kind"
        self.register(op_kind=other)
        op = self.op()
        verdict = te.check_trial_eligibility(
            op.op_kind,
            get_dispatch(op.op_kind).plan(get_dispatch(op.op_kind).instance,
                                          op.params),
            self.capsules(op))
        self.assertTrue(verdict.eligible, verdict.reason_text())
        for label, bad in (("another adapter's dispatch", get_dispatch(other)),
                           ("an arbitrary object", object())):
            with self.subTest(dispatch=label):
                with self.assertRaises(wa.AuthorizationRequiredError):
                    wa.AuthorizedPlan(
                        op=op, intent=wa.EXECUTION_INTENT_TRIAL,
                        target="native_undo", resolved_target="native_undo",
                        dispatch=bad, units=tuple(verdict.units),
                        gate_audit=None, trial_verdict=verdict,
                        recovery_capsules=self.capsules(op),
                        issued_by=wa._ISSUED_BY_AUTHORIZE)

    def test_a_trial_plan_for_an_op_kind_with_no_adapter_at_all_cannot_exist(self):
        # The reachable shape of the dispatch-absent branch: nothing registered,
        # so the registry and the plan agree on None, and the trial is still
        # refused because there is no undo_one to reverse it with.
        op = self.op(op_kind="fixture.authorization.never_registered")
        verdict = te.TrialEligibility(
            op_kind=op.op_kind, eligible=True, refusals=(),
            units=(EffectUnit(unit_id="m1", target_ref={}, undo_ref={}),))
        with self.assertRaises(wa.AuthorizationRequiredError) as ctx:
            wa.AuthorizedPlan(
                op=op, intent=wa.EXECUTION_INTENT_TRIAL, target="native_undo",
                resolved_target="native_undo", dispatch=None,
                units=verdict.units, gate_audit=None, trial_verdict=verdict,
                recovery_capsules={"m1": {}},
                issued_by=wa._ISSUED_BY_AUTHORIZE)
        self.assertIn("no registered adapter", str(ctx.exception))


class PreflightIsOnTheEnforcedPathTests(_Base):
    """Behavioural half of property 1: the real flow calls the preflight, and a
    refusal from it stops the flow BEFORE anything is reserved or written."""

    def test_the_real_trial_flow_calls_the_preflight_with_the_planned_units(self):
        self.register()
        op = self.op(n=2)
        capsules = self.capsules(op)
        with mock.patch.object(wa.trial_eligibility, "check_trial_eligibility",
                               wraps=te.check_trial_eligibility) as spy:
            authorization = self.authorize_trial(op, capsules=capsules)
        self.assertTrue(authorization.authorized,
                        authorization.refusal.detail if authorization.refusal else "")
        self.assertEqual(spy.call_count, 1)
        called_op_kind, called_units, called_capsules = spy.call_args.args
        self.assertEqual(called_op_kind, op.op_kind)
        self.assertEqual([u.unit_id for u in called_units], ["m1", "m2"])
        self.assertIs(called_capsules, capsules)

    def test_the_authorized_plan_carries_the_VERY_units_the_preflight_blessed(self):
        """Identity, not equality — and the difference is the whole point.

        `plan()` is contractually PURE, but that purity is an adapter-author
        invariant nothing machine-enforces (every `plan()` implementation lives
        in a scanner-exempt zone). So if authorization re-derived the plan after
        the preflight blessed one, an impure `plan()` would hand the executor
        units the preflight never saw — a check-then-swap. An equality assertion
        would not notice, because a deterministic fixture re-derives units that
        compare equal; binding to the verdict's own objects is what closes it.
        """
        self.register()
        op = self.op(n=2)
        captured = {}
        real = te.check_trial_eligibility

        def _capture(*args, **kwargs):
            verdict = real(*args, **kwargs)
            captured["verdict"] = verdict
            return verdict

        with mock.patch.object(wa.trial_eligibility, "check_trial_eligibility",
                               _capture):
            authorization = self.authorize_trial(op)
        self.assertTrue(authorization.authorized)
        blessed = captured["verdict"].units
        self.assertEqual(len(authorization.plan.units), len(blessed))
        for got, want in zip(authorization.plan.units, blessed):
            self.assertIs(got, want,
                          "the authorized plan carries a RE-DERIVED unit, not "
                          "the one the preflight blessed")

    def test_an_ordinary_write_does_not_run_the_trial_preflight(self):
        # The preflight governs trials. Running it on the ordinary path would
        # make every existing accepted capability newly refusable.
        #
        # RETARGETED off `native_undo`, which an ordinary intent may no longer
        # name. The claim is about the ORDINARY path, so it is now made on a
        # target an ordinary write can legitimately hold — otherwise the zero
        # below would be satisfied by the operation being refused before the
        # preflight could have run, which proves nothing about the ordinary path.
        self.register()
        op = self.op()
        with mock.patch.object(wa.trial_eligibility, "check_trial_eligibility",
                               wraps=te.check_trial_eligibility) as spy:
            authorization = wa.authorize_operation(
                op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
                target="bounded_sample",
                descriptor_set=[_entry(declared_test_target="bounded_sample", accepted=True)],
                cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(authorization.authorized, authorization.refusal)
        self.assertEqual(spy.call_count, 0)

    def test_one_broken_clause_refuses_the_trial_and_writes_nothing(self):
        """Everything is valid except a single preflight clause: the plan carries
        no undo_ref. The refusal must name that clause, and nothing may be
        applied."""
        self.register(_UnreversibleAdapter())
        op = self.op(n=2)
        refusal = self.assertRefused(self.authorize_trial(op),
                                     contains="not eligible for a trial")
        self.assertEqual(refusal.detail["trial_ineligible_clauses"],
                         [te.CLAUSE_UNDO_REF_PRESENT])
        self.assertIn("undo_ref=None", refusal.detail["reason"])
        self.assertEqual(self.client.applied, [])

    def test_a_preflight_refusal_consumes_no_blast_radius_slot(self):
        """Ordering, not just outcome: the preflight runs BEFORE the funnel's
        atomic reserve, so an ineligible operation cannot burn a slot it was
        never entitled to."""
        self.register(_UnreversibleAdapter())
        op = self.op(n=2)
        key = f"{op.surface}::{op.op_kind}"
        self.assertRefused(self.authorize_trial(op))
        # RETARGETED from `self.ledger.reserved_units`, which is a store this test
        # injected and a trial no longer accepts. The same fact, asserted where it
        # is now true and on disk: a refusal leaves no durable window at all.
        self.assertEqual(_ledger_units(self.ledger_dir), [])
        # Contrast: an ELIGIBLE trial does reach the funnel and does consume.
        unregister_adapter(op.op_kind)
        register_adapter(op.op_kind, _CompliantAdapter())
        self.assertTrue(self.authorize_trial(op).authorized)
        self.assertEqual(_ledger_units(self.ledger_dir), [2])

    def test_an_op_kind_with_no_registered_adapter_is_refused_a_trial(self):
        op = self.op(op_kind="fixture.authorization.unregistered")
        refusal = self.assertRefused(self.authorize_trial(op, capsules={}))
        self.assertIn(te.CLAUSE_EVIDENCE_PREDICATES_DECLARED,
                      refusal.detail["trial_ineligible_clauses"])

    def test_a_preflight_that_raises_is_not_swallowed_into_an_authorization(self):
        """If the preflight itself breaks, authorization must not proceed. A
        `try/except: pass` around it would be a silent bypass, so the failure
        propagates rather than degrading to an authorized plan."""
        self.register()
        op = self.op()
        with mock.patch.object(wa.trial_eligibility, "check_trial_eligibility",
                               side_effect=RuntimeError("preflight broke")):
            with self.assertRaises(RuntimeError):
                self.authorize_trial(op)

    def test_an_unrecognized_intent_refuses_rather_than_defaulting(self):
        self.register()
        op = self.op()
        for bad in ("TRIAL", "trial_mode", "", None, "ordinary "):
            with self.subTest(intent=bad):
                authorization = wa.authorize_operation(
                    op, _receipt(op), intent=bad, target="native_undo",
                    descriptor_set=[_entry()], cap_ledger=self.ledger,
                    recovery_capsules=self.capsules(op),
                    capability_id=CAPABILITY_ID, bound_surface=op.surface)
                self.assertRefused(authorization,
                                   contains="unrecognized execution intent")


class TrialTargetMustBeLiveBoundedTests(_Base):
    """A trial's proof depends on traversing the live-bounded funnel. Every other
    target is refused, each for its own reason."""

    def test_a_dry_run_can_never_be_trialled(self):
        # dry_run permits UNCONDITIONALLY at the gate — no surface, cap, ledger
        # or acceptance requirement — because the adapter guarantees it never
        # writes. A "restoration proof" from it would be evidence of nothing.
        self.register()
        self.assertRefused(self.authorize_trial(self.op(), target="dry_run"),
                           contains="bounded subset of the live resource")

    def test_a_copy_target_can_never_be_trialled(self):
        self.register()
        self.assertRefused(self.authorize_trial(self.op(), target="copy"))

    def test_an_affirmative_live_target_can_never_be_trialled(self):
        self.register()
        self.assertRefused(self.authorize_trial(self.op(), target="live"))

    def test_an_absent_target_can_never_be_trialled(self):
        self.register()
        self.assertRefused(self.authorize_trial(self.op(), target=None))

    def test_a_live_bounded_request_on_a_copy_SURFACE_is_refused(self):
        """The hole a naive check on the requested string would leave open: an
        operation on the copy-surface convention RESOLVES to 'copy' however it
        was asked for, so it would take the gate's isolated branch — no cap, no
        ledger — while the caller still believed a live-bounded funnel had run."""
        self.register()
        op = self.op(surface=COPY_SURFACE)
        self.assertEqual(write_gate.resolve_effective_target(op, "native_undo"),
                         "copy")
        refusal = self.assertRefused(self.authorize_trial(op))
        self.assertEqual(refusal.detail["requested_target"], "native_undo")
        self.assertEqual(refusal.detail["resolved_target"], "copy")
        self.assertEqual(self.ledger.reserved_units, 0)

    def test_native_undo_is_the_ONLY_target_a_trial_accepts(self):
        self.register()
        op = self.op()
        authorization = self.authorize_trial(
            op, target=wa.TRIAL_TARGET,
            descriptor_set=[_entry(declared_test_target=wa.TRIAL_TARGET)])
        self.assertTrue(authorization.authorized,
                        authorization.refusal.detail if authorization.refusal else "")
        self.assertEqual(authorization.plan.resolved_target, wa.TRIAL_TARGET)
        self.assertEqual(wa.TRIAL_TARGET, "native_undo")

    def test_a_bounded_sample_DECLARATION_is_refused_a_trial_specifically(self):
        """The declaration-fidelity property, and the reason the trial accepts one
        target rather than both live-bounded ones.

        The two live-bounded targets are not interchangeable: the gate's own
        branch distinguishes them as perform-then-revert (`native_undo`) versus a
        bounded live sample (`bounded_sample`). A trial ALWAYS reverts. So running
        a trial under a capability whose operator-declared test target says "a
        bounded sample that persists" would be the system doing something other
        than what the declaration describes — which is the failure family this
        work exists to close, not to add an instance of.

        Both halves are asserted: refused for a TRIAL, and still perfectly legal
        for its own non-trial purpose.
        """
        self.register()
        op = self.op()
        declared_sample = [_entry(declared_test_target="bounded_sample", accepted=True)]

        refusal = self.assertRefused(
            self.authorize_trial(op, target="bounded_sample",
                                 descriptor_set=declared_sample))
        self.assertEqual(refusal.detail["resolved_target"], "bounded_sample")
        self.assertEqual(refusal.detail["trial_target"], "native_undo")
        # The reason must say WHY the other live-bounded target is not
        # interchangeable, not merely that it was rejected.
        self.assertIn("REVERTS", refusal.detail["reason"])
        self.assertIn("PERSISTS", refusal.detail["reason"])
        # Nothing was reserved: the refusal is ahead of the funnel.
        self.assertEqual(self.ledger.reserved_units, 0)

        # ... and the SAME operation, SAME declaration, ordinary intent: legal.
        authorization = wa.authorize_operation(
            op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
            target="bounded_sample", descriptor_set=declared_sample,
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(authorization.authorized,
                        authorization.refusal.detail if authorization.refusal else "")
        self.assertEqual(authorization.plan.resolved_target, "bounded_sample")
        self.assertEqual(self.ledger.reserved_units, 1)

    def test_the_live_bounded_VOCABULARY_itself_is_not_narrowed(self):
        """Only what a TRIAL accepts was tightened. The gate's own live-bounded
        vocabulary is untouched, and `TRIAL_TARGET` is a member of it — so this
        is a narrowing of one consumer, never a redefinition of the shared
        vocabulary (widening it later stays a one-line, reviewable change)."""
        self.assertEqual(LIVE_BOUNDED_TEST_TARGETS,
                         frozenset({"bounded_sample", "native_undo"}))
        self.assertIn(wa.TRIAL_TARGET, LIVE_BOUNDED_TEST_TARGETS)
        self.assertEqual(LIVE_BOUNDED_TEST_TARGETS - {wa.TRIAL_TARGET},
                         frozenset({"bounded_sample"}))


class OnlyTheTrialIntentMayNameTheTrialTargetTests(_Base):
    """The CONVERSE of the rule the class above tests, which was missing.

    That class pins one direction: the trial intent may only resolve to
    `TRIAL_TARGET`. Nothing pinned the other direction, so an ORDINARY
    authorization was free to name `TRIAL_TARGET` and be granted the
    live-bounded funnel's one relaxation (acceptance not required, a
    DECLARATION suffices) while carrying no eligibility verdict, no recovery
    capsules, no write-ahead journal and no obligation to undo anything. The
    target was therefore a LABEL any caller could apply to an ordinary write,
    rather than a protocol with obligations attached.

    Scoped to `TRIAL_TARGET` and deliberately NOT to the whole live-bounded
    branch: `bounded_sample` declares a live sample that PERSISTS, and an
    ordinary write under that declaration does exactly what the declaration
    describes. Conflating the two would refuse a legitimate ordinary write.
    """

    def _ordinary(self, *, target, descriptor_set=_UNSET, ledger=None):
        op = self.op()
        return op, wa.authorize_operation(
            op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
            target=target,
            # accepted=True: a persisting bounded target now needs approval as well as a
            # declaration, and every test through this helper is about the ordinary-vs-trial
            # CARRIER, never about acceptance. Harmless for the trial target, which needs none.
            descriptor_set=([_entry(declared_test_target=target, accepted=True)]
                            if descriptor_set is _UNSET else descriptor_set),
            cap_ledger=self.ledger if ledger is None else ledger,
            capability_id=CAPABILITY_ID, bound_surface=self.SURFACE)

    def test_an_ordinary_intent_naming_the_trial_target_is_refused(self):
        self.register()
        _op, authorization = self._ordinary(target=wa.TRIAL_TARGET)
        refusal = self.assertRefused(authorization)
        reason = refusal.detail["reason"]
        # The refusal must NAME the condition — which target, and which intent
        # the target belongs to — rather than saying only "refused".
        self.assertIn(wa.TRIAL_TARGET, reason)
        self.assertIn(wa.EXECUTION_INTENT_TRIAL, reason)
        self.assertEqual(refusal.detail["resolved_target"], wa.TRIAL_TARGET)
        self.assertEqual(refusal.detail["intent"], wa.EXECUTION_INTENT_ORDINARY)

    def test_the_refusal_offers_no_repair_that_would_not_clear_it(self):
        """A refusal must not name an action that does not clear it, and this
        one had a circular second fix step: 'name the test target the capability
        actually declares' is a no-op for a capability whose declared target IS
        this one -- a state the registration writer explicitly handles.

        The arm is asserted on THAT capability, so the assertion is made where
        the advice was circular rather than on a descriptor the advice happens
        to suit."""
        self.register()
        _op, authorization = self._ordinary(target=wa.TRIAL_TARGET)
        reason = self.assertRefused(authorization).detail["reason"]
        # The descriptor this ran against declares the trial target as its
        # ordinary test target -- so telling the caller to name what the
        # capability declares would be telling it to do what it just did.
        self.assertEqual(
            _entry(declared_test_target=wa.TRIAL_TARGET)["declared_test_target"],
            wa.TRIAL_TARGET)
        self.assertNotIn("the test target the capability actually declares",
                         reason)
        # What it offers instead must be reachable: the trial, and the OTHER
        # live-bounded target named by value off the gate's own vocabulary.
        other = sorted(LIVE_BOUNDED_TEST_TARGETS - {wa.TRIAL_TARGET})
        self.assertIn(str(other), reason)

    def test_the_refusal_names_no_python_symbol(self):
        """It leaves here inside `Result.detail['reason']`, which reaches an
        operator. The paste-ready trial command has one renderer already, and
        this module cannot call it (that import is circular), so the text
        describes the protocol instead of naming code an operator cannot run."""
        self.register()
        _op, authorization = self._ordinary(target=wa.TRIAL_TARGET)
        reason = self.assertRefused(authorization).detail["reason"]
        for symbol in ("external_write.", "run_trial", "trial_executor",
                       "authorize_operation", "()"):
            self.assertNotIn(symbol, reason,
                             f"the refusal names {symbol!r}, which is code an "
                             "operator reading this cannot act on")

    def test_that_refusal_consumes_no_blast_radius_slot(self):
        """Ordering, not just outcome, and the same ordering the trial branch
        already keeps: the refusal happens BEFORE the funnel's atomic reserve,
        so a caller cannot drain a capability's cap by repeatedly naming a
        target it is not entitled to."""
        self.register()
        self._ordinary(target=wa.TRIAL_TARGET)
        self.assertEqual(self.ledger.reserved_units, 0)
        # Control differing in exactly one respect — the target — so the zero
        # above is the converse check and not an unrelated refusal.
        _op, permitted = self._ordinary(target="bounded_sample")
        self.assertTrue(permitted.authorized, permitted.refusal)
        self.assertEqual(self.ledger.reserved_units, 1)

    def test_the_other_live_bounded_target_is_untouched(self):
        """`native_undo` reverts; `bounded_sample` persists. They are not one
        abstraction, and the codebase already says so — `TRIAL_TARGET` is
        deliberately narrower than the gate's live-bounded vocabulary."""
        self.register()
        _op, authorization = self._ordinary(target="bounded_sample")
        self.assertTrue(authorization.authorized, authorization.refusal)
        self.assertEqual(authorization.plan.resolved_target, "bounded_sample")
        self.assertEqual(authorization.plan.intent, wa.EXECUTION_INTENT_ORDINARY)

    def test_the_sanctioned_trial_intent_is_unaffected(self):
        self.register()
        authorization = self.authorize_trial(self.op())
        self.assertTrue(authorization.authorized, authorization.refusal)
        self.assertEqual(authorization.plan.resolved_target, wa.TRIAL_TARGET)

    def test_the_ordinary_adapter_path_refuses_and_writes_nothing(self):
        """Driven through the real ordinary entrypoint, not the authorization
        surface alone: this is the route a caller actually has."""
        self.register()
        op = self.op()

        class _Exploding:
            """Raises from the SAME method the fixture adapter's `apply_one`
            calls, so a write that got through fails as an explicit assertion
            rather than as an incidental AttributeError on a stub."""

            def set_exact_labels(self, *a):
                raise AssertionError("a refused op must not reach the surface")

            def restore_exact_labels(self, *a):
                raise AssertionError("a refused op must not reach the surface")

            def write(self, *a):
                raise AssertionError("a refused op must not reach the surface")

        result = adapters_mod.run_operation(
            op, _receipt(op), _Exploding(), target=wa.TRIAL_TARGET,
            descriptor_set=[_entry(declared_test_target=wa.TRIAL_TARGET)],
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=self.SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertIn(wa.EXECUTION_INTENT_TRIAL, result.detail["reason"])
        self.assertEqual(self.client.applied, [])
        self.assertEqual(self.ledger.reserved_units, 0)

    def test_the_ordinary_executor_module_cannot_name_the_trial_intent(self):
        """Build-time anti-drift over the real source, not a behaviour: the
        ordinary executor holds exactly one authorization call and it spells the
        ordinary intent explicitly. A future edit that reached for the trial
        intent here would re-open the bypass from the other side."""
        tree = ast.parse((_EXTERNAL_WRITE_DIR / "adapters.py")
                         .read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == "authorize_operation"]
        self.assertEqual(len(calls), 1)
        intents = [kw.value for kw in calls[0].keywords if kw.arg == "intent"]
        self.assertEqual(len(intents), 1,
                         "the ordinary executor must pass the intent "
                         "EXPLICITLY, never leave it to a parameter default")
        self.assertEqual(intents[0].id, "EXECUTION_INTENT_ORDINARY")
        # ★ `ast.alias` is in this set because leaving it out made the guard
        # SURVIVE its own mutation probe: an `ImportFrom` alias is not an
        # `ast.Name`, so `from ... import EXECUTION_INTENT_TRIAL` was invisible
        # to the first version of this walk — the exact shape a future author
        # would reach for first. Self-caught; recorded rather than quietly fixed.
        named = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        named |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        named |= {n.name for n in ast.walk(tree) if isinstance(n, ast.alias)}
        named |= {n.asname for n in ast.walk(tree)
                  if isinstance(n, ast.alias) and n.asname}
        self.assertNotIn("EXECUTION_INTENT_TRIAL", named)


class TheAttemptIdentityIsKernelMintedAndSpentOnceTests(_Base):
    """A plan was REPLAYABLE: it carried no identity of its own, so nothing on
    disk could say that this authorization had already been used. Two journals
    could be opened behind one blast-radius reservation, which is two real
    bounded live writes bought with one.

    The witness a plan can carry BEFORE the write is not a completed protocol —
    completion cannot be proven in advance — but an UNSPENT, kernel-minted
    attempt. These tests pin that it is kernel-minted (no caller input), that it
    exists only for the intent that needs it, and that spending it is recorded
    on durable state rather than in memory.
    """

    def test_a_trial_plan_carries_a_kernel_minted_attempt_id(self):
        self.register()
        plan = self.authorize_trial(self.op()).plan
        self.assertIn("attempt_id", [f.name for f in dataclasses.fields(plan)])
        self.assertIsInstance(plan.attempt_id, str)
        self.assertTrue(plan.attempt_id.strip())

    def test_an_ordinary_plan_carries_no_attempt_id(self):
        """Present IFF the trial intent, the same shape `trial_verdict` and
        `recovery_capsules` already hold: an ordinary plan that carried one
        would let a consumer read a trial attempt off a plan that never earned
        one."""
        self.register()
        op = self.op()
        authorization = wa.authorize_operation(
            op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
            target="bounded_sample",
            descriptor_set=[_entry(declared_test_target="bounded_sample", accepted=True)],
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(authorization.authorized, authorization.refusal)
        self.assertIsNone(authorization.plan.attempt_id)

    def test_every_authorization_mints_a_DIFFERENT_attempt_id(self):
        self.register()
        first = self.authorize_trial(self.op()).plan
        second = self.authorize_trial(self.op()).plan
        self.assertNotEqual(first.attempt_id, second.attempt_id)

    def test_the_attempt_id_is_not_a_caller_input(self):
        import inspect
        params = set(inspect.signature(wa.authorize_operation).parameters)
        self.assertEqual(
            params & {"attempt_id", "trial_id", "journal_id"}, set(),
            "an identity a caller supplies is an identity a replayer supplies")

    def test_the_minted_attempt_id_is_usable_as_a_durable_record_name(self):
        """The attempt id names the durable record that spends it, so it must
        survive being a filename stem. Asserted against the journal's OWN
        validator rather than against a re-spelled charset here."""
        from external_write import trial_journal as tj
        self.register()
        plan = self.authorize_trial(self.op()).plan
        self.assertEqual(tj._validated_trial_id(plan.attempt_id),
                         plan.attempt_id)


class TrialTraversesTheSharedLiveFunnelTests(_Base):
    """Property 3: a trial runs the SAME live-enforcement funnel as an accepted
    live write, and the ONLY relaxation is the one that branch already grants."""

    def test_a_declared_but_UNACCEPTED_capability_is_authorized_for_a_trial(self):
        self.register()
        op = self.op(n=2)
        entry = _entry(accepted=False)
        self.assertIsNot(entry["accepted"], True)
        authorization = self.authorize_trial(op, descriptor_set=[entry])
        self.assertTrue(authorization.authorized,
                        authorization.refusal.detail if authorization.refusal else "")
        # The funnel really ran: the shared ledger, keyed exactly as the live
        # path keys it, is charged in UNITS.
        self.assertEqual(_ledger_units(self.ledger_dir), [2])

    def test_the_ONE_relaxation_is_acceptance_and_nothing_else(self):
        self.register()
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                authorization = self.authorize_trial(
                    self.op(), descriptor_set=[_entry(accepted=accepted)])
                self.assertTrue(authorization.authorized)

    def test_a_trial_is_refused_without_a_DECLARATION(self):
        self.register()
        self.assertRefused(self.authorize_trial(self.op(), descriptor_set=[]),
                           contains="capability not DECLARED for test target")

    def test_a_declaration_for_a_different_test_target_does_not_cover(self):
        self.register()
        self.assertRefused(
            self.authorize_trial(self.op(),
                                 descriptor_set=[_entry(declared_test_target="copy")]),
            contains="capability not DECLARED for test target")

    def test_a_trial_CANNOT_lack_a_counted_window_at_all(self):
        """SUPERSEDED PREMISE, split rather than deleted. This test read: a trial
        with `cap_ledger=None` is refused with "no invocation ledger supplied".
        That refusal is now UNREACHABLE for a trial -- not because the requirement
        was relaxed but because it is met by construction: the kernel builds the
        store, so there is no state in which a trial reaches the funnel without
        one. Asserting the old refusal here would be asserting that the fix did
        not land.

        The property the old test was protecting -- nothing runs uncounted -- is
        what is asserted instead, on disk."""
        self.register()
        auth = self.authorize_trial(self.op(n=2), cap_ledger=None)
        self.assertTrue(
            auth.authorized,
            f"refused: {None if auth.refusal is None else auth.refusal.detail}")
        self.assertEqual(_ledger_units(self.ledger_dir), [2])

    def test_the_ORDINARY_path_is_still_refused_with_no_invocation_ledger(self):
        """The other half of the split, and the reason the old refusal is still
        covered: it is live for the ordinary intent, whose store is still the
        caller's. Deleting the old test outright would have retired the assertion
        along with the premise."""
        self.register()
        op = self.op()
        auth = wa.authorize_operation(
            op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
            target="live", descriptor_set=[_entry(accepted=True)],
            cap_ledger=None, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertFalse(auth.authorized)
        self.assertIn("no invocation ledger supplied",
                      auth.refusal.detail["reason"])

    def test_a_trial_is_still_refused_with_no_determinable_cap(self):
        self.register(blast_radius_cap=None)
        self.assertRefused(
            self.authorize_trial(self.op(),
                                 descriptor_set=[_entry(blast_radius_cap=None)]),
            contains="no blast-radius cap could be determined")

    def test_a_trial_is_still_refused_over_the_cap(self):
        self.register(blast_radius_cap=1)
        refusal = self.assertRefused(
            self.authorize_trial(self.op(n=2),
                                 descriptor_set=[_entry(blast_radius_cap=1)]))
        # RETARGETED TWICE, and the second time onto the typed field. It first
        # pinned the prose "blast-radius cap of 1 reached"; when the two copies of
        # that sentence became one, it was re-pinned onto a longer prose fragment
        # of the surviving sentence — still a substring match on a sentence, which
        # is the vacuous-pass class, while a typed discriminator was available.
        # These three fields are it: the condition, WHICH ceiling refused, and its
        # limit. `ceiling_exceeded` has two values over the cap arms and is absent
        # from every other refusal condition, so the pin cannot be satisfied by the
        # sibling outcomes this call could have produced.
        self.assertEqual(refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)
        self.assertEqual(refusal.detail["ceiling_exceeded"],
                         write_gate.CEILING_OPERATION)
        self.assertEqual(refusal.detail["ceiling_limit"], 1)
        self.assertEqual(refusal.detail["units_consumed_before"], 0)
        # The impostor for the pin above, differing in exactly one respect: the
        # run's budget is the binding ceiling instead of the capability's own
        # limit. The same three fields answer differently, so a pin that could not
        # tell the two apart would be satisfied by both.
        other = self.assertRefused(
            self.authorize_trial(self.op(n=2),
                                 descriptor_set=[_entry(blast_radius_cap=25)],
                                 run_ceiling=1))
        self.assertEqual(other.detail["ceiling_exceeded"],
                         write_gate.CEILING_RUN_APPROVAL)
        self.assertNotEqual(other.detail["ceiling_exceeded"],
                            refusal.detail["ceiling_exceeded"])

    def test_a_trial_is_still_bound_by_the_non_graduating_recovery_floor(self):
        self.register(risk_class="standing_automation")
        self.assertRefused(
            self.authorize_trial(
                self.op(),
                descriptor_set=[_entry(risk_class="standing_automation",
                                       recovery_profile_ref=None)]),
            contains="non-graduating recovery floor is not satisfied")

    def test_a_trial_is_still_refused_for_a_paused_op_kind(self):
        self.register()
        op = self.op()
        with hermetic_paused_mechanisms([op.op_kind]) as paused_root:
            self.assertRefused(self.authorize_trial(op, paused_root=paused_root),
                               contains="paused pending migration")

    def test_a_trial_still_requires_a_valid_unexpired_receipt(self):
        self.register()
        op = self.op()
        self.assertRefused(self.authorize_trial(op, receipt={}),
                           contains="receipt is missing or empty")
        self.assertRefused(
            self.authorize_trial(op, receipt=_receipt(op, valid=False)),
            contains="receipt has expired")

    def test_an_irreversible_trial_still_writes_the_irreversibility_audit(self):
        self.register(risk_class="irreversible_external")
        authorization = self.authorize_trial(
            self.op(), descriptor_set=[_entry(risk_class="irreversible_external")])
        self.assertTrue(authorization.authorized)
        ack = authorization.plan.gate_audit["irreversibility_acknowledgement"]
        self.assertIs(ack["reversible"], False)
        self.assertEqual(ack["units_consumed_in_window"], 1)


class BothExecutorsConsumeTheSamePlanTests(_Base):
    """The seam itself: one carrier, two consumers."""

    def test_a_trial_executor_double_consumes_the_authorized_plan(self):
        self.register()
        op = self.op(n=2)
        authorization = self.authorize_trial(op)
        self.assertTrue(authorization.authorized)
        plan = authorization.plan
        journal = _TrialExecutorDouble().execute(plan, self.client)
        self.assertEqual([e["unit_id"] for e in journal], ["m1", "m2"])
        self.assertEqual([e["state"] for e in journal],
                         ["apply_attempted", "apply_attempted"])
        self.assertEqual(self.client.applied,
                         [("m1", ["TRASH"]), ("m2", ["TRASH"])])
        # Everything the executor needed came off the plan — it never re-planned
        # and never re-resolved the dispatch.
        self.assertIs(plan.dispatch, get_dispatch(op.op_kind))
        self.assertEqual([u.unit_id for u in plan.units], ["m1", "m2"])
        self.assertEqual(sorted(plan.recovery_capsules), ["m1", "m2"])

    def test_the_ordinary_executor_consumes_the_same_carrier_shape(self):
        # RETARGETED off `native_undo` (an ordinary intent may not name the
        # trial target). The claim — one carrier shape, two executors — is
        # about the live-bounded funnel, which `bounded_sample` also traverses.
        self.register()
        op = self.op(n=2)
        authorization = wa.authorize_operation(
            op, _receipt(op), target="bounded_sample",
            descriptor_set=[_entry(declared_test_target="bounded_sample", accepted=True)],
            cap_ledger=self.ledger,
            capability_id=CAPABILITY_ID, bound_surface=op.surface)
        self.assertTrue(authorization.authorized, authorization.refusal)
        plan = authorization.plan
        self.assertEqual(plan.intent, wa.EXECUTION_INTENT_ORDINARY)
        self.assertIsNone(plan.trial_verdict)
        self.assertIsNone(plan.recovery_capsules)
        self.assertIsNone(plan.attempt_id)
        # Same fields the trial executor reads, from the same carrier type.
        self.assertIsInstance(plan, wa.AuthorizedPlan)
        self.assertEqual([u.unit_id for u in plan.units], ["m1", "m2"])
        self.assertIs(plan.dispatch, get_dispatch(op.op_kind))

    def test_a_trial_executor_double_rejects_an_ordinary_plan(self):
        # RETARGETED off `native_undo` for the same reason as its siblings. The
        # claim is that a trial executor refuses an ORDINARY plan, and it must
        # be made on a plan an ordinary authorization can actually produce.
        self.register()
        op = self.op()
        authorization = wa.authorize_operation(
            op, _receipt(op), target="bounded_sample",
            descriptor_set=[_entry(declared_test_target="bounded_sample", accepted=True)],
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(authorization.authorized, authorization.refusal)
        with self.assertRaises(AssertionError):
            _TrialExecutorDouble().execute(authorization.plan, self.client)


class OrdinaryPathIsUnchangedTests(unittest.TestCase):
    """The refactor must not move the ordinary path by a single behaviour."""

    def setUp(self):
        self.ledger = InvocationLedger()

    def _sheets_op(self, op_kind="delete_record", surface="google_sheets"):
        return Operation(surface=surface, object_id="obj:1", field="__record__",
                         new_value="<x>", op_kind=op_kind, batch_id="b1")

    def test_a_pre_acceptance_LIVE_write_is_still_refused(self):
        # The property this cut must not weaken while making the trial
        # reachable: a declared-but-unaccepted capability may run a bounded live
        # trial, and still may NOT run an ordinary live write.
        op = self._sheets_op()

        class _Client:
            def write(self, *a):
                raise AssertionError("a refused op must not reach the surface")

        # The identity IS supplied and DOES select the entry — otherwise the refusal
        # below would be the absent-identity one and this test would pass without ever
        # reaching the acceptance check it exists to pin.
        result = adapters_mod.run_operation(
            op, _receipt(op), _Client(), target="live",
            descriptor_set=[_entry(id=CAPABILITY_ID,
                                   risk_class="irreversible_external",
                                   accepted=False)],
            cap_ledger=self.ledger, capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_ACCEPTED)
        self.assertIn("no covering ACCEPTED descriptor phase",
                      result.detail["reason"])

    def test_an_absent_target_on_a_gated_op_is_still_refused(self):
        op = self._sheets_op()
        result = adapters_mod.run_operation(op, _receipt(op), None,
                                           descriptor_set=[], cap_ledger=self.ledger)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TARGET_ABSENT)
        self.assertIn("no target signal", result.detail["reason"])

    def test_a_bad_receipt_is_still_refused_after_the_gate(self):
        op = self._sheets_op(op_kind="set_status")
        result = adapters_mod.run_operation(op, {}, None)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail["reason"], "receipt is missing or empty")

    def test_a_dry_run_still_previews_without_writing(self):
        op = self._sheets_op()

        class _Client:
            def write(self, *a):
                raise AssertionError("dry_run must never reach client.write")

        result = adapters_mod.run_operation(op, _receipt(op), _Client(),
                                            target="dry_run")
        self.assertEqual(result.status, "written")
        self.assertTrue(result.detail["dry_run"])

    def test_an_unplannable_operation_is_still_a_clean_refusal(self):
        class _Exploding:
            UNDO_IS_ABSOLUTE_STATE_RESTORE = True

            def plan(self, params):
                raise KeyError("message_id")

            def apply_one(self, raw_client, unit):
                raise AssertionError

            def undo_one(self, raw_client, unit):
                raise AssertionError

            def verify_one(self, observer, unit):
                raise AssertionError

        register_adapter("fixture.authorization.exploding", _Exploding())
        self.addCleanup(unregister_adapter, "fixture.authorization.exploding")
        op = self._sheets_op(op_kind="fixture.authorization.exploding")
        result = adapters_mod.run_operation(op, _receipt(op), None, target="live")
        self.assertEqual(result.status, "refused")
        self.assertIn("could not plan effect units", result.detail["reason"])


class ZoneMembershipTests(unittest.TestCase):
    """SEALED_KERNEL membership, asserted in BOTH directions so the entry cannot
    quietly become decorative."""

    MODULE = "write_authorization.py"
    _PATH = _EXTERNAL_WRITE_DIR / "write_authorization.py"

    def test_module_is_enumerated_in_the_sealed_kernel_allowlist(self):
        self.assertIn(self.MODULE, zones.SEALED_KERNEL_MODULE_PATHS)
        self.assertEqual(zones.classify_zone(self._PATH, _EXTERNAL_WRITE_DIR),
                         zones.Zone.SEALED_KERNEL)

    def test_module_scans_clean_as_sealed_kernel(self):
        self.assertEqual(
            scan.scan_paths([self._PATH], allowed_root=_EXTERNAL_WRITE_DIR), [])

    def test_without_the_entry_the_scan_would_flag_kernel_wiring(self):
        # The counterfactual: membership is load-bearing, not decorative. The
        # KIND SET is the durable fact; no violation COUNT is recorded here,
        # because a count tracks how many times the module happens to name a
        # kernel symbol and goes stale on an added annotation.
        without = frozenset(zones.SEALED_KERNEL_MODULE_PATHS) - {self.MODULE}
        kinds = {v.kind for v in scan.scan_paths(
            [self._PATH], allowed_root=_EXTERNAL_WRITE_DIR,
            sealed_kernel_paths=without)}
        self.assertEqual(
            kinds,
            {"adapter_module_import", "adapter_registry_reference",
             "sealed_kernel_import"})

    def test_membership_does_not_let_capability_code_import_it(self):
        # A capability has no business authorizing its own write.
        self.assertNotIn("write_authorization",
                         scan._CAPABILITY_ALLOWED_EXTERNAL_WRITE_SUBMODULES)


class CeilingHonestyTests(unittest.TestCase):
    """The carrier's stated bound must be the CEILING, never a count of routes.

    This is a trust-surface prose guard, and it exists because the prose was wrong
    twice in two review rounds: first it omitted a route (subclassing), then it
    asserted a closed COUNT of remaining forgeries, which a plain
    allocate-then-assign reflection forgery falsifies. No enumeration of
    in-process reflection paths can be complete, so the honest statement is the
    enforcement ceiling this project already states for its sibling AST bypass
    scanner: a build-time anti-drift check backed by operator-as-approver, never a
    runtime sandbox, with the reflection paths it cannot close disclosed as
    within-ceiling bounds rather than left as silent gaps.

    Cheap by design — it reads the real docstrings, asserts no
    completeness-claiming vocabulary appears in them, and asserts the ceiling and
    the illustrative-not-exhaustive marker DO. That is enough to stop a third
    attempt at a count without pinning any wording this guard would then own.
    """

    # Vocabulary that can only be doing one job in a bound like this: claiming
    # completeness. Substring-matched, lowercased.
    _COMPLETENESS_CLAIMING = (
        "impossible", "exhaustive", "every route python offers",
        "cannot be forged", "unforgeable", "tamper-proof", "tamperproof",
    )

    # The NEGATED forms are the opposite of a completeness claim -- they are the
    # marker the bound is required to carry -- so they are removed before the ban
    # is applied, rather than dropped from the ban. A bare "is exhaustive" still
    # trips; "not exhaustive" is what the second test below insists on.
    _NEGATED_FORMS = ("not exhaustive", "non-exhaustive", "nonexhaustive")

    def setUp(self):
        # Under `python -OO` docstrings are stripped, so there is no prose to
        # check and every assertion below would be a confusing false red. Skipped
        # explicitly rather than silently passing on an empty string: the guard is
        # VACUOUS in that mode, not satisfied by it.
        if wa.__doc__ is None or wa.AuthorizedPlan.__doc__ is None:
            self.skipTest("docstrings stripped (-OO); there is no prose to check")

    def _trust_prose(self):
        """The module docstring plus the carrier's own class docstring — the two
        places a reader looks to learn what the carrier guarantees."""
        return "\n".join([wa.__doc__, wa.AuthorizedPlan.__doc__]).lower()

    def _prose_without_negations(self):
        prose = self._trust_prose()
        for negated in self._NEGATED_FORMS:
            prose = prose.replace(negated, "")
        return prose

    def test_the_bound_claims_no_completeness(self):
        prose = self._prose_without_negations()
        for phrase in self._COMPLETENESS_CLAIMING:
            self.assertNotIn(
                phrase, prose,
                f"the carrier's stated bound uses {phrase!r}. In-process "
                "reflection defeats every construction guard here by "
                "construction, so a completeness claim is false however it is "
                "phrased. State the ceiling instead")

    def test_the_bound_states_the_ceiling_and_marks_its_examples_illustrative(self):
        prose = self._trust_prose()
        self.assertIn("not a runtime sandbox", prose,
                      "the bound must name the enforcement ceiling explicitly")
        self.assertIn("anti-drift", prose,
                      "the bound must say what the guards ARE -- a build-time "
                      "anti-drift control -- not only what they are not")
        self.assertIn("not exhaustive", prose,
                      "any reflection examples the bound gives must be marked "
                      "illustrative, or the next reader will read them as the set")

    def test_no_forgery_count_is_asserted(self):
        """A bare count is the specific shape that was wrong. Catch it as a
        count, not as a particular sentence, so a rephrased count trips too."""
        prose = self._trust_prose()
        for count in ("one forgery", "two forgeries", "three forgeries",
                      "two remaining", "three remaining"):
            self.assertNotIn(
                count, prose,
                f"the bound counts remaining forgeries ({count!r}). Any count is "
                "a completeness claim about in-process reflection, which cannot "
                "be enumerated -- this has already been wrong twice")


class TrialCounterStoreConstructionAuthorityTests(_Base):
    """CONSTRUCTION AUTHORITY over the trial's blast-radius counter store.

    The defect these pin, measured through the real function before any of this
    was written: a trial authorized with a caller-supplied IN-MEMORY counter
    store was AUTHORIZED. A process-local store means the capability's limit
    starts again from nothing on every invocation, and a limit that restarts is
    not a limit -- the gate's own words for the live-target case, which a trial
    never reaches because its effective target is not the live one.

    A TYPE CHECK IS NOT THE PROPERTY. Requiring a disk-backed CLASS would still
    let a caller construct one against a fresh directory, which resets the count
    just as completely. So the kernel CONSTRUCTS the store, from an identity it
    derives itself, and an injected one is refused rather than ignored -- a
    silently-ignored argument is a surface asserting more than its inputs
    support, which is the defect class this whole family is about.

    WHERE the durable record lives stays a caller's argument (`ledger_dir`), for
    exactly the reason this function's own docstring already gives for
    `paused_root`: a test must be able to avoid ambient project state. WHAT the
    count is, is never a caller's.
    """

    def setUp(self):
        super().setUp()
        # AMBIENT ISOLATION FOR EVERY TEST IN THIS CLASS, not only the ones that
        # care. The kernel now CONSTRUCTS a store, so a test that forgets to name
        # a directory writes a real record into whatever the ambient default
        # resolves to -- and that default is RELATIVE, so it lands under the
        # working directory of the test run. That is not hypothetical: the first
        # run of this class created
        # `wizard/scripts/lib/security/invocation_ledgers/<hash>.ledger.json`
        # inside the repository. Patched here so no test in this class can do it
        # again, whatever else it gets wrong.
        #
        # The name patched is the one the CODE READS. `write_authorization`
        # imports the default by value at module scope (the package's
        # convention), so patching `write_gate.DEFAULT_LEDGER_DIR` rebinds a name
        # nothing under test consults -- which is exactly how the stray record
        # above came to be written while the test believed it was isolated.
        ambient = tempfile.TemporaryDirectory()
        self.addCleanup(ambient.cleanup)
        self.ambient_ledger_dir = ambient.name
        patch = mock.patch.object(wa, "DEFAULT_LEDGER_DIR", ambient.name)
        patch.start()
        self.addCleanup(patch.stop)

    def _decoded_records(self, ledger_dir):
        """Every ledger RECORD in `ledger_dir`, decoded as JSON.

        Read off disk rather than off any object the authorization returned: the
        claim is that a DURABLE record exists, and only the filesystem can answer
        that.

        Filtered on the package's own declared suffix, never on "every file
        present". The store writes a sibling `.lock` next to each record, and a
        first draft of this helper read that as JSON and died on it -- a defect in
        the instrument that would have read as a defect in the mechanism."""
        return [json.loads(path.read_text(encoding="utf-8"))
                for path in sorted(Path(ledger_dir).iterdir())
                if path.name.endswith(write_gate.LEDGER_FILE_SUFFIX)]

    # -- Reds that use ONLY symbols this package already had, so the failure is
    #    an assertion of ours rather than a missing name. -------------------

    def test_an_injected_counter_store_is_refused_on_a_trial(self):
        """The keystone. An injected store is REFUSED, not quietly replaced --
        because a silently-ignored argument leaves the caller believing it
        controls the window when it does not."""
        self.register()
        op = self.op()
        auth = self.authorize_trial(op, cap_ledger=InvocationLedger())
        self.assertRefused(auth)

    def test_an_injected_disk_backed_store_is_refused_too(self):
        """CLASS MEMBERSHIP IS NOT THE PROPERTY, and this is the test that says
        so. A caller passing a real `PersistentInvocationLedger` -- pointed at a
        directory of its own choosing, which is the whole objection -- is
        refused on the same ground as an in-memory one."""
        self.register()
        op = self.op()
        with tempfile.TemporaryDirectory() as fresh:
            scope = write_gate.LedgerScope(
                run_id="caller-chosen", capability_id=CAPABILITY_ID,
                op_kind=self.OP_KIND, contract_hash="c", implementation_hash="i",
                reviewed_set_digest="r")
            auth = self.authorize_trial(
                op,
                cap_ledger=write_gate.PersistentInvocationLedger(
                    scope, ledger_dir=fresh))
        self.assertRefused(auth)

    def test_the_kernel_constructs_the_store_and_the_record_names_the_capability(self):
        """The other half, and it is what closes the finding that a completed
        trial could leave NOTHING on disk naming the capability it ran for.

        The record is the closure: the current ledger format carries its whole
        six-part identity in the payload, so a reader with no run record in hand
        can still say whose window this was.

        Isolated by patching the package's own default rather than by naming a
        directory, so this test needs no argument that does not exist yet and its
        red is an assertion of ours."""
        self.register()
        op = self.op()
        with tempfile.TemporaryDirectory() as ledger_dir:
            with mock.patch.object(wa, "DEFAULT_LEDGER_DIR", ledger_dir):
                auth = self.authorize_trial(op, cap_ledger=None)
            self.assertTrue(
                auth.authorized,
                f"expected the kernel to supply the store; refused instead: "
                f"{None if auth.refusal is None else auth.refusal.detail}")
            records = self._decoded_records(ledger_dir)

        self.assertEqual(len(records), 1,
                         "exactly one durable window record is expected for one "
                         f"trial; got {len(records)}")
        scope = records[0]["scope"]
        self.assertEqual(scope["capability_id"], CAPABILITY_ID)
        self.assertEqual(scope["op_kind"], self.OP_KIND)
        self.assertEqual(
            scope["run_id"], auth.plan.attempt_id,
            "the window IS this attempt, so the record's run identity must be "
            "the attempt the kernel minted -- not a value from anywhere else")

    def test_a_trial_without_a_capability_identity_is_refused_ON_THAT_GROUND(self):
        """The window identity is not derivable without it, and a scope with a
        blank part hashes to a perfectly plausible digest -- so this refuses here
        rather than producing a window nobody owns.

        THE GROUND IS ASSERTED, NOT JUST THE REFUSAL. Without a capability id the
        pre-change code refuses anyway (the gate needs one to select a
        descriptor), so a test asserting only `refused` would PASS TODAY for a
        reason that has nothing to do with this change."""
        self.register()
        op = self.op()
        with tempfile.TemporaryDirectory() as ledger_dir:
            with mock.patch.object(wa, "DEFAULT_LEDGER_DIR", ledger_dir):
                auth = self.authorize_trial(op, cap_ledger=None,
                                            capability_id=None)
            self.assertEqual(len(self._decoded_records(ledger_dir)), 0,
                             "a refusal must construct no window at all")
        refusal = self.assertRefused(auth)
        self.assertEqual(refusal.detail.get("gate"), wa.AUTHORIZATION_GATE_NAME,
                         "the refusal must come from this layer, not from the "
                         "gate below it -- otherwise this test is measuring the "
                         "descriptor lookup, which refuses for its own reasons")
        # AND THE SPECIFIC CONDITION, because the layer alone does not discriminate.
        # Established by a surviving mutation rather than by foresight: with the
        # explicit identity check removed, the window scope's OWN construction-time
        # validation refuses too -- from this same layer, through the
        # underivable-identity arm -- so a test asserting only the layer passed
        # while the guard it names was gone. That is cause (c), a second guard over
        # the same case, and the response is to pin which one fired.
        #
        # The explicit check still earns its place: it names the missing input in a
        # sentence an operator can act on, where the fallback says only that a
        # description could not be built. That is the same reasoning the run
        # envelope's own window-id property gives for not routing through the scope.
        self.assertEqual(refusal.detail.get("condition"),
                         wa.CONDITION_TRIAL_CAPABILITY_ID_ABSENT)

    # -- Reds that DO name something new. Declared as such: for a parameter that
    #    does not exist yet the red is legitimately its absence, so the
    #    behaviour is established by the mutation battery, not by this red. ---

    def test_an_explicitly_named_ledger_directory_is_honoured(self):
        """`ledger_dir` is DATA, not authority. A caller may say WHERE the
        durable record lives -- the same reason this function already lets one
        name `paused_root` -- and never WHAT the count is."""
        self.register()
        op = self.op()
        with tempfile.TemporaryDirectory() as ledger_dir:
            auth = self.authorize_trial(op, cap_ledger=None,
                                        ledger_dir=ledger_dir)
            self.assertTrue(
                auth.authorized,
                f"refused: {None if auth.refusal is None else auth.refusal.detail}")
            self.assertEqual(len(self._decoded_records(ledger_dir)), 1)

    def test_the_injection_refusal_carries_its_typed_condition(self):
        """A caller must not have to parse a sentence to learn which check
        refused -- the package's standing idiom for every other refusal."""
        self.register()
        op = self.op()
        auth = self.authorize_trial(op, cap_ledger=InvocationLedger())
        refusal = self.assertRefused(auth)
        self.assertEqual(refusal.detail.get("condition"),
                         wa.CONDITION_TRIAL_LEDGER_INJECTED)

    def test_the_ordinary_intent_still_takes_a_caller_supplied_store(self):
        """The CONTROL, and it is why this change is narrow. The ordinary path is
        untouched: its store is still the caller's, because the gate's own
        live-target durability check already refuses a process-local one there.
        Without this control the tests above would also pass if the parameter had
        been broken for every intent.

        The operation is routed to `COPY_SURFACE`, because a copy TARGET on a
        live SURFACE is refused on its own separate ground -- which is how the
        first draft of this control failed, measuring the surface rule instead of
        the store rule."""
        self.register()
        op = self.op(surface=COPY_SURFACE)
        auth = wa.authorize_operation(
            op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
            target="copy", descriptor_set=[_entry()],
            cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
            bound_surface=op.surface)
        self.assertTrue(
            auth.authorized,
            f"the ordinary path must be unchanged; refused: "
            f"{None if auth.refusal is None else auth.refusal.detail}")


class TheTypedHoldPolicyIsConsultedAboveTheGateTests(_Base):
    """THE HOLD POLICY IS CONSULTED HERE, at the layer where `intent` lives and is
    already validated -- not at the gate.

    Why here and not in the trial driver, which is today the ONLY production caller
    that carries the trial intent: the gate's own comment states the rule against
    itself -- *"'No production caller today' is not a durable safety argument"* --
    and this placement covers any caller carrying the intent, including the second
    one nobody has written yet.

    Why not at the gate: `evaluate_write_gate` takes no `intent`, and adding one is
    a standing prohibition the design review upheld. A gate-resident rule could only
    key on the TARGET, which is the exact shape a prior refutation killed.

    THE POLICY IS REFUSAL-ONLY. It asks *is anything on record forbidding a trial?*
    and never *is there something to admit?* -- a capability with nothing queued has
    nothing forbidding it, and gating on the admission answer would refuse every
    first trial a new capability ever runs. That distinction is pinned in
    `test_hold_classification`; here it is pinned END TO END, through the real
    authorization entrypoint.
    """

    def _project(self, root, entries, ack=None):
        (root / "agents" / "handoffs").mkdir(parents=True, exist_ok=True)
        (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
            json.dumps(entries), encoding="utf-8")
        (root / "security").mkdir(parents=True, exist_ok=True)
        (root / "security" / "bespoke_writer_acknowledgements.json").write_text(
            json.dumps(ack or []), encoding="utf-8")
        return str(root)

    def test_an_INTEGRITY_hold_on_this_capability_refuses_the_trial(self):
        """The keystone. The capability's own code has a recorded violation, so a
        trial -- a real live write -- is refused before the gate is reached."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": CAPABILITY_ID,
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/inbox/runner.py", "status": "pending"},
            ])
            auth = self.authorize_trial(self.op(), project_root=root)
        refusal = self.assertRefused(auth)
        self.assertEqual(refusal.detail.get("gate"), wa.AUTHORIZATION_GATE_NAME)
        self.assertEqual(refusal.detail.get("condition"),
                         wa.CONDITION_TRIAL_HOLD_FORBIDS)

    def test_a_PROJECT_WIDE_blocking_violation_refuses_this_capabilitys_trial(self):
        """Attribution-free: the entry names a different capability entirely, and it
        still refuses. Precision about whose violation it is is a presentation
        affordance and never a safety input."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": "somebody_else",
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/other/writer.py", "status": "pending",
                 "violations": [{"path": "agents/other/writer.py",
                                 "rule": "raw_run_operation_reference"}]},
            ])
            auth = self.authorize_trial(self.op(), project_root=root)
        self.assertRefused(auth)

    def test_an_UNREADABLE_queue_refuses_rather_than_reading_as_nothing_queued(self):
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agents" / "handoffs").mkdir(parents=True)
            (root / "agents" / "handoffs" / "pending_migrations.json").write_text(
                "{not json", encoding="utf-8")
            auth = self.authorize_trial(self.op(), project_root=str(root))
        self.assertRefused(auth)

    def test_A_CONSENT_HOLD_STILL_AUTHORIZES__that_is_the_whole_point(self):
        """The pause this cut exists to let an operator leave. A lapsed approval is
        exactly what a trial re-earns, so it must NOT refuse here."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": CAPABILITY_ID, "kind": "acceptance_repudiated",
                 "status": "pending"},
            ])
            auth = self.authorize_trial(self.op(), project_root=root)
        self.assertTrue(
            auth.authorized,
            f"refused: {None if auth.refusal is None else auth.refusal.detail}")

    def test_A_BRAND_NEW_CAPABILITY_WITH_NOTHING_QUEUED_IS_AUTHORIZED(self):
        """THE BRICK THIS DESIGN EXISTS TO AVOID, pinned end to end. A capability
        seeking its FIRST acceptance has no queue entry at all, and the trial is how
        it earns the proof acceptance requires. A policy keyed on the ADMISSION
        answer would refuse it -- and would therefore make a new capability
        unacceptable forever."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [])
            auth = self.authorize_trial(self.op(), project_root=root)
        self.assertTrue(
            auth.authorized,
            f"a capability with nothing on record against it must reach its first "
            f"trial; refused: "
            f"{None if auth.refusal is None else auth.refusal.detail}")

    def test_a_FOREIGN_consent_hold_does_not_refuse_this_capability(self):
        """A different capability's lapsed approval is not this one's problem. The
        per-capability half must stay per-capability; only the project-wide
        INTEGRITY half is global."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": "somebody_else", "kind": "acceptance_stale",
                 "status": "pending"},
            ])
            auth = self.authorize_trial(self.op(), project_root=root)
        self.assertTrue(
            auth.authorized,
            f"refused: {None if auth.refusal is None else auth.refusal.detail}")

    def test_THE_ORDINARY_INTENT_NEVER_CONSULTS_THE_HOLD_POLICY(self):
        """The CONTROL, and it is what keeps this change narrow. The policy is the
        TRIAL protocol's admission rule. An ordinary write is governed by the gate's
        own paused-op_kind branch, which is untouched -- so an integrity hold that
        refuses a trial must not start refusing ordinary writes from this layer."""
        self.register()
        op = self.op(surface=COPY_SURFACE)
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": CAPABILITY_ID,
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/inbox/runner.py", "status": "pending"},
            ])
            auth = wa.authorize_operation(
                op, _receipt(op), intent=wa.EXECUTION_INTENT_ORDINARY,
                target="copy", descriptor_set=[_entry()],
                cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                bound_surface=op.surface, project_root=root)
        self.assertTrue(
            auth.authorized,
            f"the ordinary path must not consult the trial's hold policy; refused: "
            f"{None if auth.refusal is None else auth.refusal.detail}")

    def test_the_policy_is_reached_BEFORE_the_gate(self):
        """Ordering, asserted rather than assumed: a refusal here must not have
        consumed a blast-radius slot, so no durable window may exist afterwards."""
        self.register()
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(Path(tmp), [
                {"mechanism_id": CAPABILITY_ID,
                 "kind": "external_write_gate_violation",
                 "writer_relpath": "agents/inbox/runner.py", "status": "pending"},
            ])
            self.assertRefused(self.authorize_trial(self.op(), project_root=root))
        self.assertEqual(_ledger_units(self.ledger_dir), [])


if __name__ == "__main__":
    unittest.main()
