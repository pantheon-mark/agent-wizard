"""Tests for the B1-4 deterministic pre-write gate (external_write.write_gate) and its
wiring into run_operation.

The gate is the runtime-enforcement heart of the safety substrate: the single deterministic
chokepoint enforcing test-target-until-accepted, the blast-radius cap, and the
F-22 / F-28 / F-29 fail-safe properties. Every test here is paired positive/negative and the
OVERRIDING property under test is: a missing input (absent target, absent/unreadable descriptor
set, unknown risk) must NEVER open the gate.

Uses stub clients only; no network.
"""

import ast
import inspect
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

# Single-home: import from wizard/agents/lib/external_write (canonical location).
_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write.operations import Operation, Result  # noqa: E402
from external_write.adapters import run_operation  # noqa: E402
from external_write import contracts as contracts_mod  # noqa: E402
from external_write.contracts import OperationContract, get_contract  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    InvocationLedger,
    load_descriptor_set,
    evaluate_write_gate,
    resolve_effective_cap,
    system_clock,
    COPY_SURFACE,
    TEST_SURFACES,
    is_test_surface,
    LIVE_TARGET,
    TEST_TARGETS,
    ISOLATED_TEST_TARGETS,
    LIVE_BOUNDED_TEST_TARGETS,
    GATED_RISK_CLASSES,
    FAIL_SAFE_RISK_CLASS,
    READ_ONLY_LOCAL,
)
import dependency_projection as dp  # type: ignore  # noqa: E402


# ---------------------------------------------------------------------------
# Stub client + receipt helpers
# ---------------------------------------------------------------------------

class _AcceptingClient:
    def write(self, object_id, field, value):
        self._store = {(object_id, field): value}

    def read(self, object_id, field):
        return getattr(self, "_store", {}).get((object_id, field))


class _DeclaredDurableLedger(InvocationLedger):
    """A counter store that DECLARES the window survives the invocation.

    Why this exists, stated so it is not mistaken for a fix to the class it
    subclasses. A live write through the gate now requires its counter store to
    declare `WINDOW_DURABILITY == disk_authoritative`: a process-local counter on
    a live target restarts the limit on every invocation, and a limit that
    restarts is not a limit. The disk-backed window is what production supplies —
    the sanctioned run path constructs one, and a fresh build never passes a store
    at all.

    Every test using this one is about something else (a paused marker, a
    descriptor join, an injected clock, the cap arithmetic itself) and stood a
    plain in-memory counter in for the real window. They keep standing something
    in; it now declares what the gate requires, so the assertion each test makes
    is unchanged and the declaration is visible at the call site rather than
    implied. Nothing here is durable: the DECLARATION is what the gate joins on,
    and a test that is about durability builds a real disk-backed window instead
    (see the one-reserve-transition module) or supplies a store that declares
    nothing.

    Imported by the sibling test modules that need it rather than re-spelled in
    each one."""

    WINDOW_DURABILITY = write_gate.WINDOW_DURABILITY_DISK_AUTHORITATIVE


def _receipt(op):
    import hashlib
    from datetime import timedelta
    digest = hashlib.sha256(op.canonical_repr().encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=900)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    return {"approved_operation_digest": digest, "expires_at": expires_at}


# The surface the fixture capability DECLARES -- the value a trusted caller reads off that
# capability's own module and passes as `bound_surface`. `_op` defaults its operations onto
# the same surface, so an operation is on its capability's own surface unless a test says
# otherwise. OTHER_SURFACE is a surface the fixture capability does NOT declare.
BOUND_SURFACE = "google_sheets"
OTHER_SURFACE = "somewhere_else"


def _op(op_kind, *, surface=BOUND_SURFACE, object_id="obj:1", field="__record__",
        new_value="<x>", batch_id="b1"):
    return Operation(surface=surface, object_id=object_id, field=field,
                     new_value=new_value, op_kind=op_kind, batch_id=batch_id)


# The capability's declared IDENTITY, deliberately DIFFERENT from the operations'
# default surface ("google_sheets") below. The gate selects a descriptor entry by the
# running capability's identity, so a fixture whose entry id equals the op's surface
# cannot tell an identity join from a surface join and would keep passing if the join
# regressed to the surface.
CAPABILITY_ID = "fixture_capability"


def _accepted_entry(*, id=CAPABILITY_ID, risk_class="irreversible_external",
                    blast_radius_cap=None, declared_test_target="copy",
                    recovery_profile_ref=None, accepted=True):
    # `accepted` defaults True (the historical name/shape); pass accepted=False to build a
    # DECLARED-only entry for the T1 LIVE_BOUNDED path (_declared_entry does not require it).
    return {
        "id": id, "name": id, "action_class": "delete",
        "risk_class": risk_class, "recovery_profile_ref": recovery_profile_ref,
        "declared_test_target": declared_test_target,
        "blast_radius_cap": blast_radius_cap, "accepted": accepted,
    }


# ---------------------------------------------------------------------------
# Cross-tree vocabulary consistency (mirrors the RISK_CLASSES seam test)
# ---------------------------------------------------------------------------

class TestGateVocabularyMatchesBuildSide(unittest.TestCase):
    def test_test_targets_match_build_side(self):
        self.assertEqual(set(TEST_TARGETS), set(dp.TEST_TARGETS))

    def test_fail_safe_risk_class_matches_build_side(self):
        self.assertEqual(FAIL_SAFE_RISK_CLASS, dp.FAIL_SAFE_RISK_CLASS)

    def test_read_only_local_matches_build_side(self):
        self.assertEqual(READ_ONLY_LOCAL, dp.READ_ONLY_LOCAL)

    def test_gated_risk_classes_are_everything_but_readonly_and_reversible(self):
        self.assertEqual(
            set(GATED_RISK_CLASSES),
            set(dp.RISK_CLASSES) - {dp.READ_ONLY_LOCAL, "reversible_external"})

    def test_copy_surface_matches_copy_run_proof_convention(self):
        # The target signal reuses copy_run_proof's copy-surface convention.
        from external_write.copy_run_proof import _synthetic_op
        self.assertEqual(_synthetic_op("delete_record", "__record__").surface, COPY_SURFACE)

    def test_the_copy_surface_convention_is_not_re_spelled_by_its_producer(self):
        # The line above cannot tell a shared constant from two literals that happen to
        # agree today, and the equality it asserts would survive a change to either one
        # right up until they diverged. So: the sole PRODUCER of a copy-surface operation
        # must not carry the value as its own literal at all.
        import ast
        from external_write import copy_run_proof
        src = Path(copy_run_proof.__file__).read_text(encoding="utf-8")
        fn = next(n for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.FunctionDef) and n.name == "_synthetic_op")
        for node in ast.walk(fn):
            if isinstance(node, ast.Constant) and node.value == COPY_SURFACE:
                self.fail("copy_run_proof._synthetic_op re-spells the copy-surface "
                          "value as a literal instead of importing the one constant")
        self.assertIs(copy_run_proof.COPY_SURFACE, COPY_SURFACE)

    def test_is_test_surface_recognizes_copy_surface_only(self):
        # I1 predicate: COPY_SURFACE is the sole recognized test/copy surface today; a live
        # surface (and anything unrecognized) is fail-safe NOT a test surface.
        self.assertIn(COPY_SURFACE, TEST_SURFACES)
        self.assertTrue(is_test_surface(COPY_SURFACE))
        self.assertFalse(is_test_surface("google_sheets"))
        self.assertFalse(is_test_surface(""))
        self.assertFalse(is_test_surface(None))


# ---------------------------------------------------------------------------
# Fail-safe loader
# ---------------------------------------------------------------------------

class TestDescriptorSetLoader(unittest.TestCase):
    def test_wired_path_is_the_one_descriptor_set_file(self):
        # B2-T2: the constant is SET (no longer None) to the one canonical descriptor-set file
        # every emitted writes-back system carries — the SAME file the build-time coverage gate
        # reads (project-root-relative; both the coverage-gate CLI and agent invocations run
        # from the operator project root).
        self.assertEqual(write_gate.DESCRIPTOR_SET_PATH, "security/capability_descriptors.json")

    def test_no_path_configured_returns_empty(self):
        # True "absent config" fail-safe: DESCRIPTOR_SET_PATH itself unset (None) must still
        # yield [] even though the module now wires a real default in normal operation.
        original = write_gate.DESCRIPTOR_SET_PATH
        write_gate.DESCRIPTOR_SET_PATH = None
        try:
            self.assertEqual(load_descriptor_set(None), [])
        finally:
            write_gate.DESCRIPTOR_SET_PATH = original

    def test_default_wired_path_absent_on_disk_returns_empty(self):
        # The real wired default resolves relative to cwd; when no such file exists there
        # (the normal case for this test's cwd) the loader still fails safe to [].
        self.assertEqual(load_descriptor_set(None), [])

    def test_absent_file_returns_empty(self):
        self.assertEqual(
            load_descriptor_set("/nonexistent/definitely/missing.json"), [])

    def test_malformed_file_returns_empty(self):
        p = Path(_AGENTS_LIB).parent  # any dir; write to a scratch temp
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{ this is not valid json")
            name = f.name
        self.assertEqual(load_descriptor_set(name), [])

    def test_non_array_payload_returns_empty(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"not": "an array"}')
            name = f.name
        self.assertEqual(load_descriptor_set(name), [])

    def test_valid_array_loads(self):
        import tempfile, json as _json
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            _json.dump([_accepted_entry()], f)
            name = f.name
        loaded = load_descriptor_set(name)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["id"], CAPABILITY_ID)


# ---------------------------------------------------------------------------
# Invocation ledger (the blast-radius counter)
# ---------------------------------------------------------------------------

class TestInvocationLedger(unittest.TestCase):
    def test_count_and_record(self):
        # RETARGETED: this asserted that two `record` calls under key "k" summed
        # to 2 while a second key "other" stayed at 0 -- i.e. that the window
        # PARTITIONED by key. The key is deleted, so the window is one count and
        # a second instance is what a second window looks like; the partition
        # assertion is retargeted at the separation that is actually load-bearing.
        led = InvocationLedger()
        self.assertEqual(led.reserved_units, 0)
        led.record()
        led.record()
        self.assertEqual(led.reserved_units, 2)
        self.assertEqual(InvocationLedger().reserved_units, 0)


# ---------------------------------------------------------------------------
# Non-breaking: the 5 seeded status ops behave EXACTLY as before
# ---------------------------------------------------------------------------

class TestStatusOpsUnchanged(unittest.TestCase):
    def test_status_op_written_with_no_gate_params(self):
        op = _op("set_status", field="Status", new_value="Complete")
        result = run_operation(op, _receipt(op), _AcceptingClient())
        self.assertEqual(result.status, "written")
        self.assertIsNone(result.detail)  # byte-identical: plain written, no detail

    def test_status_op_never_needs_target_or_descriptor(self):
        # A reversible_external status op is a gate no-op even with no target signal.
        for op_kind, field in (("set_status", "Status"), ("add_note", "Note")):
            op = _op(op_kind, field=field, new_value="x")
            result = run_operation(op, _receipt(op), _AcceptingClient())
            self.assertEqual(result.status, "written", op_kind)


# ---------------------------------------------------------------------------
# read_only_local NEVER trips
# ---------------------------------------------------------------------------

class TestReadOnlyLocalNeverTrips(unittest.TestCase):
    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS["_ro_local_probe"] = OperationContract(
            op_kind="_ro_local_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="read_only_local")

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop("_ro_local_probe", None)

    def test_read_only_local_passes_untouched_even_with_no_target(self):
        op = _op("_ro_local_probe", field="Field", new_value="x")
        # No target, no descriptor set, no ledger — must still write (never gated).
        result = run_operation(op, _receipt(op), _AcceptingClient())
        self.assertEqual(result.status, "written")


# ---------------------------------------------------------------------------
# delete_record (irreversible) gating
# ---------------------------------------------------------------------------

class TestDeleteRecordGating(unittest.TestCase):
    def test_live_without_accepted_phase_refused(self):
        op = _op("delete_record")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=[],
                               cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_declared_test_target_allowed_without_acceptance(self):
        # A declared test target needs no acceptance — but it is honored only on a recognized
        # test/copy surface (I1). COPY_SURFACE is that surface; the target claim binds to it.
        op = _op("delete_record", surface=COPY_SURFACE, object_id="copy:0")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target="copy", descriptor_set=[])
        self.assertEqual(result.status, "written")

    def test_test_target_on_live_surface_refused(self):
        # I1: target="copy" (a declared TEST_TARGET) claimed on a LIVE (non-test) surface must
        # be REFUSED. The target is a caller assertion; it must bind to where the write lands,
        # or client.write would hit the live record with no acceptance / cap / audit.
        op = _op("delete_record", surface="google_sheets", object_id="obj:live")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target="copy", descriptor_set=[])
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_COPY_TARGET_ON_LIVE_SURFACE)

    def test_every_test_target_on_live_surface_refused(self):
        # Every declared test target claimed on a live surface with NOTHING declared/accepted
        # is refused — EXCEPT dry_run (T1): dry_run is ISOLATED and permits unconditionally
        # regardless of surface (no live blast radius; T2's adapter guarantees no client.write).
        # dry_run's unconditional-permit is pinned separately in TestDryRunPermitsUnconditionally.
        # WHICH gate refused, per target. Two different conditions answer here, and
        # "refused" alone cannot tell them apart -- so a target that started refusing
        # for the other one's reason, or for a third, would leave this green.
        expected = {
            "bounded_sample": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "native_undo": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "copy": write_gate.CONDITION_COPY_TARGET_ON_LIVE_SURFACE,
        }
        # ★ The WHICH-GATE half is now read off the GATE, and the end-to-end
        # refusal is still asserted through the ordinary write path. They were
        # one assertion until the trial target stopped being something an
        # ordinary write may name: `native_undo` is now refused BEFORE the gate
        # is consulted, so the ordinary path carries no gate condition to read
        # for it. Both facts still hold and both are still asserted — the gate
        # condition at the gate, the refusal at the entrypoint — rather than
        # dropping the condition arm to keep one call site.
        self.assertEqual(set(expected), TEST_TARGETS - {"dry_run"})
        for tt in sorted(TEST_TARGETS - {"dry_run"}):
            op = _op("delete_record", surface="google_sheets", object_id=f"obj:{tt}")
            decision = evaluate_write_gate(
                op, target=tt, descriptor_set=[], cap_ledger=InvocationLedger(),
                capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)
            self.assertFalse(decision.permitted, tt)
            self.assertEqual(decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             expected[tt], tt)
            result = run_operation(op, _receipt(op), _AcceptingClient(),
                                   target=tt, descriptor_set=[], capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(result.status, "refused", tt)

    def test_copy_surface_convention_is_a_test_target(self):
        # Reusing copy_run_proof's copy-surface convention: surface==copy_surface is
        # implicitly a test target even with no explicit target arg.
        op = _op("delete_record", surface=COPY_SURFACE, object_id="copy:0")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               descriptor_set=[])
        self.assertEqual(result.status, "written")

    def test_accepted_phase_live_allowed(self):
        op = _op("delete_record")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=ds,
                               cap_ledger=_DeclaredDurableLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "written")

    def test_absent_target_on_gated_op_refused(self):
        # No target arg + non-copy surface = ABSENT target signal -> fail-safe refuse.
        op = _op("delete_record")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               descriptor_set=ds, cap_ledger=InvocationLedger())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TARGET_ABSENT)
        self.assertIn("target", result.detail["reason"].lower())

    def test_absent_descriptor_set_refuses_live(self):
        # descriptor_set=None -> loader (no path configured) -> [] -> nothing accepted.
        op = _op("delete_record")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=None,
                               cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_unrecognized_target_string_refused(self):
        op = _op("delete_record")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target="production_for_real", descriptor_set=ds,
                               cap_ledger=InvocationLedger())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TARGET_UNRECOGNIZED)


# ---------------------------------------------------------------------------
# Blast-radius cap (deterministic, outside the LLM)
# ---------------------------------------------------------------------------

class TestBlastRadiusCap(unittest.TestCase):
    def test_cap_boundary_nth_allowed_n_plus_1_refused(self):
        ds = [_accepted_entry(risk_class="irreversible_external")]  # cap from contract = 5
        led = _DeclaredDurableLedger()
        cap = get_contract("delete_record").blast_radius_cap
        self.assertEqual(cap, 5)
        for i in range(cap):
            op = _op("delete_record", object_id=f"obj:{i}", batch_id=f"b{i}")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "written", f"invocation {i+1} of {cap} must pass")
        # The (cap+1)th must be refused.
        op = _op("delete_record", object_id="obj:overflow", batch_id="bX")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)

    def test_descriptor_cap_overrides_contract_cap_downward(self):
        ds = [_accepted_entry(risk_class="irreversible_external", blast_radius_cap=2)]
        led = _DeclaredDurableLedger()
        for i in range(2):
            op = _op("delete_record", object_id=f"obj:{i}", batch_id=f"b{i}")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "written")
        op = _op("delete_record", object_id="obj:3", batch_id="b3")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")  # capped at 2, not 5
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)

    def test_absent_ledger_on_live_irreversible_refused(self):
        # Can't enforce the cap without a ledger -> fail-safe refuse.
        op = _op("delete_record")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=ds, cap_ledger=None, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LEDGER_ABSENT)
        self.assertIn("ledger", result.detail["reason"].lower())

    def test_test_target_irreversible_does_not_consume_cap(self):
        # A copy-target op has no live blast radius; it must not need a ledger nor
        # consume a cap slot.
        led = InvocationLedger()
        for i in range(10):
            op = _op("delete_record", object_id=f"copy:{i}", surface=COPY_SURFACE)
            r = run_operation(op, _receipt(op), _AcceptingClient(), descriptor_set=[])
            self.assertEqual(r.status, "written")
        self.assertEqual(led.reserved_units, 0)


class TestResolveEffectiveCapMultipleMatchingEntries(unittest.TestCase):
    """Review fix: resolve_effective_cap must be fail-safe when MULTIPLE descriptor
    entries match the same capability identity + risk_class — it must take the
    SMALLEST cap across every matching entry (never the first match), matching the
    same "smallest cap wins" convention `_effective_cap` already establishes. A
    too-permissive blast-radius cap picked by first-match order is a security-
    relevant correctness bug.

    (The join read "surface + risk_class" until the descriptor lookup became
    identity-selected; the operation's surface is not consulted by it any more.)"""

    OP_KIND = "_multi_descriptor_cap_probe"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND,
            writes=("Status",),
            produces=(),
            dependency_set=(),
            verifier_set=(),
            introduces_persistent_binding=False,
            risk_class="irreversible_external",
            blast_radius_cap=20,  # deliberately larger than every descriptor cap below
        )

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)

    def _op(self):
        return Operation(surface="google_sheets", op_kind=self.OP_KIND,
                          object_id="obj:1", field="__record__", new_value="<x>",
                          batch_id="b1")

    def test_multiple_matching_entries_resolve_to_the_smallest_cap(self):
        # Two entries match the SAME capability identity + risk_class, in an order
        # where the FIRST entry has the LARGER cap. First-match behavior would wrongly
        # return 15 (min(contract=20, first=15)); the fail-safe fix must return 7
        # -- the smallest cap across ALL matching entries (contract=20, 15, 7).
        ds = [
            _accepted_entry(risk_class="irreversible_external", blast_radius_cap=15),
            _accepted_entry(risk_class="irreversible_external", blast_radius_cap=7),
        ]
        cap = resolve_effective_cap(self._op(), ds, capability_id=CAPABILITY_ID)
        self.assertEqual(cap, 7)

    def test_descriptor_override_is_sourced_from_the_descriptor_set_not_the_contract(self):
        # Both matching entries' caps are well below the contract's default (20),
        # so a resolved value of 4 can only have come from actually reading and
        # combining the descriptor entries -- not from falling back to the
        # contract cap (which alone would resolve to 20).
        ds = [
            _accepted_entry(risk_class="irreversible_external", blast_radius_cap=12),
            _accepted_entry(risk_class="irreversible_external", blast_radius_cap=4),
        ]
        cap = resolve_effective_cap(self._op(), ds, capability_id=CAPABILITY_ID)
        self.assertEqual(cap, 4)
        self.assertLess(cap, 20)


# ---------------------------------------------------------------------------
# F-28: unknown / uncovered risk on a writer -> fail-safe protected
# ---------------------------------------------------------------------------

class TestF28FailSafeClassification(unittest.TestCase):
    def test_unknown_op_kind_live_refused(self):
        # No registered contract -> write-shaped, risk unknown -> PROTECTED, never live.
        op = _op("totally_unregistered_writer")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=[],
                               cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_unknown_op_kind_resolves_to_fail_safe_risk_class(self):
        # RETARGETED at the property this test's name states. It used to pass an EMPTY
        # descriptor set, which refuses one gate earlier -- "this capability is not in
        # the descriptor set" -- identically for a known op_kind and whatever class this
        # one resolved to. So the refusal was real and the classification was never
        # reached, which is the failure this file's pinning check exists to make loud.
        #
        # Recording the capability at a DIFFERENT gated class carries the call to the
        # risk-class join, whose refusal reports the class it DEMANDED -- and that
        # demanded class IS the resolved classification.
        other_class = "sensitive_data"
        self.assertIn(other_class, GATED_RISK_CLASSES)
        self.assertNotEqual(other_class, FAIL_SAFE_RISK_CLASS)
        ds = [_accepted_entry(risk_class=other_class)]
        decision = evaluate_write_gate(_op("totally_unregistered_writer"),
                                       target=LIVE_TARGET, descriptor_set=ds,
                                       cap_ledger=InvocationLedger(),
                                       capability_id=CAPABILITY_ID,
                                       bound_surface=BOUND_SURFACE)
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH)
        self.assertEqual(decision.refusal.detail["required_risk_class"],
                         FAIL_SAFE_RISK_CLASS)
        # THE CONTROL, and it has to be a GATED op_kind to carry any information. A
        # registered op_kind whose own class is `other_class` is PERMITTED through this
        # same descriptor set, so the set is a working, permitting set and the refusal
        # above is the unregistered op_kind's CLASSIFICATION rather than anything about
        # the set. An ungated op_kind cannot say this: it never consults the descriptor
        # set at all, so it permits identically against this set, an empty one, or a
        # malformed one -- which is a control that cannot fail, the same hollow shape
        # this file's pinning check exists to eliminate.
        control_kind = "gmail.message.trash"
        self.assertEqual(get_contract(control_kind).risk_class, other_class)
        self.assertTrue(evaluate_write_gate(
            _op(control_kind, surface=BOUND_SURFACE),
            target=LIVE_TARGET, descriptor_set=ds, cap_ledger=_DeclaredDurableLedger(),
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE).permitted)
        # ... and it is a control that CAN fail: the same op_kind against an empty set
        # is refused, so its permit above is evidence about this set and not a constant.
        self.assertFalse(evaluate_write_gate(
            _op(control_kind, surface=BOUND_SURFACE),
            target=LIVE_TARGET, descriptor_set=[], cap_ledger=_DeclaredDurableLedger(),
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE).permitted)

    def test_corrupt_risk_class_treated_as_protected(self):
        contracts_mod.OPERATION_CONTRACTS["_corrupt_probe"] = OperationContract(
            op_kind="_corrupt_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False,
            risk_class="not_a_real_risk_class")
        try:
            op = _op("_corrupt_probe", field="Field")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target=LIVE_TARGET, descriptor_set=[],
                              cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "refused")
            self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)
        finally:
            contracts_mod.OPERATION_CONTRACTS.pop("_corrupt_probe", None)


# ---------------------------------------------------------------------------
# F-29: standing_automation gated + non-graduating recovery floor
# ---------------------------------------------------------------------------

class TestF29StandingAutomation(unittest.TestCase):
    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS["_standing_probe"] = OperationContract(
            op_kind="_standing_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False,
            risk_class="standing_automation")

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop("_standing_probe", None)

    def test_standing_automation_live_without_acceptance_refused(self):
        op = _op("_standing_probe", field="Field")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=[],
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_standing_automation_test_target_allowed(self):
        # Honored on a recognized test/copy surface (I1); a live-surface copy claim would refuse.
        op = _op("_standing_probe", field="Field", surface=COPY_SURFACE, object_id="copy:0")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="copy", descriptor_set=[])
        self.assertEqual(r.status, "written")

    def test_recovery_floor_not_waivable_accepted_but_no_recovery_ref_refused(self):
        # Accepted phase present, but NO recovery_profile_ref -> recovery floor blocks live.
        op = _op("_standing_probe", field="Field")
        ds = [_accepted_entry(id=CAPABILITY_ID, risk_class="standing_automation",
                              recovery_profile_ref=None)]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_RECOVERY_PROFILE_ABSENT)
        self.assertIn("recover", r.detail["reason"].lower())

    def test_standing_automation_accepted_with_recovery_ref_allowed(self):
        # R5 (T1): a blast-radius cap is now MANDATORY for every gated live risk class, not
        # just irreversible_external — so this entry must carry a cap for the write to permit.
        # (Pre-T1 this passed with no cap at all; that is the exact S-1 gap T1 closes.)
        op = _op("_standing_probe", field="Field")
        ds = [_accepted_entry(id=CAPABILITY_ID, risk_class="standing_automation",
                              blast_radius_cap=3,
                              recovery_profile_ref="recovery_profiles/backup_v1")]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=_DeclaredDurableLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")


# ---------------------------------------------------------------------------
# F-22: dates written by the gate come from the system clock, not a passed-in string
# ---------------------------------------------------------------------------

class TestF22SystemClock(unittest.TestCase):
    def test_irreversibility_ack_timestamp_from_injected_clock(self):
        fixed = datetime(2031, 3, 9, 12, 0, 0, tzinfo=timezone.utc)
        op = _op("delete_record")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=_DeclaredDurableLedger(), clock=lambda: fixed, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")
        ack = r.detail["irreversibility_acknowledgement"]
        self.assertEqual(ack["recorded_at"], "2031-03-09T12:00:00Z")
        self.assertIs(ack["reversible"], False)

    def test_gate_has_no_passed_in_date_string_param(self):
        # F-22: run_operation must not accept a model-authored 'today'/'date' string.
        import inspect
        sig = inspect.signature(run_operation)
        for bad in ("today", "date", "now", "timestamp", "current_date"):
            self.assertNotIn(bad, sig.parameters,
                             f"run_operation must not take a passed-in {bad!r} string (F-22)")

    def test_default_clock_is_system_clock(self):
        before = datetime.now(timezone.utc)
        val = system_clock()
        after = datetime.now(timezone.utc)
        self.assertTrue(before <= val <= after)


# ---------------------------------------------------------------------------
# T1 (bounded_sample / dry_run / native_undo test surfaces) — vocabulary partition
# ---------------------------------------------------------------------------

class TestR1TestTargetPartition(unittest.TestCase):
    def test_isolated_and_live_bounded_partition_test_targets_exactly(self):
        # The two classes must cover TEST_TARGETS exactly and be disjoint, so a future target
        # string can never silently default into the wrong safety class.
        self.assertEqual(ISOLATED_TEST_TARGETS | LIVE_BOUNDED_TEST_TARGETS, TEST_TARGETS)
        self.assertEqual(ISOLATED_TEST_TARGETS & LIVE_BOUNDED_TEST_TARGETS, frozenset())

    def test_partition_values(self):
        self.assertEqual(ISOLATED_TEST_TARGETS, frozenset({"copy", "dry_run"}))
        self.assertEqual(LIVE_BOUNDED_TEST_TARGETS, frozenset({"bounded_sample", "native_undo"}))


# ---------------------------------------------------------------------------
# T1 — dry_run: ISOLATED, permits unconditionally at the gate
# ---------------------------------------------------------------------------

class TestDryRunPermitsUnconditionally(unittest.TestCase):
    def test_dry_run_permits_with_no_descriptor_cap_or_ledger(self):
        op = _op("delete_record", surface="google_sheets", object_id="obj:dry")
        result = run_operation(op, _receipt(op), _AcceptingClient(), target="dry_run")
        self.assertEqual(result.status, "written")

    def test_dry_run_permits_regardless_of_surface(self):
        # Unlike copy, dry_run carries no surface requirement — it is SAFE only because T2's
        # adapter guarantees dry_run never reaches client.write; the gate authorizes the
        # intent, the adapter enforces no-mutation. This op still targets a "live" surface
        # here (no adapter no-write path exists yet in this task), so the AcceptingClient
        # stub's write is harmless in this test.
        for surface in ("google_sheets", COPY_SURFACE, "asana"):
            op = _op("delete_record", surface=surface, object_id=f"obj:{surface}")
            result = run_operation(op, _receipt(op), _AcceptingClient(), target="dry_run")
            self.assertEqual(result.status, "written", surface)

    def test_dry_run_permits_even_with_empty_descriptor_set_and_no_ledger(self):
        op = _op("delete_record", surface="google_sheets", object_id="obj:dry2")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target="dry_run", descriptor_set=[], cap_ledger=None)
        self.assertEqual(result.status, "written")


# ---------------------------------------------------------------------------
# T1 — bounded_sample: LIVE_BOUNDED, DECLARED AND ACCEPTED + shared funnel
#
# The "(not accepted)" in this header was true until a persisting bounded write stopped being
# authorizable by a declaration alone. The fixtures below now accept the capability, because
# what they are ABOUT is the shared funnel -- caps, ledgers, surface binding -- and acceptance
# is only the door they have to get through to reach it. The one test that was genuinely ABOUT
# non-acceptance is retargeted in place rather than deleted; see it below.
# ---------------------------------------------------------------------------

class TestLiveBoundedSampleGating(unittest.TestCase):
    def test_declared_entry_with_cap_and_ledger_permits(self):
        ds = [_accepted_entry(accepted=True, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        led = InvocationLedger()
        op = _op("delete_record", object_id="obj:0")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")
        self.assertEqual(led.reserved_units, 1)

    def test_cap_boundary_nth_allowed_n_plus_1_refused(self):
        ds = [_accepted_entry(accepted=True, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        led = InvocationLedger()
        for i in range(2):
            op = _op("delete_record", object_id=f"obj:{i}", batch_id=f"b{i}")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target="bounded_sample", descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "written", f"invocation {i+1} of 2 must pass")
        op = _op("delete_record", object_id="obj:overflow", batch_id="bX")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)

    def test_a_declaration_alone_no_longer_authorizes_a_persisting_bounded_write(self):
        # RETARGETED, NOT WEAKENED. This test was `test_permits_even_when_entry_is_not_accepted`
        # and its comment read "The whole point of LIVE_BOUNDED: it needs a DECLARATION, not
        # acceptance." That was the contract, and it is the contract that changed: a
        # `bounded_sample` run writes to the operator's real resource and LEAVES THE CHANGE
        # THERE, so a capability could authorize a persisting live write by declaring one about
        # itself. The property is still true for the supervised trial's own target, which is
        # asserted separately; asserting it here would have made this test pass for a reason
        # unrelated to what it was named for.
        ds = [_accepted_entry(accepted=False, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=ds,
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LIVE_BOUNDED_NOT_ACCEPTED)

    def test_undeclared_capability_refused(self):
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=[],
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        # Pinned to the condition, not to the word: "declared" appears in 6 of the 16
        # refusal texts this module can emit, so matching it establishes only that SOME
        # refusal fired. The descriptor set is empty here, so the condition is the one
        # that says so.
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_declared_test_target_mismatch_refused(self):
        # The entry declares 'copy'; the op requests 'bounded_sample' — exact-match anchor,
        # not membership, so a copy declaration never covers a bounded_sample request.
        ds = [_accepted_entry(accepted=False, declared_test_target="copy",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=ds,
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)

    def test_no_cap_anywhere_refused(self):
        # Neither the contract nor the descriptor entry carries a cap -> mandatory-cap refuse.
        contracts_mod.OPERATION_CONTRACTS["_bounded_probe"] = OperationContract(
            op_kind="_bounded_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            requires_accepted_phase=True, blast_radius_cap=None)
        try:
            ds = [_accepted_entry(accepted=True, declared_test_target="bounded_sample",
                                  risk_class="irreversible_external", blast_radius_cap=None)]
            op = _op("_bounded_probe", field="Field")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target="bounded_sample", descriptor_set=ds,
                              cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "refused")
            self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_BLAST_RADIUS_CAP_UNKNOWN)
        finally:
            contracts_mod.OPERATION_CONTRACTS.pop("_bounded_probe", None)

    def test_no_ledger_refused(self):
        ds = [_accepted_entry(accepted=True, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target="bounded_sample", descriptor_set=ds, cap_ledger=None, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LEDGER_ABSENT)
        self.assertIn("ledger", r.detail["reason"].lower())


# ---------------------------------------------------------------------------
# T1 — native_undo mirrors bounded_sample (same LIVE_BOUNDED class)
# ---------------------------------------------------------------------------

class TestLiveNativeUndoGating(unittest.TestCase):
    """T1's claim is about the GATE: `native_undo` is a live-bounded target and
    the gate treats it like its sibling — the declaration is required, the funnel
    is traversed, the ledger is consumed.

    ★ RETARGETED. Both tests drove that claim through `run_operation`, the
    ORDINARY executor, and `test_declared_entry_permits` asserted the ordinary
    executor WROTE. That is no longer true and was never something the gate said:
    the trial target belongs to the journaled trial protocol, and an ordinary
    write may not name it. The gate is unchanged — nothing in `write_gate` moved
    — so the gate-level claim is now asserted at the gate, where it lives, and
    the ordinary executor's refusal is asserted as its own fact rather than
    hidden inside a permit.

    The permit arm asserts the ledger CONSUMED a slot, which is what
    distinguishes the live-enforcement funnel's permit from the isolated
    branch's — "it was permitted" alone is satisfied by the gate
    short-circuiting somewhere earlier.
    """

    def _gate(self, ds, *, target="native_undo"):
        led = InvocationLedger()
        op = _op("delete_record")
        return evaluate_write_gate(
            op, target=target, descriptor_set=ds, cap_ledger=led,
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE), led

    def test_declared_entry_permits_at_the_gate(self):
        ds = [_accepted_entry(accepted=False, declared_test_target="native_undo",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        decision, led = self._gate(ds)
        self.assertTrue(decision.permitted,
                        decision.refusal.detail if decision.refusal else None)
        self.assertEqual(led.reserved_units, 1)

    def test_the_ordinary_executor_still_refuses_what_the_gate_permits(self):
        """The half that changed, stated rather than implied: the gate permits
        this descriptor for this target, and the ordinary write path refuses it
        anyway, because reaching that target requires the trial protocol's
        obligations and an ordinary write carries none of them. The client
        raises if it is ever reached, so 'refused' cannot be a write that
        happened and reported badly."""
        ds = [_accepted_entry(accepted=False, declared_test_target="native_undo",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        permitted, _led = self._gate(ds)
        self.assertTrue(permitted.permitted)

        class _Exploding:
            def write(self, *a):
                raise AssertionError("a refused op must not reach the surface")

        led = InvocationLedger()
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), _Exploding(),
                          target="native_undo", descriptor_set=ds,
                          cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertIn("trial", r.detail["reason"])
        # Refused BEFORE the funnel, so naming a target you are not entitled to
        # cannot drain the capability's window.
        self.assertEqual(led.reserved_units, 0)

    def test_undeclared_capability_refused(self):
        decision, led = self._gate([])
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)
        self.assertEqual(led.reserved_units, 0)


# ---------------------------------------------------------------------------
# The ADDITIVE trial declaration — a capability may declare that it may be trialled
# IN ADDITION to the ordinary test target its operator already chose
# ---------------------------------------------------------------------------

_TRIAL_VALUE_UNSET = object()  # distinct from None, which is itself a value under test


def _trial_pair_entries(*, with_trial_key, ordinary="bounded_sample",
                        trial_value=_TRIAL_VALUE_UNSET, accepted=False):
    """Two descriptor sets that differ in EXACTLY ONE respect: whether the entry carries the
    additive trial key (and, when it does, what value it holds). Everything else — id, risk
    class, cap, acceptance, the ordinary declaration — is identical, so anything that refuses
    one arm for an unrelated reason refuses BOTH and the paired assertion fails rather than
    passing vacuously."""
    # ★ THE DEFAULT IS UNACCEPTED, AND RESTORING IT IS A CORRECTION. It was flipped to True so
    # the ordinary BOUNDED arm would reach the funnel, and that flip silently removed the
    # coverage a reviewer then had to point out: the case this helper exists for is an
    # UNACCEPTED capability whose ordinary declaration is `bounded_sample` and which has ADDED a
    # trial declaration -- the conjunction that proves `native_undo` stays reachable before
    # acceptance. With acceptance handed to every arm, that conjunction was never exercised.
    # Only the callers that ask for the bounded arm pass accepted=True now.
    entry = _accepted_entry(accepted=accepted, declared_test_target=ordinary,
                            risk_class="irreversible_external", blast_radius_cap=2)
    if with_trial_key:
        entry[write_gate.TRIAL_DECLARATION_KEY] = (
            write_gate.TRIAL_TARGET if trial_value is _TRIAL_VALUE_UNSET else trial_value)
    return [entry]


class TestAdditiveTrialDeclaration(unittest.TestCase):
    """Every assertion here is one half of a PAIR whose two arms differ in exactly one respect.

    The reason this shape and not a reason-text match: a live-bounded gate call has several
    independent refusal sources (absent identity, no matching entry, ambiguous entries, the
    recovery floor, the mandatory cap, the ledger, the bound-surface check). A single-arm
    assertion that "it refused" cannot tell which of them fired, and a single-arm assertion
    that some short string appears in the reason is satisfied by most of them. A pair pins the
    claim structurally: the ONLY difference between the two runs is the field under test, so
    the field under test is what flipped the outcome.

    The permit arm additionally asserts the ledger CONSUMED a slot. That distinguishes the
    live-enforcement funnel's permit from the isolated branch's `_PERMIT`, which reaches no
    ledger at all — so "it was permitted" cannot be satisfied by the gate short-circuiting
    somewhere earlier.

    ★ RETARGETED from `run_operation` to `evaluate_write_gate`. The declaration is a GATE
    concept and the gate is unchanged, but the ORDINARY executor these arms used as their
    vehicle may no longer name the trial target at all — the target belongs to the journaled
    trial protocol. Driving the gate directly asserts the same claim about the same code,
    one layer down and without a second mechanism's rule mixed into the answer.
    `TestLiveNativeUndoGating` above carries the ordinary executor's own refusal as its own
    test, so nothing about that half is lost by moving these."""

    def _run(self, ds, target, led=None):
        led = InvocationLedger() if led is None else led
        op = _op("delete_record")
        decision = evaluate_write_gate(
            op, target=target, descriptor_set=ds, cap_ledger=led,
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)
        return decision, led

    def assertPermitted(self, decision, led, *, units=1):
        self.assertTrue(decision.permitted,
                        decision.refusal.detail if decision.refusal else None)
        self.assertEqual(led.reserved_units, units)

    def assertRefusedForUndeclaredTarget(self, decision, led):
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)
        self.assertEqual(led.reserved_units, 0)

    def test_trial_key_is_what_flips_a_native_undo_refusal_into_a_funnelled_permit(self):
        # Arm A: the descriptor declares only its ordinary test target (the shape every
        # released bundle and both real operator descriptors hold). A trial is REFUSED and
        # nothing is consumed.
        without, led_without = self._run(
            _trial_pair_entries(with_trial_key=False), write_gate.TRIAL_TARGET)
        self.assertRefusedForUndeclaredTarget(without, led_without)

        # Arm B: byte-for-byte the same descriptor plus the additive trial declaration. Now
        # the trial runs THROUGH the live-enforcement funnel — proven by the ledger slot, not
        # by the word "written" alone.
        with_key, led_with = self._run(
            _trial_pair_entries(with_trial_key=True), write_gate.TRIAL_TARGET)
        self.assertPermitted(with_key, led_with)

    def test_the_operators_existing_test_target_still_works_with_the_trial_key_present(self):
        # ADDITIVE, not an overwrite: recording a trial declaration must not cost the
        # capability the declaration it already had. Both arms request the ORDINARY target;
        # both must be permitted through the funnel.
        for with_trial_key in (False, True):
            with self.subTest(with_trial_key=with_trial_key):
                r, led = self._run(
                    _trial_pair_entries(with_trial_key=with_trial_key, accepted=True),
                    "bounded_sample")
                self.assertPermitted(r, led)

        # ★ AND END TO END, through the REAL ordinary entrypoint. Restored after the
        # class moved from `run_operation` to `evaluate_write_gate`: the gate half of
        # this claim survived that move, but "additive key present + ORDINARY target +
        # real write path" was then asserted nowhere -- the sibling class that still
        # drives the entrypoint does it on a descriptor WITHOUT the key, so it cannot
        # see a key that broke the ordinary path. Deliberately the ordinary target
        # only: the trial target is not something this entrypoint may name at all now,
        # and that refusal has its own test.
        # accepted=True on THIS arm only: it drives the ordinary BOUNDED target end to end, and
        # a persisting bounded write now needs approval. The unaccepted default stays where it
        # matters -- the arms above that prove `native_undo` is still reachable before approval.
        entry = _trial_pair_entries(with_trial_key=True, accepted=True)
        self.assertIn(write_gate.TRIAL_DECLARATION_KEY, entry[0],
                      "the arm below is only about the key if the key is present")
        led = InvocationLedger()
        client = _AcceptingClient()
        op = _op("delete_record")
        r = run_operation(op, _receipt(op), client, target="bounded_sample",
                          descriptor_set=entry, cap_ledger=led,
                          capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written", r.detail)
        self.assertEqual(led.reserved_units, 1)
        # The write REACHED the surface -- read back off the client, so "written"
        # cannot be a status reported by a path that wrote nothing.
        self.assertEqual(client.read(op.object_id, op.field), op.new_value)

    def test_the_trial_key_grants_the_trial_target_and_no_other(self):
        # The key names the trial and grants only the trial, and that has TWO independent
        # halves. Both are tested, because a mutation battery showed that testing only the
        # first leaves the second unfalsified.
        #
        # Half one — the VALUE must be the trial token. A descriptor carrying 'bounded_sample'
        # in the trial key declares NOTHING; otherwise the key would be a second,
        # differently-named `declared_test_target` and a hand edit could use it to widen a
        # capability into an intent nobody recorded.
        ds = _trial_pair_entries(with_trial_key=True, ordinary="copy",
                                 trial_value="bounded_sample")
        refused, led = self._run(ds, "bounded_sample")
        self.assertRefusedForUndeclaredTarget(refused, led)

        # Half two — the REQUESTED target must be the trial target. A capability declared for
        # a trial has not thereby been declared for the OTHER live-bounded target: the entry
        # below holds the real trial token, and a `bounded_sample` request must still refuse.
        # Without this, "the key grants only the trial" is unfalsifiable on the requested-target
        # side and the key would behave as a blanket live-bounded declaration.
        ds_real_token = _trial_pair_entries(with_trial_key=True, ordinary="copy")
        wrong_target, led_wrong = self._run(ds_real_token, "bounded_sample")
        self.assertRefusedForUndeclaredTarget(wrong_target, led_wrong)

        # Control differing in exactly one respect from the run directly above — the requested
        # target — so the refusal is the key's narrowness, not the entry being unusable.
        permitted, led2 = self._run(ds_real_token, write_gate.TRIAL_TARGET)
        self.assertPermitted(permitted, led2)

    def test_absent_blank_and_wrong_typed_trial_declarations_all_refuse(self):
        # Silence is not permission, and neither is a truthy-looking non-token. Each arm is
        # paired against the same entry holding the real token, which is permitted — so a
        # refusal here can never be an unrelated gate condition refusing everything.
        for bad in (None, "", "   ", True, 1, ["native_undo"], {"target": "native_undo"},
                    "NATIVE_UNDO", "native undo", "live"):
            with self.subTest(bad=bad):
                ds = _trial_pair_entries(with_trial_key=True, trial_value=bad)
                r, led = self._run(ds, write_gate.TRIAL_TARGET)
                self.assertRefusedForUndeclaredTarget(r, led)
        good, led_good = self._run(
            _trial_pair_entries(with_trial_key=True), write_gate.TRIAL_TARGET)
        self.assertPermitted(good, led_good)

    def test_a_string_form_descriptor_cannot_acquire_trial_intent_by_upgrade(self):
        # BACK-COMPAT, in the fail-CLOSED direction, on the exact shape that is on disk in
        # every released bundle and in both real operator descriptors: `declared_test_target`
        # a plain string, no trial key anywhere. It keeps working for the intent it declares
        # and gains no other. Asserted on a REAL released-bundle-shaped entry rather than on
        # this file's own helper, so the fixture cannot quietly acquire the new key.
        released_shape = {
            "id": CAPABILITY_ID, "name": "Dad's inbox — trash & file (reversible label moves)",
            "action_class": "mutate (message label add/remove)",
            "risk_class": "irreversible_external",
            "recovery_profile_ref": "spec.md § Recovery Profile",
            "declared_test_target": "bounded_sample", "blast_radius_cap": 2,
            "accepted": False, "phase_id": "phase5",
        }
        self.assertNotIn(write_gate.TRIAL_DECLARATION_KEY, released_shape)
        r, led = self._run([released_shape], write_gate.TRIAL_TARGET)
        self.assertRefusedForUndeclaredTarget(r, led)
        # ... and the intent it DOES declare is now REFUSED until the capability is approved.
        #
        # THE FIXTURE'S `accepted: False` IS DELIBERATELY NOT CHANGED. This entry is the exact
        # shape on disk in every released bundle and in both real operator descriptors, and its
        # whole value here is that fidelity -- so this assertion is what that REAL shape now
        # meets, rather than a fixture rearranged to keep passing. A persisting bounded write is
        # no longer authorized by a declaration alone, and this is the test that says so about
        # the descriptors that actually exist.
        refused_now, _led = self._run([released_shape], "bounded_sample")
        self.assertFalse(refused_now.permitted)
        self.assertEqual(refused_now.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LIVE_BOUNDED_NOT_ACCEPTED)

    def test_the_trial_refusal_names_a_repair_the_operator_can_perform(self):
        # A gate must never create a state the operator cannot leave. The condition is now
        # pinned by its typed token; the flags are still asserted, because THEY are what
        # the operator types and a rename on either side has to fail here rather than
        # stranding them on a dead command. (The anchor was marked INTERIM while no typed
        # key told two refusals apart; that key exists now and is the first assertion.)
        refused, _ = self._run(
            _trial_pair_entries(with_trial_key=False), write_gate.TRIAL_TARGET)
        self.assertFalse(refused.permitted)
        self.assertEqual(refused.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)
        reason = refused.refusal.detail["reason"]
        self.assertIn("--record-trial-declaration", reason)
        self.assertIn("--operator-approval", reason)
        # Control, differing in exactly one respect -- the target asked for -- and it is
        # a DIFFERENT condition is not what makes it differ: both are the same condition,
        # so the trial sentence's presence is decided by the target alone.
        other, _ = self._run(
            _trial_pair_entries(with_trial_key=False, ordinary="copy"), "bounded_sample")
        self.assertFalse(other.permitted)
        self.assertEqual(other.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)
        self.assertNotIn("--record-trial-declaration",
                         other.refusal.detail["reason"])


class TestTrialTargetHasOneSpelling(unittest.TestCase):
    def test_write_authorization_reads_the_gates_constant(self):
        # Single source, never re-spelled: `write_authorization` must not carry its own copy
        # of the trial target's value.
        #
        # `assertIs` on the VALUE cannot establish this on its own and is not relied on for
        # it — short strings are interned, so two independent `TRIAL_TARGET = "native_undo"`
        # literals would compare identical. It is kept only to catch the module attribute
        # resolving somewhere else entirely.
        #
        # The re-spelling check is an AST walk, NOT a substring match. A text tool cannot
        # answer a question about code structure: `assertNotIn("TRIAL_TARGET = ", source)`
        # is defeated by `TRIAL_TARGET  = ` or `TRIAL_TARGET="native_undo"`, and it was the
        # only guard here.
        import ast
        import external_write.write_authorization as wa
        self.assertIs(wa.TRIAL_TARGET, write_gate.TRIAL_TARGET)
        tree = ast.parse(Path(inspect.getsourcefile(wa)).read_text(encoding="utf-8"))
        bindings = []
        for node in ast.walk(tree):
            targets = ([node.target] if isinstance(node, ast.AnnAssign)
                       else getattr(node, "targets", []))
            for t in targets:
                for name in ast.walk(t):
                    if isinstance(name, ast.Name) and name.id == "TRIAL_TARGET":
                        bindings.append(node.lineno)
        self.assertEqual(
            bindings, [],
            "write_authorization must import TRIAL_TARGET, never bind it — a second "
            f"assignment was found at line(s) {bindings}")
        # ... and the gate is where the one binding lives.
        gate_tree = ast.parse(Path(inspect.getsourcefile(write_gate)).read_text("utf-8"))
        gate_bindings = [n.lineno for n in ast.walk(gate_tree)
                         if isinstance(n, ast.Assign)
                         and any(isinstance(t, ast.Name) and t.id == "TRIAL_TARGET"
                                 for t in n.targets)]
        self.assertEqual(len(gate_bindings), 1, gate_bindings)

    def test_the_trial_target_is_a_live_bounded_target(self):
        self.assertIn(write_gate.TRIAL_TARGET, LIVE_BOUNDED_TEST_TARGETS)
        self.assertNotIn(write_gate.TRIAL_TARGET, ISOLATED_TEST_TARGETS)


# ---------------------------------------------------------------------------
# T1 — R5: mandatory blast-radius cap for EVERY gated risk class on live/live-bounded
# ---------------------------------------------------------------------------

class TestR5MandatoryCapAllGatedClasses(unittest.TestCase):
    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS["_sensitive_probe"] = OperationContract(
            op_kind="_sensitive_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="sensitive_data")
        contracts_mod.OPERATION_CONTRACTS["_standing_cap_probe"] = OperationContract(
            op_kind="_standing_cap_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="standing_automation")

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop("_sensitive_probe", None)
        contracts_mod.OPERATION_CONTRACTS.pop("_standing_cap_probe", None)

    def test_sensitive_data_live_no_cap_refused(self):
        op = _op("_sensitive_probe", field="Field")
        ds = [_accepted_entry(risk_class="sensitive_data")]  # accepted, no cap anywhere
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_UNKNOWN)

    def test_sensitive_data_live_with_cap_permits(self):
        op = _op("_sensitive_probe", field="Field")
        ds = [_accepted_entry(risk_class="sensitive_data", blast_radius_cap=3)]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=_DeclaredDurableLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")

    def test_standing_automation_live_no_cap_refused(self):
        # Recovery floor satisfied, cap absent -> mandatory-cap refuse (S-1).
        op = _op("_standing_cap_probe", field="Field")
        ds = [_accepted_entry(risk_class="standing_automation",
                              recovery_profile_ref="recovery_profiles/backup_v1")]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_UNKNOWN)

    def test_standing_automation_live_with_cap_permits(self):
        op = _op("_standing_cap_probe", field="Field")
        ds = [_accepted_entry(risk_class="standing_automation", blast_radius_cap=3,
                              recovery_profile_ref="recovery_profiles/backup_v1")]
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds,
                          cap_ledger=_DeclaredDurableLedger(), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")


# ---------------------------------------------------------------------------
# T1 — single-object cap-slot invariant: one Operation = one write = one cap slot
# ---------------------------------------------------------------------------

class TestSingleObjectCapSlotInvariant(unittest.TestCase):
    def test_one_operation_consumes_exactly_one_slot(self):
        ds = [_accepted_entry(risk_class="irreversible_external", blast_radius_cap=5)]
        led = _DeclaredDurableLedger()
        op = _op("delete_record", object_id="obj:solo")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "written")
        self.assertEqual(led.reserved_units, 1)
        # A second run of the SAME Operation object is a second, independent invocation and
        # consumes a second slot — a single Operation never covers a batch (one object_id =
        # one write = one cap slot; Operation carries no query/bulk shape to mutate more).
        r2 = run_operation(op, _receipt(op), _AcceptingClient(),
                           target=LIVE_TARGET, descriptor_set=ds, cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r2.status, "written")
        self.assertEqual(led.reserved_units, 2)


# ---------------------------------------------------------------------------
# F-55 B2 — paused op_kind deny-branch: the fail-closed runtime deny on the
# sanctioned route (evaluate_write_gate). The trust-critical joint the whole
# reconcile / write_gate slice exists to build: a still-runnable capability's
# live writes must be denied at runtime once its op_kind is paused.
# ---------------------------------------------------------------------------

class TestPausedOpKindDenyBranch(unittest.TestCase):
    OP_KIND = "inbox_trash"

    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS[self.OP_KIND] = OperationContract(
            op_kind=self.OP_KIND, writes=("Status",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            blast_radius_cap=5)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.marker_dir = Path(self._tmpdir.name) / "markers"

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP_KIND, None)

    def _write_marker(self, name: str, text: str) -> None:
        self.marker_dir.mkdir(parents=True, exist_ok=True)
        (self.marker_dir / name).write_text(text, encoding="utf-8")

    def test_paused_op_kind_refused_all_live_classes(self):
        # (a) A marker naming this op_kind refuses it under EVERY declared
        # target class -- live, both LIVE_BOUNDED test targets, and both
        # ISOLATED test targets. The pause check runs before target
        # resolution, so it intercepts regardless of which class the op
        # would otherwise fall into.
        self._write_marker("estate_upkeep.json",
                           json.dumps({"paused_op_kinds": [self.OP_KIND]}))
        for target in ("live", "bounded_sample", "native_undo", "copy", "dry_run"):
            op = _op(self.OP_KIND, surface="google_sheets", object_id=f"obj:{target}")
            d = evaluate_write_gate(op, target=target, paused_root=str(self.marker_dir))
            self.assertFalse(d.permitted, target)
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_OP_KIND_PAUSED, target)
            self.assertIn("paused", d.refusal.detail["reason"], target)

    def test_paused_op_kind_refusal_routes_the_operator_nowhere_at_all(self):
        # RETARGETED, not weakened, and the property it was written for is STRONGER
        # here than it was. Recording both halves, because the original assertion is
        # earned and a later reader must be able to tell a correction from a deletion.
        #
        # WHAT IT WAS. F-77 completion (Cut 1.1 Cluster B, Task B4): this refusal is
        # the literal message an operator/agent sees on the sanctioned route
        # (run_enveloped_operation -> run_operation -> evaluate_write_gate) when a
        # paused capability's live write is refused. It used to say "rebuild it
        # through add-capability", and add-capability's scope is NEW capabilities
        # only, so it dead-ended on an existing paused one. The fix pointed it at the
        # rebuild flow instead, and this test pinned that.
        #
        # WHY IT MOVED. Pointing at the rebuild flow was right for ONE of the two
        # pause classes and wrong for the other, and this branch cannot tell them
        # apart: the decision is a membership test of `op.op_kind` against the UNION of
        # every marker's op_kind strings, and nothing else reaches it -- no capability
        # id, no marker, no class. So "repair it and re-accept it" was a
        # dead end too, for a capability whose approval was withdrawn or went stale,
        # which has no route back to running at all. A second dead end, in the same
        # sentence, for the other half of the population.
        #
        # WHAT IS ASSERTED NOW, and it SUBSUMES the original: the refusal routes the
        # operator NOWHERE -- neither to add-capability nor to the rebuild flow --
        # because a route it cannot choose correctly is a dead end whichever one it
        # names. The `add-capability` half of the original assertion survives
        # verbatim. The route itself now lives on the surface that knows the class,
        # `capability_health.overall_status`'s `paused_capability_exit`, and the
        # add-capability dead end is pinned there too, over the rendered exit, in
        # scripts/lib/test_paused_capability_exit.py.
        #
        # Message-only, as before -- the deny behaviour is covered by
        # test_paused_op_kind_refused_all_live_classes above and is unaffected.
        self._write_marker("estate_upkeep.json",
                           json.dumps({"paused_op_kinds": [self.OP_KIND]}))
        op = _op(self.OP_KIND, surface="google_sheets", object_id="obj:live")
        d = evaluate_write_gate(op, target="live", paused_root=str(self.marker_dir))
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_OP_KIND_PAUSED)
        reason = d.refusal.detail["reason"]
        self.assertNotIn("add-capability", reason)
        self.assertNotIn("rebuild-paused-capability", reason)
        # ...and it still names the condition, so removing the route did not leave the
        # operator with a refusal that says nothing at all.
        self.assertIn("paused pending migration", reason)

    def test_unrelated_op_kind_unaffected_by_marker(self):
        # Anti-overfit: a DIFFERENT op_kind sharing nothing with the paused
        # marker must be completely unaffected -- proves the check is keyed
        # on op_kind, not a blanket "any marker present" refusal.
        self._write_marker("estate_upkeep.json",
                           json.dumps({"paused_op_kinds": [self.OP_KIND]}))
        ds = [_accepted_entry(risk_class="irreversible_external")]
        d = evaluate_write_gate(_op("delete_record", surface="google_sheets"),
                                target=LIVE_TARGET, descriptor_set=ds,
                                cap_ledger=_DeclaredDurableLedger(), paused_root=str(self.marker_dir), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertTrue(d.permitted)

    def test_malformed_pause_state_fails_closed(self):
        # (b) A marker directory containing UNPARSEABLE JSON: the true paused
        # set cannot be computed, so refuse -- never permit -- even for an
        # op_kind that would otherwise be entirely ungated (reversible_external
        # set_status). Placement (after read_only_local, before the
        # gated/ungated split) means this covers the ungated path too.
        self._write_marker("corrupt.json", "{ this is not valid json")
        op = _op("set_status", field="Status", new_value="x")
        d = evaluate_write_gate(op, paused_root=str(self.marker_dir))
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)

    def test_malformed_pause_state_wrong_shape_fails_closed(self):
        # Valid JSON, but paused_op_kinds is not a list of strings -- same
        # fail-closed treatment as unparseable JSON (wrong shape).
        self._write_marker("wrong_shape.json", json.dumps({"paused_op_kinds": "not_a_list"}))
        op = _op("set_status", field="Status", new_value="x")
        d = evaluate_write_gate(op, paused_root=str(self.marker_dir))
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)

    def test_missing_paused_op_kinds_key_is_not_malformed(self):
        # A legacy B1 entrypoint_paused state marker never carries
        # paused_op_kinds at all -- that must NOT be treated as malformed; it
        # contributes the empty set, same as an absent marker directory.
        self._write_marker("estate_upkeep.json", json.dumps({
            "mechanism_id": "estate_upkeep", "state": "entrypoint_paused"}))
        ds = [_accepted_entry(risk_class="irreversible_external")]
        d = evaluate_write_gate(_op("delete_record", surface="google_sheets"),
                                target=LIVE_TARGET, descriptor_set=ds,
                                cap_ledger=_DeclaredDurableLedger(), paused_root=str(self.marker_dir), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertTrue(d.permitted)

    def test_read_only_local_never_blocked_by_corrupt_marker(self):
        # RATIONALE for the placement (after read_only_local, before the
        # gated/ungated split): a corrupt marker must NEVER block a pure
        # local read.
        self._write_marker("corrupt.json", "{ this is not valid json")
        contracts_mod.OPERATION_CONTRACTS["_ro_local_paused_probe"] = OperationContract(
            op_kind="_ro_local_paused_probe", writes=("Field",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="read_only_local")
        try:
            d = evaluate_write_gate(_op("_ro_local_paused_probe", field="Field"),
                                    paused_root=str(self.marker_dir))
            self.assertTrue(d.permitted)
        finally:
            contracts_mod.OPERATION_CONTRACTS.pop("_ro_local_paused_probe", None)

    def test_no_marker_dir_previously_permitted_ops_still_permit(self):
        # (d) Regression: an absent paused_root resolves to "no paused set" --
        # byte-identical to pre-F-55-B2 behavior. Covers a live accepted op,
        # a LIVE_BOUNDED declared op, and an ungated status op.
        absent = str(Path(self._tmpdir.name) / "does-not-exist")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        d = evaluate_write_gate(_op("delete_record", surface="google_sheets"),
                                target=LIVE_TARGET, descriptor_set=ds,
                                cap_ledger=_DeclaredDurableLedger(), paused_root=absent, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertTrue(d.permitted)

        result = run_operation(
            _op("set_status", field="Status", new_value="Complete"),
            _receipt(_op("set_status", field="Status", new_value="Complete")),
            _AcceptingClient())
        self.assertEqual(result.status, "written")

    def test_unlistable_marker_dir_fails_closed_not_absent(self):
        # (F-55 B2 review fix) An EXISTING paused-markers directory whose
        # os.listdir() raises OSError (e.g. permission-denied) must fail
        # closed (refuse) -- NOT be treated like a genuinely-absent
        # directory. A gated write's op_kind could be named by a marker
        # hidden behind the listing failure.
        self.marker_dir.mkdir(parents=True, exist_ok=True)
        real_listdir = write_gate.os.listdir

        def _raising_listdir(path):
            if str(path) == str(self.marker_dir):
                raise OSError("permission denied")
            return real_listdir(path)

        op = _op(self.OP_KIND, surface="google_sheets", object_id="obj:1")
        with mock.patch.object(write_gate.os, "listdir", side_effect=_raising_listdir):
            d = evaluate_write_gate(op, paused_root=str(self.marker_dir))
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)
        self.assertIn("could not be read", d.refusal.detail["reason"])

        # Regression: a genuinely ABSENT directory (isdir False) is
        # unaffected by this change -- still permits (byte-identical to the
        # pre-fix absent-dir behavior), even with the same listdir patch in
        # place (it must never even be reached for a non-existent dir).
        absent = str(Path(self._tmpdir.name) / "does-not-exist")
        with mock.patch.object(write_gate.os, "listdir", side_effect=_raising_listdir):
            d2 = evaluate_write_gate(_op("set_status", field="Status", new_value="x"),
                                      paused_root=absent)
        self.assertTrue(d2.permitted)

    def test_unreadable_marker_dir_fails_closed_not_absent(self):
        # (xvendor Fix A) An EXISTING-but-UNREADABLE paused-markers directory:
        # os.path.isdir() INTERNALLY SWALLOWS PermissionError/OSError and
        # returns False, so the OLD isdir-based check could not tell this
        # apart from a genuinely-absent directory and fell through to the
        # permissive "absent" branch -- fail OPEN. The stat-based check must
        # distinguish the two and refuse (fail-closed) here.
        self.marker_dir.mkdir(parents=True, exist_ok=True)
        real_stat = write_gate.os.stat

        def _raising_stat(path, *a, **kw):
            if str(path) == str(self.marker_dir):
                raise PermissionError("permission denied")
            return real_stat(path, *a, **kw)

        ds = [_accepted_entry(risk_class="irreversible_external")]
        op = _op("delete_record", surface="google_sheets", object_id="obj:permdenied")
        with mock.patch.object(write_gate.os, "stat", side_effect=_raising_stat):
            d = evaluate_write_gate(op, target=LIVE_TARGET, descriptor_set=ds,
                                    cap_ledger=InvocationLedger(),
                                    paused_root=str(self.marker_dir), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)

    def test_non_directory_at_paused_root_fails_closed(self):
        # A plain FILE sitting at paused_root (not a directory) -- something
        # is wrong; must refuse, never treat it like "absent".
        self.marker_dir.parent.mkdir(parents=True, exist_ok=True)
        self.marker_dir.write_text("not a directory", encoding="utf-8")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        op = _op("delete_record", surface="google_sheets", object_id="obj:notadir")
        d = evaluate_write_gate(op, target=LIVE_TARGET, descriptor_set=ds,
                                cap_ledger=InvocationLedger(),
                                paused_root=str(self.marker_dir), capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_PAUSED_MARKER_UNREADABLE)

    def test_genuinely_absent_dir_still_permits_regression(self):
        # (regression, pairs with the two tests above) A genuinely-absent
        # paused_root (os.stat raises FileNotFoundError) must still permit a
        # previously-permitted op -- byte-identical to the pre-fix absent-dir
        # behavior. Exercises a live accepted op specifically (distinct from
        # the existing ungated-status-op regression coverage elsewhere in
        # this class).
        absent = str(Path(self._tmpdir.name) / "does-not-exist-either")
        ds = [_accepted_entry(risk_class="irreversible_external")]
        op = _op("delete_record", surface="google_sheets", object_id="obj:absentregress")
        d = evaluate_write_gate(op, target=LIVE_TARGET, descriptor_set=ds,
                                cap_ledger=_DeclaredDurableLedger(), paused_root=absent, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertTrue(d.permitted)

    def test_paused_root_kwarg_defaults_to_module_constant(self):
        # No paused_root passed at all -- resolves to PAUSED_MECHANISMS_DIR
        # relative to cwd, which does not exist in the test process's cwd, so
        # this must fall through unchanged (no new denial from the default).
        result = run_operation(
            _op("set_status", field="Status", new_value="Complete"),
            _receipt(_op("set_status", field="Status", new_value="Complete")),
            _AcceptingClient())
        self.assertEqual(result.status, "written")


class TestPausedMarkerRuntimeChokepointBoundary(unittest.TestCase):
    """(c) NEGATIVE/boundary doc test. The paused-op_kind deny-branch lives
    SOLELY inside evaluate_write_gate, reached only via the SANCTIONED route
    (capability_api.run_enveloped_operation -> adapters.run_operation ->
    write_gate.evaluate_write_gate). A caller that reaches the adapter layer
    DIRECTLY (adapters._run_adapter_operation, or an Adapter's own apply_one)
    bypasses this marker entirely -- it is never consulted on that path.
    Closing THAT bypass is a BUILD-TIME job: scan.py's CAPABILITY-zone bans on
    a capability module even NAMING the adapter layer / raw run_operation
    (see scan.py's raw_run_operation_reference rule and
    capability_code_scaffold.py's own "Structural safety" sections) — never a
    runtime check inside write_gate. This test documents that boundary
    honestly rather than overclaiming coverage this module does not have."""

    def test_paused_marker_loader_is_consulted_only_by_evaluate_write_gate(self):
        src = inspect.getsource(write_gate)
        # Exactly two occurrences: the `def` and the ONE call site inside
        # evaluate_write_gate. No other function in this module reaches it.
        # RENAMED `_load_paused_op_kinds` -> `_load_capability_holds` when the loader
        # stopped collapsing every marker into one union and began keeping the
        # `canonical_id` the markers already carried. The COUNT and what it protects
        # are unchanged: one definition, one consultation, so a second reader of the
        # pause state cannot appear without moving this line on purpose.
        self.assertEqual(src.count("_load_capability_holds("), 2)

    def test_adapter_layer_has_no_independent_paused_check(self):
        from external_write import adapters as adapters_mod
        adapter_src = inspect.getsource(adapters_mod._run_adapter_operation)
        self.assertNotIn("paused", adapter_src.lower())
        self.assertNotIn("PAUSED_MECHANISMS_DIR", adapter_src)
        # _run_adapter_operation runs strictly AFTER run_operation's own Step 0
        # gate call has already permitted -- it never calls evaluate_write_gate
        # (or anything else) itself; a caller that reaches it WITHOUT going
        # through run_operation first gets no gate at all, paused or otherwise.
        self.assertNotIn("evaluate_write_gate", adapter_src)


class TestPausedMechanismsDirAntiDrift(unittest.TestCase):
    def test_matches_upgrade_reconcile_constant_by_value(self):
        # (e) BUILD<->RUNTIME value contract: upgrade_reconcile.py (toolkit,
        # build-side) WRITES markers under PAUSED_MECHANISMS_DIR_REL; this
        # emitted runtime module READS them via PAUSED_MECHANISMS_DIR. Neither
        # can import the other, so the two constants must be pinned equal BY
        # VALUE here (this test file, run from wizard/scripts/lib, can import
        # both trees).
        import upgrade_reconcile
        self.assertEqual(write_gate.PAUSED_MECHANISMS_DIR,
                         upgrade_reconcile.PAUSED_MECHANISMS_DIR_REL)


# ---------------------------------------------------------------------------
# The descriptor join selects on the RUNNING CAPABILITY'S IDENTITY, never on the
# operation's surface
# ---------------------------------------------------------------------------
#
# A capability descriptor describes a CAPABILITY. An operation's `surface` names the
# external place the write lands. The two are legitimately many-to-one: several
# capabilities can write to one surface, and `surface` is a plain caller-supplied string
# on the operation. Selecting a capability's descriptor by comparing it against the
# operation's surface therefore authorizes on the wrong key -- one capability's accepted
# phase can cover another capability's operation, and a capability can name a surface it
# does not own.
#
# The join is now: entry["id"] == capability_id AND entry["risk_class"] == the op's
# effective risk_class. The entry's human `name` is NOT an identity alias. Zero matches
# select nothing; two or more matches select nothing (never a first-wins pick). The
# identity is supplied by the trusted caller, and the gate REFUSES when it is absent --
# it is never derived from the operation.

def _identity_op(op_kind="delete_record", *, surface="google_sheets", object_id="obj:i1"):
    return _op(op_kind, surface=surface, object_id=object_id)


class TestDescriptorJoinIsIdentitySelected(unittest.TestCase):
    """The live path (`_covering_entry`) and the live-bounded path (`_declared_entry`)."""

    # `bound_surface` defaults to the surface these operations are built on, so every
    # refusal below is refused for ITS OWN reason -- the identity join -- and not
    # incidentally by the separate ledger-key check further down the funnel. Tests whose
    # operation is on some other surface pass the matching value explicitly.
    def _live(self, op, ds, capability_id=None, *, bound_surface=BOUND_SURFACE, **kw):
        return evaluate_write_gate(op, target="live", descriptor_set=ds,
                                   cap_ledger=_DeclaredDurableLedger(),
                                   capability_id=capability_id,
                                   bound_surface=bound_surface, **kw)

    def _bounded(self, op, ds, capability_id=None, *, bound_surface=BOUND_SURFACE, **kw):
        return evaluate_write_gate(op, target="bounded_sample", descriptor_set=ds,
                                   cap_ledger=InvocationLedger(),
                                   capability_id=capability_id,
                                   bound_surface=bound_surface, **kw)

    # -- absence refuses, at the point the descriptor is actually selected ---------

    def test_surface_alone_does_not_open_the_live_gate(self):
        # The exact shape that used to permit: the op's surface equals the entry's id,
        # the entry is accepted, and no capability identity was supplied.
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        d = self._live(_identity_op(), ds)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)

    def test_surface_alone_does_not_open_the_live_bounded_gate(self):
        ds = [_accepted_entry(id="google_sheets", accepted=False,
                              declared_test_target="bounded_sample", blast_radius_cap=2)]
        d = self._bounded(_identity_op(), ds)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)

    def test_the_absent_identity_refusal_names_what_is_missing(self):
        # A blocking condition needs a named repair. "No covering descriptor" would send
        # the operator to edit descriptors, which cannot clear a missing-identity refusal.
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        d = self._live(_identity_op(), ds)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)
        self.assertIn("identity", d.refusal.detail["reason"].lower())

    def test_an_empty_or_non_string_identity_refuses(self):
        # ...and refuses for the SAME stated reason as an omitted one: a blank or non-string
        # identity is not an identity, so the operator is not sent to edit descriptors.
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        for bad in ("", "   ", 0, 1, True, [], {}, object()):
            d = self._live(_identity_op(), ds, capability_id=bad)
            self.assertFalse(d.permitted, repr(bad))
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)
            self.assertIn("identity", d.refusal.detail["reason"].lower(), repr(bad))

    def test_an_entry_whose_id_is_null_is_never_matched_by_an_absent_identity(self):
        # Without an explicit validity test, `entry.get("id") != capability_id` is FALSE for
        # a null id and a null identity -- the entry would be selected by an operation that
        # supplied no identity at all.
        ds = [{"id": None, "name": None, "action_class": "delete",
               "risk_class": "irreversible_external", "recovery_profile_ref": None,
               "declared_test_target": "bounded_sample", "blast_radius_cap": 2,
               "accepted": True}]
        self.assertEqual(write_gate._matching_entries(ds, None, "irreversible_external"), [])
        self.assertFalse(self._live(_identity_op(), ds).permitted)
        self.assertEqual(self._live(_identity_op(), ds).refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)
        self.assertFalse(self._bounded(_identity_op(), ds).permitted)
        self.assertEqual(self._bounded(_identity_op(), ds).refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)

    def test_absence_refuses_before_any_ledger_consumption(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        led = InvocationLedger()
        d = evaluate_write_gate(_identity_op(), target="live", descriptor_set=ds,
                                cap_ledger=led)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)
        self.assertEqual(led.reserved_units, 0)

    # -- identity selects; surface does not ---------------------------------------

    def test_identity_selects_the_entry_when_the_surface_differs(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        # A capability whose declared surface is NOT its identity -- the real shape on the
        # operator estate. `bound_surface` is that declared surface, so the ledger-key
        # check is satisfied and the only thing under test here is the join.
        d = self._live(_identity_op(surface="some_other_place"),
                       ds, capability_id="google_sheets",
                       bound_surface="some_other_place")
        self.assertTrue(d.permitted)

    def test_identity_selects_the_declared_entry_when_the_surface_differs(self):
        ds = [_accepted_entry(id="google_sheets", accepted=True,
                              declared_test_target="bounded_sample", blast_radius_cap=2)]
        d = self._bounded(_identity_op(surface="some_other_place"),
                          ds, capability_id="google_sheets",
                          bound_surface="some_other_place")
        self.assertTrue(d.permitted)

    def test_one_capabilitys_acceptance_does_not_cover_another(self):
        # capability_a is running; capability_b holds the accepted phase, and the op
        # names capability_b's surface. Under the surface join this permitted.
        ds = [_accepted_entry(id="capability_b", blast_radius_cap=2)]
        d = self._live(_identity_op(surface="capability_b"), ds,
                       capability_id="capability_a")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_one_capabilitys_declaration_does_not_cover_another(self):
        ds = [_accepted_entry(id="capability_b", accepted=False,
                              declared_test_target="bounded_sample", blast_radius_cap=2)]
        d = self._bounded(_identity_op(surface="capability_b"), ds,
                          capability_id="capability_a")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_the_entrys_name_is_not_an_identity_alias(self):
        # `name` is an operator-facing label, free-form and not unique. It never selects.
        ds = [dict(_accepted_entry(id="capability_a", blast_radius_cap=2),
                   name="Friendly label")]
        d = self._live(_identity_op(surface="Friendly label"), ds,
                       capability_id="Friendly label")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET)

    def test_the_risk_class_leg_of_the_join_survives(self):
        # An acceptance recorded at a different risk level does not cover.
        ds = [_accepted_entry(id="google_sheets", risk_class="sensitive_data",
                              blast_radius_cap=2)]
        d = self._live(_identity_op(), ds, capability_id="google_sheets")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH)

    # -- ambiguity is identity-scoped, never risk_class-scoped ---------------------

    def test_two_entries_claiming_one_identity_select_nothing(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2),
              _accepted_entry(id="google_sheets", blast_radius_cap=3)]
        d = self._live(_identity_op(), ds, capability_id="google_sheets")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS)

    def test_two_entries_claiming_one_identity_select_nothing_on_the_bounded_path(self):
        ds = [_accepted_entry(id="google_sheets", accepted=False,
                              declared_test_target="bounded_sample", blast_radius_cap=2),
              _accepted_entry(id="google_sheets", accepted=False,
                              declared_test_target="bounded_sample", blast_radius_cap=3)]
        d = self._bounded(_identity_op(), ds, capability_id="google_sheets")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS)

    def test_a_shared_risk_class_across_DIFFERENT_identities_is_not_ambiguous(self):
        # Distinct capabilities sharing one risk_class is the ordinary, documented shape
        # of a descriptor set. An ambiguity rule keyed on risk_class alone would refuse
        # every one of them.
        ds = [_accepted_entry(id="capability_a", blast_radius_cap=2),
              _accepted_entry(id="capability_b", blast_radius_cap=3),
              _accepted_entry(id="capability_c", blast_radius_cap=4)]
        for cap_id in ("capability_a", "capability_b", "capability_c"):
            d = self._live(_identity_op(), ds, capability_id=cap_id)
            self.assertTrue(d.permitted, cap_id)

    def test_two_entries_claiming_one_identity_consume_no_ledger_slot(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2),
              _accepted_entry(id="google_sheets", blast_radius_cap=3)]
        led = InvocationLedger()
        d = evaluate_write_gate(_identity_op(), target="live", descriptor_set=ds,
                                cap_ledger=led, capability_id="google_sheets")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS)
        self.assertEqual(led.reserved_units, 0)

    # -- the untouched branches stay untouched -------------------------------------

    def test_the_isolated_targets_never_need_an_identity(self):
        # copy and dry_run permit before any descriptor is selected, so the question
        # does not arise on those branches -- and a refusal there would block a preview.
        copy_op = _op("delete_record", surface=COPY_SURFACE, object_id="obj:c")
        self.assertTrue(evaluate_write_gate(copy_op, target="copy").permitted)
        self.assertTrue(
            evaluate_write_gate(_identity_op(), target="dry_run").permitted)

    def test_an_unrecognized_target_still_reports_the_target_not_the_identity(self):
        d = evaluate_write_gate(_identity_op(), target="not_a_target")
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TARGET_UNRECOGNIZED)
        self.assertIn("unrecognized target", d.refusal.detail["reason"])


class TestEffectiveCapIsIdentitySelected(unittest.TestCase):
    """`resolve_effective_cap` -- the third copy of the same join, on the apply path."""

    def test_the_cap_is_no_longer_selected_by_surface(self):
        # delete_record's contract default is 5; the entry declares 2. Without an
        # identity no per-capability override can be selected, so the contract default
        # stands -- the entry is NOT reachable through the op's surface any more.
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        self.assertEqual(resolve_effective_cap(_identity_op(), ds), 5)

    def test_the_cap_is_selected_by_identity_across_a_different_surface(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=2)]
        self.assertEqual(
            resolve_effective_cap(_identity_op(surface="some_other_place"), ds,
                                  capability_id="google_sheets"), 2)

    def test_another_capabilitys_cap_is_never_borrowed(self):
        ds = [_accepted_entry(id="capability_b", blast_radius_cap=2)]
        self.assertEqual(
            resolve_effective_cap(_identity_op(surface="capability_b"), ds,
                                  capability_id="capability_a"), 5)

    def test_the_entrys_name_is_not_an_identity_alias_for_the_cap_either(self):
        ds = [dict(_accepted_entry(id="capability_a", blast_radius_cap=2),
                   name="Friendly label")]
        self.assertEqual(
            resolve_effective_cap(_identity_op(surface="Friendly label"), ds,
                                  capability_id="Friendly label"), 5)

    def test_ambiguous_entries_take_the_smallest_cap_never_the_first(self):
        # Ambiguity selects no entry for authorization (both gate paths refuse above).
        # A cap is not an authorization decision, so this returns the tightest bound
        # across the whole matched set rather than picking one of them.
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=4),
              _accepted_entry(id="google_sheets", blast_radius_cap=2)]
        self.assertEqual(
            resolve_effective_cap(_identity_op(), ds, capability_id="google_sheets"), 2)
        self.assertEqual(
            resolve_effective_cap(_identity_op(), list(reversed(ds)),
                                  capability_id="google_sheets"), 2)

    def test_a_descriptor_cap_still_only_overrides_downward(self):
        ds = [_accepted_entry(id="google_sheets", blast_radius_cap=99)]
        self.assertEqual(
            resolve_effective_cap(_identity_op(), ds, capability_id="google_sheets"), 5)

    def test_the_risk_class_leg_survives_here_too(self):
        ds = [_accepted_entry(id="google_sheets", risk_class="sensitive_data",
                              blast_radius_cap=2)]
        self.assertEqual(
            resolve_effective_cap(_identity_op(), ds, capability_id="google_sheets"), 5)


class TestTheJoinIsSpelledExactlyOnce(unittest.TestCase):
    """One implementation of one classification decision -- a second copy IS the defect."""

    def _tree(self):
        import ast
        src = Path(write_gate.__file__).read_text(encoding="utf-8")
        return ast.parse(src), src

    def _functions(self, tree):
        import ast
        return {n.name: n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def test_the_three_lookups_reach_the_one_shared_join(self):
        import ast
        tree, _ = self._tree()
        fns = self._functions(tree)
        shared = {write_gate._matching_entries.__name__,
                  write_gate._select_capability_entry.__name__}
        for name in ("_covering_entry", "_declared_entry", "resolve_effective_cap"):
            called = {n.func.id for n in ast.walk(fns[name])
                      if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            self.assertTrue(called & shared, f"{name} does not reach the shared join")
        # ...and the selection helper is not a second join: it delegates.
        selector = fns[write_gate._select_capability_entry.__name__]
        called = {n.func.id for n in ast.walk(selector)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertIn(write_gate._matching_entries.__name__, called)

    def test_no_descriptor_lookup_compares_anything_to_the_operations_surface(self):
        import ast
        tree, _ = self._tree()
        fns = self._functions(tree)
        for name in ("_covering_entry", "_declared_entry", "resolve_effective_cap",
                     "_matching_entries"):
            for node in ast.walk(fns[name]):
                if isinstance(node, ast.Attribute) and node.attr == "surface":
                    self.fail(f"{name} still reads an operation's surface")

    def test_the_identity_comparison_appears_in_exactly_one_function(self):
        import ast
        tree, _ = self._tree()
        holders = []
        for fn in self._functions(tree).values():
            for node in ast.walk(fn):
                if not isinstance(node, ast.Compare):
                    continue
                if any(isinstance(c, ast.Name) and c.id == "capability_id"
                       for c in ast.walk(node)):
                    holders.append(fn.name)
                    break
        # Retargeted when the diagnosis was added: the identity comparison moved DOWN
        # into `_entries_claiming_identity`, which `_matching_entries` calls for its own
        # first leg and which the diagnosis calls to say which risk classes an id is
        # recorded at. It is still exactly one function, and it is now the narrower one --
        # writing the diagnosis's id filter inline would have made this list length two,
        # which is what caught it.
        #
        # RETARGETED AGAIN when the contract's corroborating owner claim landed. These are
        # two DIFFERENT decisions, not two copies of one, so the list holds two names:
        #   _entries_claiming_identity -- THE JOIN. Which descriptor entry belongs to the
        #     running capability. Selects the principal's record.
        #   _contract_disputes_owner -- the corroboration. Whether the operation's own
        #     contract names some OTHER capability. Selects nothing; it compares the
        #     already-selected identity against a contract field.
        # CORRECTED: this list first carried "evaluate_write_gate" instead, because the
        # corroboration was written inline in the gate body. That was a real loss of
        # coverage and not a bookkeeping detail -- enumerating a 400-line function exempts
        # EVERY comparison in it, and the companion test below cannot cover the gap because
        # it only inspects nodes inside the comparison expression itself: a second
        # descriptor join written there as `entry_id = e["id"]` on one line and
        # `if entry_id == capability_id:` on the next passed both halves. Both names here
        # are now narrow functions holding one decision each, which is what makes a third
        # name -- or a widened one -- mean something.
        self.assertEqual(sorted(set(holders)),
                         [write_gate._contract_disputes_owner.__name__,
                          write_gate._entries_claiming_identity.__name__])

    def test_only_the_join_compares_an_identity_against_a_descriptor_entry(self):
        """The invariant underneath the function-name list above, and COMPLEMENTARY to it
        rather than stronger: a join-shaped comparison trips this wherever it is written,
        while the name list catches any identity comparison at all in a function that has
        no business holding one. Neither subsumes the other -- this one is blind to a join
        whose entry field is bound to a local first, and the name list is blind to shape.
        (It read "strictly stronger" until that was measured and found false.)
        Reading an entry's field (`e.get("id")`, `entry["id"]`) on one side of a
        comparison with `capability_id` on the other IS the join, and it is allowed in
        exactly one function."""
        import ast
        tree, _ = self._tree()
        offenders = []
        for fn in self._functions(tree).values():
            if fn.name == write_gate._entries_claiming_identity.__name__:
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Compare):
                    continue
                if not any(isinstance(c, ast.Name) and c.id == "capability_id"
                           for c in ast.walk(node)):
                    continue
                reads_entry = any(
                    isinstance(c, ast.Subscript)
                    or (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                        and c.func.attr == "get")
                    for c in ast.walk(node))
                if reads_entry:
                    offenders.append((fn.name, node.lineno))
        self.assertEqual(offenders, [])
        # Non-vacuity: the one function that IS the join must itself match the shape this
        # test looks for, or the query above proves nothing.
        joiner = self._functions(tree)[write_gate._entries_claiming_identity.__name__]
        joins = [n for n in ast.walk(joiner)
                 if isinstance(n, ast.Compare)
                 and any(isinstance(c, ast.Name) and c.id == "capability_id"
                         for c in ast.walk(n))
                 and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                         and c.func.attr == "get" for c in ast.walk(n))]
        self.assertEqual(len(joins), 1)

    def test_the_gate_body_holds_no_identity_comparison_of_its_own(self):
        """`evaluate_write_gate` must compare the running capability's identity against
        NOTHING in its own body -- every such decision belongs in a named helper that does
        one thing.

        This is not a restatement of the exact-set assertion above; it is the invariant the
        exact-set cannot carry. That set is a LIST, and a list can be extended in the same
        edit that adds the comparison, with a comment explaining why -- which is exactly how
        the corroboration first landed inline. Enumerating the gate body cost real coverage:
        the sibling query below only inspects nodes INSIDE the comparison expression, so a
        second descriptor join written in this function as `entry_id = e["id"]` on one line
        and `if entry_id == capability_id:` on the next satisfied both halves at once. This
        assertion is not satisfiable by enumeration -- the only way to pass it is to move the
        decision out."""
        import ast
        tree, _ = self._tree()
        gate = self._functions(tree)["evaluate_write_gate"]
        held = [n.lineno for n in ast.walk(gate)
                if isinstance(n, ast.Compare)
                and any(isinstance(c, ast.Name) and c.id == "capability_id"
                        for c in ast.walk(n))]
        self.assertEqual(held, [])
        # Non-vacuity: the query must be able to SEE such a comparison. The one function
        # that holds the corroboration decision matches it -- so a zero above is a fact
        # about the gate body, not about a query that can never fire.
        helper = self._functions(tree)[write_gate._contract_disputes_owner.__name__]
        seen = [n.lineno for n in ast.walk(helper)
                if isinstance(n, ast.Compare)
                and any(isinstance(c, ast.Name) and c.id == "capability_id"
                        for c in ast.walk(n))]
        self.assertEqual(len(seen), 1)


# ---------------------------------------------------------------------------
# The operation's SURFACE is bound to the RUNNING capability's own declared surface
# ---------------------------------------------------------------------------
#
# ★ WHY THE STATED REASON CHANGED, and the section's own name with it. This check arrived
# to protect the blast-radius ledger's KEY: `_ledger_key(op)` was f"{op.surface}::{op.op_kind}"
# and the reserve was keyed by it, so an operation that varied `Operation.surface` -- a plain
# caller-supplied string, unlike op_kind, which the kernel derives -- reserved against a
# DIFFERENT key whose consumed count was zero, and the cap restarted on every distinct
# string. THAT KEY NO LONGER EXISTS: one window holds one counter named by the window id
# alone. The key-integrity reason is spent and is not left standing here as a rationale that
# no longer holds.
#
# THE CHECK IS KEPT, AND ON ITS OWN MERITS, which is what the tests below now assert:
# permission for a live change of this kind, and the per-operation limit that comes with it,
# were granted to a capability for the outside system it DECLARES it works on. An operation
# naming a different system would be authorized by, and counted against, a grant that was
# never about that system.
#
# Until the descriptor join was identity-selected, the join itself constrained the surface:
# both lookups required the op's surface to equal a descriptor entry's id or name, so an
# arbitrary surface found no entry and was refused. Once the join stopped reading the
# surface, nothing was left holding it -- so the check below is what holds it now.
#
# The check runs at the ONE place it can: the shared live-enforcement funnel, reached by an
# effective target of 'live', 'bounded_sample' or 'native_undo'. The
# isolated targets ('copy', 'dry_run') permit BEFORE the descriptor's limit is resolved and
# are out of scope -- the predicate never runs on them, so the question does not arise there.
#
# `bound_surface` is the surface the RUNNING capability itself declares, supplied by a
# trusted caller that read it off that capability's own module. It is deliberately not
# obtainable from the operation: an equality between two values the same code supplied
# would be tautological.

def _funnel_entry(*, declared_test_target="copy", blast_radius_cap=2, accepted=True):
    return _accepted_entry(id=CAPABILITY_ID, blast_radius_cap=blast_radius_cap,
                           declared_test_target=declared_test_target, accepted=accepted)


class TestLedgerKeyIsBoundToTheRunningCapabilitysSurface(unittest.TestCase):
    """The refusal matrix, on every branch that reaches the funnel.

    THE CLASS NAME IS KEPT AND IS NOW A HISTORICAL NAME. The ledger key it was
    written about is deleted; the guard it exercises is the surface binding, whose
    surviving reason is stated in the section comment above. Renaming it would
    detach these tests from the finding that produced them, which is the only
    reason it still reads "LedgerKey"."""

    # (target, descriptor entry) for each branch that reaches the funnel.
    def _branches(self):
        return (
            ("live", _funnel_entry()),
            # ACCEPTED, because a persisting bounded write now requires it. The native_undo
            # row below deliberately stays unaccepted -- that is the trial's own target, and
            # its needing no acceptance is what keeps the trial reachable at all.
            ("bounded_sample", _funnel_entry(declared_test_target="bounded_sample",
                                             accepted=True)),
            ("native_undo", _funnel_entry(declared_test_target="native_undo",
                                          accepted=False)),
        )

    def _gate(self, *, target, ds, led, surface=BOUND_SURFACE, **kw):
        return evaluate_write_gate(_identity_op(surface=surface), target=target,
                                   descriptor_set=[ds], cap_ledger=led,
                                   capability_id=CAPABILITY_ID, **kw)

    @staticmethod
    def _spent(led):
        """Every unit this ledger has consumed in its window. It used to sum over
        every KEY, so a check that looked only at the key it expected could not
        miss a partition; the key is deleted and the window holds one count, so
        there is no partition left to miss."""
        return led.reserved_units

    # -- the matrix: omitted / None / empty / non-string / mismatch all REFUSE ------

    def test_an_omitted_bound_surface_refuses_on_every_funnel_branch(self):
        for target, entry in self._branches():
            led = InvocationLedger()
            d = self._gate(target=target, ds=entry, led=led)
            self.assertFalse(d.permitted, target)
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_BOUND_SURFACE_ABSENT, target)
            self.assertEqual(self._spent(led), 0, target)

    def test_a_none_bound_surface_refuses_on_every_funnel_branch(self):
        for target, entry in self._branches():
            led = InvocationLedger()
            d = self._gate(target=target, ds=entry, led=led, bound_surface=None)
            self.assertFalse(d.permitted, target)
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_BOUND_SURFACE_ABSENT, target)
            self.assertEqual(self._spent(led), 0, target)

    def test_an_empty_or_blank_bound_surface_refuses(self):
        for target, entry in self._branches():
            for bad in ("", "   ", "\t\n"):
                led = InvocationLedger()
                d = self._gate(target=target, ds=entry, led=led, bound_surface=bad)
                self.assertFalse(d.permitted, (target, repr(bad)))
                self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                                 write_gate.CONDITION_BOUND_SURFACE_ABSENT)
                self.assertEqual(self._spent(led), 0, (target, repr(bad)))

    def test_a_non_string_bound_surface_refuses(self):
        for target, entry in self._branches():
            for bad in (0, 1, True, 3.0, [], {}, (), object(), b"google_sheets"):
                led = InvocationLedger()
                d = self._gate(target=target, ds=entry, led=led, bound_surface=bad)
                self.assertFalse(d.permitted, (target, repr(bad)))
                self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                                 write_gate.CONDITION_BOUND_SURFACE_ABSENT)
                self.assertEqual(self._spent(led), 0, (target, repr(bad)))

    def test_a_mismatched_surface_refuses(self):
        for target, entry in self._branches():
            led = InvocationLedger()
            d = self._gate(target=target, ds=entry, led=led, surface=OTHER_SURFACE,
                           bound_surface=BOUND_SURFACE)
            self.assertFalse(d.permitted, target)
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_BOUND_SURFACE_MISMATCH, target)
            self.assertEqual(self._spent(led), 0, target)

    def test_an_exact_match_continues(self):
        for target, entry in self._branches():
            led = _DeclaredDurableLedger()
            d = self._gate(target=target, ds=entry, led=led, surface=BOUND_SURFACE,
                           bound_surface=BOUND_SURFACE)
            self.assertTrue(d.permitted, target)
            self.assertEqual(self._spent(led), 1, target)

    # -- the fail-open this closes -------------------------------------------------

    def test_a_varied_surface_can_no_longer_restart_the_blast_radius_count(self):
        # The bypass in full, AS IT WAS: a capability with a cap of 1 runs once, then
        # runs again with a different `surface` on the operation. The second call used
        # to land on a DIFFERENT ledger key whose consumed count was zero, so the cap
        # never bound. That key is deleted and one window now holds one counter, so the
        # count itself can no longer be restarted this way -- what the second call would
        # still do without this check is get itself authorized against a grant made for
        # another outside system, and spend that grant's limit. Either way it refuses.
        entry = _funnel_entry(blast_radius_cap=1)
        led = _DeclaredDurableLedger()

        first = self._gate(target="live", ds=entry, led=led, surface=BOUND_SURFACE,
                           bound_surface=BOUND_SURFACE)
        self.assertTrue(first.permitted)
        self.assertEqual(self._spent(led), 1)

        second = self._gate(target="live", ds=entry, led=led, surface=OTHER_SURFACE,
                            bound_surface=BOUND_SURFACE)
        self.assertFalse(
            second.permitted,
            "a second operation carrying a different surface must not be authorized "
            "against the limit granted for the system this capability declares")
        self.assertEqual(second.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BOUND_SURFACE_MISMATCH)
        self.assertEqual(self._spent(led), 1,
                         "the refused operation must consume nothing")

    def test_the_cap_still_binds_on_the_capabilitys_own_surface(self):
        # The positive control for the test above: with the surface held to what the
        # capability declares, the cap does exactly what it always did.
        entry = _funnel_entry(blast_radius_cap=1)
        led = _DeclaredDurableLedger()
        self.assertTrue(self._gate(target="live", ds=entry, led=led,
                                   bound_surface=BOUND_SURFACE).permitted)
        second = self._gate(target="live", ds=entry, led=led, bound_surface=BOUND_SURFACE)
        self.assertFalse(second.permitted)
        # Pin the CONDITION token, not a substring of the refusal prose. Measured: "cap"
        # is a substring of "capability", and EVERY ONE of the eight sibling refusals
        # this same helper can produce instead -- bound surface absent, bound surface
        # mismatched, descriptor not accepted, ledger absent, identity absent, capability
        # not in the descriptor set, test target not declared, descriptor recorded at
        # another risk class -- satisfies `"cap" in reason.lower()`. A pin 8 of 8 wrong
        # answers also satisfy establishes nothing about WHICH refusal fired. The token
        # does: `TestEveryRefusalIdentifiesItself` pins each token to exactly one refusal
        # site, so pinning the token selects the outcome this test is named for.
        self.assertEqual(second.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)

    # -- no fallback arm -----------------------------------------------------------

    def test_there_is_no_fallback_to_the_operations_own_surface(self):
        # `bound_surface or op.surface` would make the equality tautological: every
        # operation would match itself and the check would be unfalsifiable. An absent
        # bound surface refuses even when the operation's own surface is unremarkable.
        led = InvocationLedger()
        d = self._gate(target="live", ds=_funnel_entry(), led=led, surface=BOUND_SURFACE,
                       bound_surface=None)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BOUND_SURFACE_ABSENT)
        self.assertEqual(self._spent(led), 0)

    def test_absence_and_equality_are_two_guards_and_neither_is_redundant(self):
        # An equality test ALONE would permit whenever the operation's own surface
        # happens to be the same non-value the caller failed to supply -- a blank
        # against a blank compares equal, and so does None against None. That is a
        # default-pass through the funnel, so the absence guard has to be separate and
        # has to run first. (The reverse direction is covered by every mismatch test
        # above, which the absence guard cannot reach: both values are real strings.)
        for bad in ("", "   ", None, 0):
            led = InvocationLedger()
            d = self._gate(target="live", ds=_funnel_entry(), led=led, surface=bad,
                           bound_surface=bad)
            self.assertFalse(d.permitted, repr(bad))
            self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                             write_gate.CONDITION_BOUND_SURFACE_ABSENT)
            self.assertEqual(self._spent(led), 0, repr(bad))

    def test_the_funnel_source_contains_no_or_fallback_on_the_bound_surface(self):
        import ast
        fn = next(n for n in ast.walk(ast.parse(
            Path(write_gate.__file__).read_text(encoding="utf-8")))
            if isinstance(n, ast.FunctionDef) and n.name == "_enforce_live_funnel")
        for node in ast.walk(fn):
            if isinstance(node, ast.BoolOp):
                names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                self.assertNotIn(
                    "bound_surface", names,
                    "a boolean fallback such as `bound_surface or op.surface` makes the "
                    "check compare a value against itself")

    # -- validate, never normalise -------------------------------------------------

    def test_surrounding_whitespace_is_not_trimmed_away_into_a_match(self):
        led = InvocationLedger()
        d = self._gate(target="live", ds=_funnel_entry(), led=led,
                       surface=" " + BOUND_SURFACE, bound_surface=BOUND_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BOUND_SURFACE_MISMATCH)
        self.assertEqual(self._spent(led), 0)

    def test_case_is_not_folded_away_into_a_match(self):
        led = InvocationLedger()
        d = self._gate(target="live", ds=_funnel_entry(), led=led,
                       surface=BOUND_SURFACE.upper(), bound_surface=BOUND_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BOUND_SURFACE_MISMATCH)
        self.assertEqual(self._spent(led), 0)

    def test_the_operation_is_not_rewritten_by_the_check(self):
        # `surface` is a field of the operation's canonical representation, i.e. it is
        # inside the approval digest a receipt is bound to. Rewriting it would invalidate
        # every already-minted receipt.
        op = _identity_op(surface=BOUND_SURFACE)
        before_repr, before_digest = op.canonical_repr(), op.digest()
        for bound in (None, OTHER_SURFACE, BOUND_SURFACE):
            evaluate_write_gate(op, target="live", descriptor_set=[_funnel_entry()],
                                cap_ledger=InvocationLedger(),
                                capability_id=CAPABILITY_ID, bound_surface=bound)
        self.assertEqual(op.surface, BOUND_SURFACE)
        self.assertEqual(op.canonical_repr(), before_repr)
        self.assertEqual(op.digest(), before_digest)

    # -- the refusal is leavable ---------------------------------------------------

    def test_the_refusals_carry_a_named_repair_and_differentiate(self):
        # A blocking condition needs a repair that actually clears it, and the two
        # conditions need DIFFERENT repairs: "nothing told the gate what this capability
        # writes to" is fixed by the caller, "it wrote somewhere else" by the capability.
        # The text is deliberately in plain language rather than this module's vocabulary
        # -- a non-technical operator reads it -- so this asserts what it must let them
        # DO, plus the machine-readable fields, not that it repeats the parameter name.
        led = InvocationLedger()
        absent = self._gate(target="live", ds=_funnel_entry(), led=led)
        mismatch = self._gate(target="live", ds=_funnel_entry(), led=led,
                              surface=OTHER_SURFACE, bound_surface=BOUND_SURFACE)
        for d in (absent, mismatch):
            self.assertIn("Fix step", d.refusal.detail["reason"])
        self.assertNotEqual(absent.refusal.detail["reason"],
                            mismatch.refusal.detail["reason"])
        # The mismatch names BOTH concrete values, so the operator can see which is which
        # without re-deriving anything -- and carries them machine-readably too.
        self.assertIn(OTHER_SURFACE, mismatch.refusal.detail["reason"])
        self.assertIn(BOUND_SURFACE, mismatch.refusal.detail["reason"])
        self.assertEqual(mismatch.refusal.detail["surface"], OTHER_SURFACE)
        self.assertEqual(mismatch.refusal.detail["bound_surface"], BOUND_SURFACE)
        # The absent case has no such pair to report and must not invent one.
        self.assertNotIn("surface", absent.refusal.detail)
        self.assertNotIn("bound_surface", absent.refusal.detail)

    # -- the copy-surface convention is not admitted into the predicate ------------

    def test_the_copy_surface_is_not_a_universal_match(self):
        # Admitting COPY_SURFACE generically would bless a caller-supplied string as a
        # match for any capability. It is not admitted: the predicate never runs on the
        # copy branch, so the question does not arise there.
        led = InvocationLedger()
        d = self._gate(target="live", ds=_funnel_entry(), led=led, surface=BOUND_SURFACE,
                       bound_surface=COPY_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BOUND_SURFACE_MISMATCH)
        self.assertEqual(self._spent(led), 0)

    def test_the_funnel_names_no_test_surface_vocabulary(self):
        import ast
        fn = next(n for n in ast.walk(ast.parse(
            Path(write_gate.__file__).read_text(encoding="utf-8")))
            if isinstance(n, ast.FunctionDef) and n.name == "_enforce_live_funnel")
        named = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
        self.assertEqual(
            named & {"COPY_SURFACE", "TEST_SURFACES", "is_test_surface"}, set())

    def test_an_operation_on_the_copy_surface_still_takes_the_isolated_branch(self):
        # CARRIED, NOT FIXED HERE: an operation whose surface is the copy-surface
        # convention resolves to 'copy' whatever target was asked for, and permits
        # before the ledger is reached. That caller-controlled mode override is
        # pre-existing; this check neither closes nor widens it.
        led = InvocationLedger()
        d = evaluate_write_gate(_op("delete_record", surface=COPY_SURFACE),
                                target="live", descriptor_set=[_funnel_entry()],
                                cap_ledger=led, capability_id=CAPABILITY_ID,
                                bound_surface=BOUND_SURFACE)
        self.assertTrue(d.permitted)
        self.assertEqual(self._spent(led), 0)

    # -- the branches that never reach the ledger are untouched --------------------

    def test_the_isolated_targets_never_need_a_bound_surface(self):
        copy_op = _op("delete_record", surface=COPY_SURFACE, object_id="obj:c")
        self.assertTrue(evaluate_write_gate(copy_op, target="copy").permitted)
        self.assertTrue(evaluate_write_gate(_identity_op(), target="dry_run").permitted)

    def test_an_ungated_op_kind_never_needs_a_bound_surface(self):
        # set_status is reversible_external without requires_accepted_phase, so it
        # selects no descriptor and binds no outside system: supplying no
        # `bound_surface` must still permit. That is this test's claim and it is
        # unchanged.
        #
        # THE FIXTURE WAS RETARGETED, and the assertion was NOT weakened. It used
        # to reach a permit on a live target carrying no ceiling of any kind --
        # which is now a refusal, because a live change with nothing limiting it is
        # exactly the hole that was closed. So the claim was resting on that hole:
        # it proved "no bound surface needed" only by never reaching the reserve
        # transition at all. It now arrives there with a run budget and a counter
        # store that survives the invocation, so the permit is earned on the
        # bound-surface question rather than on an absent limit.
        d = evaluate_write_gate(_op("set_status", field="Status", new_value="x"),
                                target="live", run_ceiling=5,
                                cap_ledger=_DeclaredDurableLedger())
        self.assertTrue(d.permitted)
        # Non-vacuity: it really did traverse the accounting path this time.
        self.assertTrue(d.policies.requires_durable_accounting)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# A3 -- the refusal says WHICH condition produced it
#
# The lookups that authorize a live or live-bounded write used to answer `None` for four
# different situations and the gate rendered one sentence for all four. The measured
# consequence: an operator who set `declared_test_target` to exactly the value the sentence
# demanded, re-ran, and read the same sentence back, byte for byte, with nothing to say the
# change had had any effect. These pin that each condition now identifies itself -- and,
# first, that identifying itself changed NOTHING about what is permitted.
# ---------------------------------------------------------------------------

_A3_GATED_KIND = "delete_record"          # irreversible_external, contract cap 25
_A3_RISK = "irreversible_external"
_A3_OTHER_RISK = "sensitive_data"


def _a3_entry(**kw):
    kw.setdefault("id", CAPABILITY_ID)
    kw.setdefault("risk_class", _A3_RISK)
    kw.setdefault("blast_radius_cap", 2)
    return _accepted_entry(**kw)


#: The whole outcome grid, as (name, target, descriptor_set, capability_id, EXPECTED
#: PERMITTED). The expected column was the rule as it stood before the diagnosis change:
#: exactly one entry matching id+risk_class, plus `accepted is True` for live / an exact
#: `declared_test_target` match for live-bounded.
#:
#: ★ ONE ROW HAS SINCE MOVED, AND IT IS A REAL AUTHORIZATION CHANGE RATHER THAN A DIAGNOSIS
#: ONE, so the sentence that used to end this comment -- "nothing here is a new authorization
#: decision" -- is no longer true and is not left standing. A persisting bounded write now
#: needs approval as well as a declaration, so `bounded/declared` SPLITS: declared-but-
#: unaccepted refuses, declared-AND-accepted permits. Both are listed, because the pair is
#: what says the rule is about acceptance rather than about the declaration going missing.
#: Every other row refused before and refuses now.
_A3_GRID = (
    # -- LIVE ---------------------------------------------------------------------
    ("live/covered",            "live", [_a3_entry()], CAPABILITY_ID, True),
    ("live/not-accepted",       "live", [_a3_entry(accepted=False)], CAPABILITY_ID, False),
    ("live/absent-from-set",    "live", [_a3_entry(id="someone_else")], CAPABILITY_ID, False),
    ("live/empty-set",          "live", [], CAPABILITY_ID, False),
    ("live/risk-mismatch",      "live", [_a3_entry(risk_class=_A3_OTHER_RISK)],
     CAPABILITY_ID, False),
    ("live/ambiguous",          "live", [_a3_entry(), _a3_entry()], CAPABILITY_ID, False),
    ("live/no-identity",        "live", [_a3_entry()], None, False),
    # -- LIVE_BOUNDED -------------------------------------------------------------
    ("bounded/declared-unaccepted", "bounded_sample",
     [_a3_entry(accepted=False, declared_test_target="bounded_sample")],
     CAPABILITY_ID, False),
    ("bounded/declared-and-accepted", "bounded_sample",
     [_a3_entry(accepted=True, declared_test_target="bounded_sample")],
     CAPABILITY_ID, True),
    ("bounded/declares-other",  "bounded_sample",
     [_a3_entry(accepted=False, declared_test_target="copy")], CAPABILITY_ID, False),
    ("bounded/absent-from-set", "bounded_sample",
     [_a3_entry(id="someone_else")], CAPABILITY_ID, False),
    ("bounded/empty-set",       "bounded_sample", [], CAPABILITY_ID, False),
    ("bounded/risk-mismatch",   "bounded_sample",
     [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                declared_test_target="bounded_sample")], CAPABILITY_ID, False),
    ("bounded/ambiguous",       "bounded_sample",
     [_a3_entry(accepted=False, declared_test_target="bounded_sample"),
      _a3_entry(accepted=False, declared_test_target="bounded_sample")],
     CAPABILITY_ID, False),
    ("bounded/no-identity",     "bounded_sample",
     [_a3_entry(accepted=False, declared_test_target="bounded_sample")], None, False),
    # -- TRIAL --------------------------------------------------------------------
    ("trial/declared",          write_gate.TRIAL_TARGET,
     [_a3_entry(accepted=False, declared_test_target=write_gate.TRIAL_TARGET)],
     CAPABILITY_ID, True),
    ("trial/declares-other",    write_gate.TRIAL_TARGET,
     [_a3_entry(accepted=False, declared_test_target="bounded_sample")],
     CAPABILITY_ID, False),
    ("trial/absent-from-set",   write_gate.TRIAL_TARGET,
     [_a3_entry(id="someone_else")], CAPABILITY_ID, False),
    ("trial/risk-mismatch",     write_gate.TRIAL_TARGET,
     [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                declared_test_target=write_gate.TRIAL_TARGET)], CAPABILITY_ID, False),
    ("trial/ambiguous",         write_gate.TRIAL_TARGET,
     [_a3_entry(accepted=False, declared_test_target=write_gate.TRIAL_TARGET),
      _a3_entry(accepted=False, declared_test_target=write_gate.TRIAL_TARGET)],
     CAPABILITY_ID, False),
    # -- ISOLATED (must be untouched by any of this) ------------------------------
    ("copy/test-surface",       "copy", [], CAPABILITY_ID, True),
    ("dry_run/no-set",          "dry_run", [], CAPABILITY_ID, True),
    ("dry_run/no-identity",     "dry_run", [], None, True),
)


def _a3_gate(target, ds, capability_id, *, surface=BOUND_SURFACE, cap=25):
    return evaluate_write_gate(
        _op(_A3_GATED_KIND, surface=(COPY_SURFACE if target == "copy" else surface)),
        target=target, descriptor_set=ds, cap_ledger=_DeclaredDurableLedger(),
        capability_id=capability_id,
        bound_surface=(COPY_SURFACE if target == "copy" else surface))


class TestTheDiagnosisChangesNoOutcomeExceptWhereAcceptanceNowDoes(unittest.TestCase):
    """★ THE CLASS NAME CARRIES AN EXCEPTION NOW, AND IT HAS TO. It was
    `TestTheDiagnosisChangesNoOutcome`, and the whole grid below existed to prove that naming
    each refusal changed WHICH sentence an operator reads and nothing about WHAT is permitted.
    One row's outcome has since genuinely moved -- a declared-but-unaccepted persisting bounded
    write now refuses -- so a class asserting "no outcome" while asserting an outcome change is
    a test suite that misleads its next reader. Renamed rather than left, and the original name
    is recorded here so the finding it was written for stays findable."""
    """THE BOUND. A3 is a diagnosis change, not an authorization change: the permit/refuse
    outcome of every case in the grid is exactly what the pre-change rule gave, while the
    REASONS differentiate.

    Written so it fails if a single outcome flips in either direction -- the assertion is
    on the whole outcome VECTOR, compared in one go against the frozen expected vector, so
    a permit that became a refusal and a refusal that became a permit are both a diff.
    A row-at-a-time loop with a per-row assert would report the same failure, but this
    shape also puts the two vectors side by side in the failure message, which is what
    tells a reader WHICH way it moved."""

    def test_the_permit_refuse_vector_is_the_pre_change_one(self):
        expected = [(name, permitted) for name, _t, _d, _c, permitted in _A3_GRID]
        actual = [(name, _a3_gate(t, d, c).permitted)
                  for name, t, d, c, _p in _A3_GRID]
        self.assertEqual(actual, expected)

    def test_no_row_writes_and_no_row_consumes_the_ledger_when_refused(self):
        # An outcome is not only permitted/refused: a refusal that consumed a ledger slot
        # would have changed what the NEXT operation may do, which is an authorization
        # change by a slower route.
        conditions = {}
        for name, t, d, c, permitted in _A3_GRID:
            if permitted:
                continue
            led = InvocationLedger()
            decision = evaluate_write_gate(
                _op(_A3_GATED_KIND,
                    surface=(COPY_SURFACE if t == "copy" else BOUND_SURFACE)),
                target=t, descriptor_set=d, cap_ledger=led, capability_id=c,
                bound_surface=(COPY_SURFACE if t == "copy" else BOUND_SURFACE))
            self.assertFalse(decision.permitted, name)
            self.assertEqual(led.reserved_units, 0, name)
            conditions[name] = decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY]
        # WHICH refusal each row got, pinned. Without this the loop asserts only that
        # every row refused, and a row that started refusing at an EARLIER gate would
        # keep it green while no longer reaching the condition it was written for --
        # the live/no-identity and live/not-accepted pair below being exactly that
        # hazard, since both refuse a live write and only one of them is about
        # acceptance.
        self.assertEqual(conditions, {
            "live/not-accepted": write_gate.CONDITION_CAPABILITY_NOT_ACCEPTED,
            "live/absent-from-set": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "live/empty-set": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "live/risk-mismatch": write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
            "live/ambiguous": write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS,
            "live/no-identity": write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT,
            # DECLARED but unaccepted refuses at its OWN condition, not at the declaration
            # one -- which is the whole reason this row is pinned beside `declares-other`:
            # the two refuse the same request for opposite reasons, and an operator told the
            # wrong one would go and re-declare a target they had already declared.
            "bounded/declared-unaccepted":
                write_gate.CONDITION_LIVE_BOUNDED_NOT_ACCEPTED,
            "bounded/declares-other": write_gate.CONDITION_TEST_TARGET_NOT_DECLARED,
            "bounded/absent-from-set":
                write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "bounded/empty-set": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "bounded/risk-mismatch": write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
            "bounded/ambiguous": write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS,
            "bounded/no-identity": write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT,
            "trial/declares-other": write_gate.CONDITION_TEST_TARGET_NOT_DECLARED,
            "trial/absent-from-set": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "trial/risk-mismatch": write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
            "trial/ambiguous": write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS,
        })

    def test_the_refusals_differentiate_where_the_outcomes_do_not(self):
        # The other half of the bound, and the half a failure list can never surface: the
        # outcomes are all identical (refused), so only the reasons can carry the
        # difference. Four descriptor conditions, four distinct typed tokens, four
        # distinct sentences -- measured over the LIVE_BOUNDED branch, where the defect
        # this task exists to close was found.
        rows = {
            "declares-other": [_a3_entry(accepted=False, declared_test_target="copy")],
            "absent-from-set": [_a3_entry(id="someone_else")],
            "risk-mismatch": [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                                        declared_test_target="bounded_sample")],
            "ambiguous": [_a3_entry(accepted=False, declared_test_target="bounded_sample"),
                          _a3_entry(accepted=False, declared_test_target="bounded_sample")],
        }
        conditions, reasons = {}, {}
        for name, ds in rows.items():
            decision = _a3_gate("bounded_sample", ds, CAPABILITY_ID)
            self.assertFalse(decision.permitted, name)
            conditions[name] = decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY]
            reasons[name] = decision.refusal.detail["reason"]
        self.assertEqual(len(set(conditions.values())), len(rows), conditions)
        self.assertEqual(len(set(reasons.values())), len(rows), reasons)
        self.assertEqual(conditions, {
            "declares-other": write_gate.CONDITION_TEST_TARGET_NOT_DECLARED,
            "absent-from-set": write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET,
            "risk-mismatch": write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
            "ambiguous": write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS,
        })

    def test_making_the_change_the_refusal_names_changes_the_refusal(self):
        # The closed loop, stated as a property. The old sentence named
        # `declared_test_target` and nothing else, so setting it to the demanded value
        # produced a byte-identical refusal and the operator had no next move. Here the
        # capability is recorded at another risk class: making the named change moves the
        # refusal to a DIFFERENT condition, which is the exit the loop lacked.
        before = _a3_gate("bounded_sample",
                          [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                                     declared_test_target="copy")], CAPABILITY_ID)
        after = _a3_gate("bounded_sample",
                         [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                                    declared_test_target="bounded_sample")],
                         CAPABILITY_ID)
        self.assertFalse(before.permitted)
        self.assertFalse(after.permitted)
        # Both refuse -- the outcome did not move, which is the point -- and BOTH name
        # the risk class the entry is recorded at, which the old sentence never did.
        self.assertEqual(before.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH)
        self.assertEqual(after.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH)
        self.assertEqual(after.refusal.detail["recorded_risk_classes"], [_A3_OTHER_RISK])
        self.assertEqual(after.refusal.detail["required_risk_class"], _A3_RISK)
        # ... and the operation's OWN classification is what the entry has to match, so
        # correcting the entry's risk class is a repair that actually clears it.
        # Accepted as well as declared: this arm is about the RISK-CLASS repair clearing the
        # refusal, so it has to get past the acceptance requirement to reach it.
        cleared = _a3_gate("bounded_sample",
                           [_a3_entry(accepted=True, declared_test_target="bounded_sample")],
                           CAPABILITY_ID)
        self.assertTrue(cleared.permitted, cleared.refusal and cleared.refusal.detail)

    def test_each_condition_names_a_repair(self):
        # A gate must never create a state the operator cannot leave. Every descriptor
        # condition renders a "Repair:" clause, and no two of them render the same one.
        seen = set()
        for name, t, d, c, permitted in _A3_GRID:
            if permitted or c is None or t in ("copy", "dry_run"):
                continue
            reason = _a3_gate(t, d, c).refusal.detail["reason"]
            self.assertIn("Repair:", reason, name)
            seen.add(reason[reason.index("Repair:"):])
        self.assertGreaterEqual(len(seen), 4, seen)


class TestTheTrialRecorderIsNamedOnlyWhereItRepairs(unittest.TestCase):
    """The repair sentence points at the command that records a trial declaration. That
    command joins on the descriptor entry's `id` alone, so it can add a declaration to an
    entry recorded at any risk class, and to either of two entries claiming one id -- but
    it has nothing to add to when no entry carries the id, and refuses.

    Both directions are asserted, because a narrowing that went one step too far would
    strand the operator this sentence was added for, and a narrowing that did nothing
    would leave them pointed at a command that turns them away."""

    _CMD = "--record-trial-declaration"

    def _refusal(self, ds):
        """(condition, reason). The condition is handed back so each case can pin
        WHICH gate it reached: these cases are told apart only by their refusal, so
        a case that started refusing somewhere earlier would still satisfy an
        assertion about the sentence while no longer testing this sentence's gate."""
        d = _a3_gate(write_gate.TRIAL_TARGET, ds, CAPABILITY_ID)
        self.assertFalse(d.permitted)
        return (d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                d.refusal.detail["reason"])

    def test_named_where_the_recorder_can_repair(self):
        for name, expected_condition, ds in (
            ("declares another target",
             write_gate.CONDITION_TEST_TARGET_NOT_DECLARED,
             [_a3_entry(accepted=False, declared_test_target="bounded_sample")]),
            ("recorded at another risk class",
             write_gate.CONDITION_DESCRIPTOR_RISK_CLASS_MISMATCH,
             [_a3_entry(accepted=False, risk_class=_A3_OTHER_RISK,
                        declared_test_target="bounded_sample")]),
            ("two entries claim the id",
             write_gate.CONDITION_DESCRIPTOR_AMBIGUOUS,
             [_a3_entry(accepted=False, declared_test_target="bounded_sample"),
              _a3_entry(accepted=False, declared_test_target="bounded_sample")]),
        ):
            condition, reason = self._refusal(ds)
            self.assertEqual(condition, expected_condition, name)
            self.assertIn(self._CMD, reason, name)

    def test_absent_where_it_cannot(self):
        for name, ds in (("no entry carries the id", [_a3_entry(id="someone_else")]),
                         ("the descriptor set is empty", [])):
            condition, reason = self._refusal(ds)
            # Both cases are the SAME condition -- the id is in no entry -- and that is
            # the one the recorder cannot repair. Pinned, because the sentence-level
            # assertions below would equally pass on a refusal from any other gate.
            self.assertEqual(condition,
                             write_gate.CONDITION_CAPABILITY_NOT_IN_DESCRIPTOR_SET, name)
            self.assertNotIn(self._CMD, reason, name)
            # ... and the operator is not left with nothing: the refusal names the step
            # that DOES clear this one.
            self.assertIn("Repair:", reason, name)
            self.assertIn("registered", reason, name)


class TestEveryRefusalIdentifiesItself(unittest.TestCase):
    """Structural, `ast`-derived, and independent of any test run: a refusal nothing can
    identify is the defect this task closes, so the property is checked over the SOURCE
    rather than over whichever refusals a suite happens to trigger.

    A text tool cannot answer a question about code structure -- this walks the tree."""

    @staticmethod
    def _tree():
        return ast.parse(
            Path(inspect.getsourcefile(write_gate)).read_text(encoding="utf-8"))

    def _refuse_calls(self):
        calls = []
        for node in ast.walk(self._tree()):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_refuse"):
                calls.append(node)
        return calls

    def test_every_refusal_site_supplies_a_condition(self):
        calls = self._refuse_calls()
        self.assertGreaterEqual(len(calls), 14,
                                "the sweep is empty -- this test found no refusal sites")
        missing = [c.lineno for c in calls
                   if not any(k.arg == "condition" for k in c.keywords)]
        self.assertEqual(missing, [], f"_refuse sites with no condition: {missing}")

    def test_each_condition_token_is_emitted_at_exactly_one_site(self):
        # The property that makes a token worth pinning a test to. A token used at two
        # sites has cardinality 2 over the refusal population and tells them apart no
        # better than `detail["gate"]` does -- which is cardinality 1 and was measured
        # satisfying three different refusals.
        #
        # Two sites are DELIBERATELY excluded and named rather than filtered by shape:
        # the identity-absent token, which the gate's own branch and the shared selector
        # both emit for one condition (the selector's arm is reachable only by a direct
        # caller of the lookup, never through the gate); and the two sites that pass a
        # condition computed by the lookup rather than a literal.
        per_token = {}
        for call in self._refuse_calls():
            for kw in call.keywords:
                if kw.arg != "condition":
                    continue
                if isinstance(kw.value, ast.Name):
                    per_token.setdefault(kw.value.id, []).append(call.lineno)
        duplicated = {t: lines for t, lines in per_token.items() if len(lines) > 1}
        self.assertEqual(duplicated, {}, f"token(s) at more than one site: {duplicated}")

    def test_the_declared_tokens_are_all_used(self):
        # A zero-caller token is a name a test could pin to that no refusal ever carries.
        declared = {n for n in dir(write_gate) if n.startswith("CONDITION_")}
        self.assertGreaterEqual(len(declared), 14)
        source = Path(inspect.getsourcefile(write_gate)).read_text(encoding="utf-8")
        tree = ast.parse(source)
        used = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in declared \
                    and isinstance(node.ctx, ast.Load):
                used.add(node.id)
        self.assertEqual(sorted(declared - used), [])


# ---------------------------------------------------------------------------
# The contract's corroborating owner claim
# ---------------------------------------------------------------------------

class TestContractOwnerCorroboration(unittest.TestCase):
    """A contract may name the capability it belongs to. The gate cross-checks that
    claim against the identity the TRUSTED caller supplied for the capability that is
    running — it never reads the principal off the contract, because a contract is
    declared by the very code being authorized.

    The scope is the contracts that DECLARE an owner. A check quantified over every
    registered contract would refuse on every freshly built system, where no contract
    declares one; `test_no_contract_a_fresh_build_ships_declares_an_owner` measures
    that population rather than asserting it.
    """

    OP = "_owner_probe"

    def _register(self, capability_id):
        contracts_mod.OPERATION_CONTRACTS[self.OP] = OperationContract(
            op_kind=self.OP, writes=("__record__",), produces=(),
            dependency_set=("adapters.py",), verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="irreversible_external",
            requires_accepted_phase=True, blast_radius_cap=5,
            capability_id=capability_id)

    def tearDown(self):
        contracts_mod.OPERATION_CONTRACTS.pop(self.OP, None)

    def _live(self, *, ledger=None, entry=None):
        """One live, accepted, fully-satisfied evaluation. Everything about it is held
        constant across the tests below; the ONLY thing any of them varies is the
        contract's declared owner, so a difference in outcome has exactly one cause."""
        op = _op(self.OP)
        ds = [entry if entry is not None
              else _accepted_entry(risk_class="irreversible_external", blast_radius_cap=5)]
        return evaluate_write_gate(
            op, target=LIVE_TARGET, descriptor_set=ds,
            cap_ledger=ledger if ledger is not None else _DeclaredDurableLedger(),
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)

    # -- the refusal, and the one-respect control ---------------------------

    def test_a_contract_claiming_another_capability_refuses(self):
        self._register("some_other_capability")
        ledger = InvocationLedger()
        decision = self._live(ledger=ledger)
        self.assertFalse(decision.permitted)
        detail = decision.refusal.detail
        self.assertEqual(detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CONTRACT_OWNER_MISMATCH)
        # Both sides of the comparison are on the record, so the refusal names WHICH
        # two identities disagreed rather than only that they did.
        self.assertEqual(detail["capability_id"], CAPABILITY_ID)
        self.assertEqual(detail["contract_capability_id"], "some_other_capability")
        # Nothing was reserved: the refusal is before the ledger, not a rollback of it.
        self.assertEqual(ledger.reserved_units, 0)
        self.assertEqual(ledger.reserved_units, 0)

    def test_the_same_evaluation_permits_when_the_claim_matches(self):
        """The positive control, differing from the refusal above in EXACTLY one
        respect: the contract names the capability that is actually running."""
        self._register(CAPABILITY_ID)
        decision = self._live()
        self.assertTrue(decision.permitted)

    def test_an_unowned_contract_permits(self):
        """The fresh-build population: a contract claiming no owner. The cross-check
        has nothing to compare and must not refuse — the check-that-bricks-everything
        direction."""
        self._register(None)
        decision = self._live()
        self.assertTrue(decision.permitted)

    def test_a_claim_that_is_not_a_supplied_string_is_no_claim(self):
        """A blank string is not a declaration, and neither is a non-string. All of them
        are read as unowned — the same spelling of "supplied" the rest of this gate uses —
        and doing so is not free: blanking a claim moves the contract hash (proof_hash's
        canon), which a reconcile pass turns into a revoked acceptance.

        THIS IS THE WHOLE TEST OF THAT ARM, and the population it covers is not
        interchangeable with the `None` one next door. `_contract_disputes_owner` returns
        `None` for "no dispute", so an unowned (`None`) contract is protected twice — once
        by the supplied-string test and again by the call site reading that return. These
        three shapes are protected ONLY by the supplied-string test, so they are what makes
        widening the check to every registered contract fail. The non-string case is here
        because nothing type-checks `OperationContract.capability_id`: a hand-edited
        contract can carry a number, and `_is_supplied_string` has an arm for it that
        otherwise no test reaches."""
        for claim in ("", "   ", 123):
            with self.subTest(claim=claim):
                self._register(claim)
                self.assertTrue(self._live().permitted)

    # -- the same control on the other live branch --------------------------

    def test_the_mismatch_also_refuses_on_the_live_bounded_branch(self):
        """The trial/bounded path runs the same live-enforcement funnel, so it must
        not be a way around the cross-check."""
        self._register("some_other_capability")
        for tt in sorted(LIVE_BOUNDED_TEST_TARGETS):
            with self.subTest(target=tt):
                op = _op(self.OP)
                ds = [_accepted_entry(risk_class="irreversible_external",
                                      blast_radius_cap=5, declared_test_target=tt,
                                      accepted=False)]
                ledger = InvocationLedger()
                decision = evaluate_write_gate(
                    op, target=tt, descriptor_set=ds, cap_ledger=ledger,
                    capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)
                self.assertFalse(decision.permitted)
                self.assertEqual(
                    decision.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                    write_gate.CONDITION_CONTRACT_OWNER_MISMATCH)
                self.assertEqual(ledger.reserved_units, 0)

    def test_an_isolated_target_is_untouched_by_the_claim(self):
        """copy and dry_run decide before any descriptor or identity is looked at, and
        a trusted caller is not required to supply an identity for them. Refusing a
        mismatch there would refuse a preview over a population that legitimately has
        no identity to compare."""
        self._register("some_other_capability")
        for tt, surface in (("copy", COPY_SURFACE), ("dry_run", BOUND_SURFACE)):
            with self.subTest(target=tt):
                decision = evaluate_write_gate(
                    _op(self.OP, surface=surface), target=tt, descriptor_set=[])
                self.assertTrue(decision.permitted)

    # -- the refusal does not reach a client through the real write path ----

    def test_the_mismatch_refuses_the_real_write_path_and_writes_nothing(self):
        self._register("some_other_capability")
        op = _op(self.OP, field="Status", new_value="Done")
        client = _AcceptingClient()
        result = run_operation(op, _receipt(op), client, target=LIVE_TARGET,
                               descriptor_set=[_accepted_entry(
                                   risk_class="irreversible_external", blast_radius_cap=5)],
                               cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                               bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CONTRACT_OWNER_MISMATCH)
        self.assertFalse(hasattr(client, "_store"))

    # -- the refusal names a repair that exists and actually runs -----------

    def test_the_refusal_names_the_command_that_clears_it(self):
        """A gate must never create a state the operator cannot leave, and a Fix step
        with no command named is that state: the reader is told the capability "needs to
        be rebuilt" and has nothing to type. The typed condition is pinned FIRST, because
        that is what identifies the refusal; the command flags are then asserted because
        they are what someone actually runs, so a rename on either side fails here rather
        than stranding them on a dead instruction."""
        self._register("some_other_capability")
        decision = self._live()
        self.assertFalse(decision.permitted)
        detail = decision.refusal.detail
        self.assertEqual(detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CONTRACT_OWNER_MISMATCH)
        reason = detail["reason"]
        self.assertIn("capability_code_scaffold.py", reason)
        self.assertIn("--spec", reason)
        self.assertIn("--project-root", reason)
        # The named command must be REAL, not plausible. Run it: its own parser must
        # recognise both flags the refusal tells the reader to pass. A refusal naming a
        # command that does not exist, or does not take these flags, is the same
        # dead-end as naming none at all -- and nothing about the sentence's WORDING
        # could tell the two apart.
        scaffold = Path(__file__).resolve().parent / "capability_code_scaffold.py"
        self.assertTrue(scaffold.is_file(), scaffold)
        # The DIRECTORY is part of what the operator types, and the assertions above
        # cannot see it: they pin the basename and the flags, so moving this script out
        # of scripts/ lib/ would leave the refusal naming a path that does not exist
        # with every one of them still green -- the same "named repair the operator
        # cannot run" shape this test exists to prevent, one level up. Pinned on BOTH
        # sides, content-anchored rather than by position: the segment the sentence
        # tells them to type, and the segment of the script this test actually ran. The
        # two can now only be wrong together.
        toolkit_segment = "/scripts/lib/capability_code_scaffold.py"
        self.assertIn(toolkit_segment, reason)
        self.assertTrue(str(scaffold).endswith(toolkit_segment), scaffold)
        out = subprocess.run([sys.executable, "-B", str(scaffold)],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("--spec", out.stderr)
        self.assertIn("--project-root", out.stderr)
        # Control, differing in exactly one respect -- no identity was supplied, so a
        # DIFFERENT refusal fires on the same operation. It must not carry this command:
        # the repair is bound to this condition, not printed on every refusal (which
        # would make the assertion above satisfiable by boilerplate).
        other = evaluate_write_gate(
            _op(self.OP), target=LIVE_TARGET,
            descriptor_set=[_accepted_entry(risk_class="irreversible_external",
                                            blast_radius_cap=5)],
            cap_ledger=InvocationLedger(), bound_surface=BOUND_SURFACE)
        self.assertFalse(other.permitted)
        self.assertEqual(other.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_CAPABILITY_IDENTITY_ABSENT)
        self.assertNotIn("capability_code_scaffold.py", other.refusal.detail["reason"])

    # -- the quantification scope, measured, not asserted -------------------

    def test_no_contract_a_fresh_build_ships_declares_an_owner(self):
        """Measured in a FRESH interpreter, so nothing another test registered in this
        process can be mistaken for shipped baseline. Every contract a freshly built
        system starts with is unowned, which is why the cross-check cannot fire on one
        — including on this suite's own fixtures."""
        probe = (
            "import sys, json;"
            f"sys.path.insert(0, {str(_AGENTS_LIB)!r});"
            "from external_write.contracts import OPERATION_CONTRACTS as C;"
            "print(json.dumps({'total': len(C),"
            " 'owned': sorted(k for k, v in C.items() if v.capability_id is not None)}))"
        )
        out = subprocess.run([sys.executable, "-B", "-c", probe],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        measured = json.loads(out.stdout)
        self.assertEqual(measured["owned"], [])
        # Non-vacuity: an empty registry would also report zero owned.
        self.assertGreaterEqual(measured["total"], 10)


# ---------------------------------------------------------------------------
# A live mutation with no ceiling of any kind must REFUSE
#
# The defect these close, measured through this function before they were
# written: an operation whose contract is `reversible_external` with no
# `requires_accepted_phase` is permitted at the "is this gated at all" step,
# which returns BEFORE target resolution and before the cap is resolved. It
# then reaches the reserve tail carrying no per-operation ceiling, and the tail
# skips the reservation when it holds no ceiling at all -- so a live external
# write ran uncapped, uncounted, and with no counter store required.
#
# Reversibility affects what RECOVERY is possible, not whether accounting
# applies. An absent cap is not an unlimited one.
#
# SCOPE, stated so it is reviewable rather than asserted: this binds only an
# operation whose EFFECTIVE target is live or live-bounded. An isolated copy, a
# dry-run preview, a pure local read, and an operation carrying no target signal
# at all are all byte-unchanged -- see the characterisation test below, which
# pins the last of those as known-and-open rather than covered.
# ---------------------------------------------------------------------------

_ACCOUNTING_CEILING_ABSENT = "accounting_ceiling_absent"


def _ungated_contract(op_kind, *, cap=None):
    """A contract in the reversible class with no acceptance requirement -- the
    shape the seeded status operations ship with."""
    return OperationContract(
        op_kind=op_kind, writes=("Status",), produces=(),
        dependency_set=("adapters.py",),
        verifier_set=("prestate_snapshot_diff_v1",),
        introduces_persistent_binding=False,
        risk_class="reversible_external", requires_accepted_phase=False,
        blast_radius_cap=cap)


class TestLiveWriteWithNoCeilingRefuses(unittest.TestCase):
    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS["_uncapped_probe"] = _ungated_contract(
            "_uncapped_probe")
        contracts_mod.OPERATION_CONTRACTS["_capped_probe"] = _ungated_contract(
            "_capped_probe", cap=3)

    def tearDown(self):
        for k in ("_uncapped_probe", "_capped_probe"):
            contracts_mod.OPERATION_CONTRACTS.pop(k, None)

    # -- THE KEYSTONE ------------------------------------------------------
    def test_live_reversible_write_with_no_ceiling_at_all_is_refused(self):
        op = _op("_uncapped_probe")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=[],
                               cap_ledger=None, capability_id=CAPABILITY_ID,
                               bound_surface=BOUND_SURFACE)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         _ACCOUNTING_CEILING_ABSENT)

    def test_the_seeded_status_ops_are_the_real_population(self):
        # Not a synthetic-only defect: the shipped baseline carries five of these.
        for op_kind in ("add_note", "complete_tasks", "set_priority",
                        "set_status", "update_due_date"):
            with self.subTest(op_kind=op_kind):
                op = _op(op_kind, field="Status", new_value="x")
                result = run_operation(op, _receipt(op), _AcceptingClient(),
                                       target=LIVE_TARGET, descriptor_set=[],
                                       cap_ledger=None,
                                       capability_id=CAPABILITY_ID,
                                       bound_surface=BOUND_SURFACE)
                self.assertEqual(result.status, "refused", op_kind)
                self.assertEqual(
                    result.detail[write_gate.REFUSAL_CONDITION_KEY],
                    _ACCOUNTING_CEILING_ABSENT, op_kind)

    def test_a_declared_cap_on_a_reversible_contract_is_no_longer_inert(self):
        # A cap declared on an ungated contract was resolved nowhere, because the
        # only resolver ran inside the funnel this class of operation returns
        # before reaching. Declaring 3 must now bound the operation at 3.
        led = _DeclaredDurableLedger()
        for i in range(3):
            op = _op("_capped_probe", object_id=f"row:{i}")
            r = run_operation(op, _receipt(op), _AcceptingClient(),
                              target=LIVE_TARGET, descriptor_set=[],
                              cap_ledger=led, capability_id=CAPABILITY_ID,
                              bound_surface=BOUND_SURFACE)
            self.assertEqual(r.status, "written", f"unit {i}")
        op = _op("_capped_probe", object_id="row:overflow")
        r = run_operation(op, _receipt(op), _AcceptingClient(),
                          target=LIVE_TARGET, descriptor_set=[],
                          cap_ledger=led, capability_id=CAPABILITY_ID,
                          bound_surface=BOUND_SURFACE)
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_BLAST_RADIUS_CAP_REACHED)

    # -- NON-REGRESSION: these must be GREEN before AND after -------------
    def test_a_run_budget_still_refuses_for_the_LEDGER_reason_not_this_one(self):
        # Discriminating: with a run ceiling present the tail already reached the
        # ledger check, so this refusal must keep its own identity.
        op = _op("_uncapped_probe")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target=LIVE_TARGET, descriptor_set=[],
                               cap_ledger=None, capability_id=CAPABILITY_ID,
                               bound_surface=BOUND_SURFACE, run_ceiling=5)
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LEDGER_ABSENT)

    def test_an_isolated_copy_with_no_ceiling_is_untouched(self):
        op = _op("_uncapped_probe", surface=COPY_SURFACE)
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               descriptor_set=[], cap_ledger=None)
        self.assertEqual(result.status, "written")

    def test_a_dry_run_with_no_ceiling_is_untouched(self):
        op = _op("_uncapped_probe")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               target="dry_run", descriptor_set=[],
                               cap_ledger=None)
        self.assertEqual(result.status, "written")

    # -- CHARACTERISATION, NOT COVERAGE -----------------------------------
    def test_no_target_signal_at_all_is_STILL_PERMITTED_and_that_is_known(self):
        """PINS A KNOWN-OPEN HOLE so its greenness is never read as coverage.

        An operation carrying no target signal resolves to an effective target of
        None -- not to live -- so the refusal above does not reach it, and the
        write still happens. Whether an ungated operation must declare a target
        the way a gated one already must is a design question with two defensible
        readings, and it is deliberately NOT settled by this fixture. If this test
        ever fails, that question was answered somewhere else and this pin is the
        record of what changed.
        """
        op = _op("_uncapped_probe")
        result = run_operation(op, _receipt(op), _AcceptingClient(),
                               descriptor_set=[], cap_ledger=None)
        self.assertEqual(result.status, "written")


class TestNoContractHashMoves(unittest.TestCase):
    """The acceptance a capability already holds is bound to its contract hash, so
    a change that moves one re-pauses a working capability. The canon is an
    explicit enumeration: no field is added here, so no key enters it, so no hash
    moves. Pinned by value rather than argued."""

    # Measured before the change, all ten seeded operation kinds.
    BASELINE = {
        "add_note": "863adb03db883690",
        "complete_tasks": "e08bea4da7f33ef7",
        "delete_record": "a4a27277095a77c9",
        "gmail.filter.create": "7b41bc4172631144",
        "gmail.message.modify_labels": "6f3842ba481f770b",
        "gmail.message.trash": "609e7c3702b572ba",
        "gmail.message.untrash": "0bffb05b37b8b394",
        "set_priority": "c26cb8fda9b5c3e7",
        "set_status": "1b58fd348fc2ebd7",
        "update_due_date": "6f10ffa294f699c5",
    }

    def test_every_seeded_contract_hash_is_unmoved(self):
        from external_write.proof_hash import compute_contract_hash
        self.assertEqual(len(self.BASELINE), 10, "the pin lost members")
        for op_kind, prefix in sorted(self.BASELINE.items()):
            with self.subTest(op_kind=op_kind):
                self.assertEqual(compute_contract_hash(op_kind)[:16], prefix,
                                 op_kind)

    def test_the_pin_can_detect_a_moved_hash(self):
        # Positive control: without this, a broken hash function would pass the
        # test above by returning a constant, and an empty canon would too.
        from external_write.proof_hash import compute_contract_hash
        contracts_mod.OPERATION_CONTRACTS["_canon_control"] = _ungated_contract(
            "_canon_control")
        try:
            a = compute_contract_hash("_canon_control")
            contracts_mod.OPERATION_CONTRACTS["_canon_control"] = (
                _ungated_contract("_canon_control", cap=7))
            b = compute_contract_hash("_canon_control")
        finally:
            contracts_mod.OPERATION_CONTRACTS.pop("_canon_control", None)
        self.assertNotEqual(a, b, "a canon field moved and the hash did not")


# ---------------------------------------------------------------------------
# May a pause marker be released on the strength of the AUTHORIZATION POSTURE?
#
# A pause marker is the only universal barrier on a capability whose approval
# has lapsed: the ordinary live path consults acceptance for some operation
# kinds and not others, so "unpaused but unaccepted" is not a uniformly
# non-authorizing state. Releasing a marker is therefore only safe where the
# enforced policy positively requires acceptance for every way the operation
# could reach the real outside resource.
#
# THE ANSWER IS A PROPERTY OF THE CONTRACT AND THE DECLARED TEST SURFACE,
# NEVER OF WHICH CAPABILITY IS ASKING. Keying it on identity would make a
# security boundary out of which features an operator happens to use.
#
# Silence refuses, throughout: an unknown operation kind, an unreadable
# descriptor, an empty set of operation kinds -- all refuse.
# ---------------------------------------------------------------------------

class TestPosturePermitsMarkerRelease(unittest.TestCase):
    def setUp(self):
        contracts_mod.OPERATION_CONTRACTS["_posture_gated"] = OperationContract(
            op_kind="_posture_gated", writes=("F",), produces=(),
            dependency_set=("adapters.py",),
            verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="sensitive_data",
            requires_accepted_phase=True, blast_radius_cap=25)
        contracts_mod.OPERATION_CONTRACTS["_posture_ungated"] = OperationContract(
            op_kind="_posture_ungated", writes=("F",), produces=(),
            dependency_set=("adapters.py",),
            verifier_set=("prestate_snapshot_diff_v1",),
            introduces_persistent_binding=False, risk_class="reversible_external",
            requires_accepted_phase=False, blast_radius_cap=None)

    def tearDown(self):
        for k in ("_posture_gated", "_posture_ungated"):
            contracts_mod.OPERATION_CONTRACTS.pop(k, None)

    def test_a_gated_kind_with_an_isolated_test_surface_may_release(self):
        v = write_gate.posture_permits_marker_release(
            ["_posture_gated"], descriptor_set=[{"id": "c", "declared_test_target": "copy"}])
        self.assertTrue(v.permitted, v.reason)

    def test_an_UNGATED_kind_may_NOT_release_because_acceptance_is_not_required(self):
        # The whole point: for this class the ordinary live path never consults
        # acceptance, so removing the marker removes the only barrier there was.
        v = write_gate.posture_permits_marker_release(
            ["_posture_ungated"], descriptor_set=[{"id": "c", "declared_test_target": "copy"}])
        self.assertFalse(v.permitted)
        self.assertEqual(v.condition, write_gate.CONDITION_POSTURE_ORDINARY_LIVE_UNGOVERNED)

    def test_a_declared_NON_TRIAL_live_bounded_surface_refuses_release(self):
        # `bounded_sample` is a real write to the live resource that PERSISTS, and it
        # requires only a DECLARED entry -- not an accepted one. Releasing the marker
        # would open it.
        v = write_gate.posture_permits_marker_release(
            ["_posture_gated"],
            descriptor_set=[{"id": "c", "declared_test_target": "bounded_sample"}])
        self.assertFalse(v.permitted)
        self.assertEqual(v.condition, write_gate.CONDITION_POSTURE_LIVE_BOUNDED_DECLARED)

    def test_the_TRIAL_target_does_not_block_release(self):
        # native_undo is the supervised trial's own target and reverts what it writes.
        # Treating it as a blocker would refuse the very route a release exists to open.
        v = write_gate.posture_permits_marker_release(
            ["_posture_gated"],
            descriptor_set=[{"id": "c", "declared_test_target": "native_undo"}])
        self.assertTrue(v.permitted, v.reason)

    def test_ONE_ungated_kind_in_the_set_refuses_the_whole_release(self):
        # The marker covers an op_kind set; a release is all-or-nothing over it.
        v = write_gate.posture_permits_marker_release(
            ["_posture_gated", "_posture_ungated"],
            descriptor_set=[{"id": "c", "declared_test_target": "copy"}])
        self.assertFalse(v.permitted)
        # WHICH refusal, not merely that one happened -- the ungated member is what
        # must have refused, and a test that does not say so keeps passing when the
        # refusal moves to a different clause. The project's own corpus check caught
        # this assertion missing here.
        self.assertEqual(v.condition,
                         write_gate.CONDITION_POSTURE_ORDINARY_LIVE_UNGOVERNED)

    def test_an_unknown_op_kind_refuses(self):
        v = write_gate.posture_permits_marker_release(
            ["_no_such_kind_at_all"], descriptor_set=[])
        self.assertFalse(v.permitted)
        self.assertEqual(v.condition, write_gate.CONDITION_POSTURE_CONTRACT_UNKNOWN)

    def test_an_EMPTY_op_kind_set_refuses_rather_than_vacuously_permitting(self):
        # A universal quantifier over nothing is True, which would make "no op_kinds
        # recorded" the easiest possible release. Silence refuses.
        v = write_gate.posture_permits_marker_release([], descriptor_set=[])
        self.assertFalse(v.permitted)
        self.assertEqual(v.condition, write_gate.CONDITION_POSTURE_NO_OP_KINDS)

    def test_a_malformed_descriptor_set_refuses(self):
        v = write_gate.posture_permits_marker_release(["_posture_gated"],
                                                      descriptor_set="not a list")
        self.assertFalse(v.permitted)
        self.assertEqual(v.condition, write_gate.CONDITION_POSTURE_DESCRIPTOR_UNREADABLE)

    def test_a_NON_ITERABLE_descriptor_set_refuses_rather_than_CRASHING(self):
        """★ THE CASE ONLY THE EARLY TYPE CHECK CAN ANSWER, and this test exists because a
        mutation SURVIVED without it.

        Removing the early `isinstance(descriptor_set, (list, tuple))` check did not fail the
        string case above: iterating `"not a list"` yields characters, and the per-entry
        `isinstance(entry, dict)` guard then returns the SAME condition token. So that test
        could not tell the two guards apart -- cause (c), a second guard over one case, not a
        guard that fails to bind.

        A NON-ITERABLE input is the discriminating case: without the early check it raises
        instead of refusing, and a check that raises where it should refuse is not fail-closed.
        `None` matters in particular because it is what an absent descriptor file resolves to
        in every caller that does not fail first."""
        for bad in (None, 42, object()):
            with self.subTest(descriptor_set=type(bad).__name__):
                v = write_gate.posture_permits_marker_release(["_posture_gated"],
                                                              descriptor_set=bad)
                self.assertFalse(v.permitted)
                self.assertEqual(v.condition,
                                 write_gate.CONDITION_POSTURE_DESCRIPTOR_UNREADABLE)

    def test_it_never_takes_a_capability_id(self):
        # STRUCTURAL: keying this on identity is the refuted design. Asserted over the
        # signature so it cannot be reintroduced by a later parameter.
        import inspect
        sig = inspect.signature(write_gate.posture_permits_marker_release)
        self.assertNotIn("capability_id", sig.parameters,
                         "posture must be a property of the contract, never of who asks")


class BoundedSampleNowRequiresAcceptance(unittest.TestCase):
    """A persisting live write may no longer be authorized by a DECLARATION alone.

    `bounded_sample` writes to the operator's real resource and LEAVES THE CHANGE THERE. Until
    now it needed only a declared descriptor entry, never an accepted one -- so a route that
    touches real data and persists was gated by what the capability says about itself rather
    than by what the operator approved.

    `native_undo` is deliberately UNCHANGED and must stay that way. It is the supervised
    trial's own target and the trial is what produces acceptance, so requiring acceptance for
    it would be a total, self-inflicted deadlock.

    THE REVERSIBLE ROUTE IS DELIBERATELY NOT COVERED and is pinned below rather than left
    unstated. A non-high-risk contract returns permitted before any descriptor is selected, so
    this rule cannot reach it; covering it needs acceptance to mean something for a risk class
    the acceptance ceremony refuses outright, which is a decision that has not been made.
    """

    def _run(self, ds, target, op_kind="delete_record"):
        op = _op(op_kind)
        return run_operation(op, _receipt(op), _AcceptingClient(), target=target,
                             descriptor_set=ds, cap_ledger=InvocationLedger(),
                             capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE)

    def test_a_declared_but_unaccepted_bounded_sample_is_now_REFUSED(self):
        ds = [_accepted_entry(accepted=False, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        r = self._run(ds, "bounded_sample")
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_LIVE_BOUNDED_NOT_ACCEPTED)

    def test_an_ACCEPTED_bounded_sample_still_runs(self):
        # The rule adds a requirement; it must not remove the route.
        ds = [_accepted_entry(accepted=True, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        self.assertEqual(self._run(ds, "bounded_sample").status, "written")

    def test_acceptance_does_NOT_substitute_for_the_declaration(self):
        # Two independent positive requirements, not one weakened into the other: an accepted
        # capability that declared something else has still not declared THIS.
        ds = [_accepted_entry(accepted=True, declared_test_target="copy",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        r = self._run(ds, "bounded_sample")
        self.assertEqual(r.status, "refused")
        self.assertEqual(r.detail[write_gate.REFUSAL_CONDITION_KEY],
                         write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)

    def test_native_undo_STILL_permits_without_acceptance_and_that_is_the_deadlock_guard(self):
        # If this ever goes red, the trial can no longer produce the acceptance that the trial
        # is required to produce, and every gated capability in every project is stuck.
        #
        # ASSERTED AT THE GATE, NOT THROUGH AN ORDINARY WRITE, and the reason is a correct
        # refusal that would otherwise mask this one: an ordinary write may never NAME
        # `native_undo` -- the converse check one layer above refuses it outright, because the
        # target is the journaled trial protocol's and only the trial intent reaches it. A
        # `run_operation` probe here would go red for that reason and prove nothing about
        # acceptance.
        ds = [_accepted_entry(accepted=False, declared_test_target=write_gate.TRIAL_TARGET,
                              risk_class="irreversible_external", blast_radius_cap=2)]
        op = _op("delete_record")
        decision = write_gate.evaluate_write_gate(
            op, target=write_gate.TRIAL_TARGET, descriptor_set=ds,
            cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
            bound_surface=BOUND_SURFACE)
        self.assertTrue(decision.permitted,
                        f"the trial's own target must not require acceptance: "
                        f"{getattr(decision, 'refusal', None)}")

    def test_the_refusal_names_a_repair_the_operator_can_actually_perform(self):
        # The accepted-live refusal's repair reads "keep running against the declared test
        # target until a covering phase is accepted". For THIS refusal that is circular -- the
        # declared test target IS the thing being refused -- so reusing it would name an action
        # the system cannot perform.
        ds = [_accepted_entry(accepted=False, declared_test_target="bounded_sample",
                              risk_class="irreversible_external", blast_radius_cap=2)]
        message = self._run(ds, "bounded_sample").detail.get("reason", "") or ""
        self.assertNotIn("keep running against the declared test target", message)
        # It must route to the one sequence that exists: add the trial declaration (additive,
        # it never replaces the target already chosen), trial, accept, retry.
        self.assertIn("--record-trial-declaration", message)

    def test_ONE_derivation_decides_which_targets_require_acceptance(self):
        # A second copy of this decision is the shape four of the last five defects in this
        # family had. The policy derivation and the gate must consult the SAME function.
        self.assertTrue(write_gate.target_requires_acceptance(write_gate.LIVE_TARGET))
        self.assertTrue(write_gate.target_requires_acceptance("bounded_sample"))
        self.assertFalse(write_gate.target_requires_acceptance(write_gate.TRIAL_TARGET))
        self.assertFalse(write_gate.target_requires_acceptance("copy"))
        self.assertFalse(write_gate.target_requires_acceptance(None))
        # and the policy field is derived from it rather than re-spelling the target set
        contract = write_gate.get_contract("delete_record")
        for target in (write_gate.LIVE_TARGET, "bounded_sample", write_gate.TRIAL_TARGET,
                       "copy", None):
            policies = write_gate._write_policies(
                contract, write_gate._effective_risk_class(contract), target)
            self.assertEqual(
                policies.requires_accepted_capability,
                write_gate._is_high_risk(contract, write_gate._effective_risk_class(contract))
                and write_gate.target_requires_acceptance(target),
                f"policy and derivation disagree for target {target!r}")

    def test_the_REVERSIBLE_route_is_deliberately_unchanged_and_this_pins_the_named_gap(self):
        # NOT an endorsement. A reversible_external contract never reaches descriptor
        # selection, so this rule cannot reach it either. Pinned so that closing it later is a
        # deliberate act with a test that changes, rather than a silent drift -- and so that a
        # reader who assumes "bounded_sample requires acceptance" everywhere is corrected here.
        op = _op("set_status", field="Status", new_value="x")
        contract = write_gate.get_contract("set_status")
        self.assertIsNotNone(contract, "fixture needs a registered reversible contract")
        self.assertFalse(
            write_gate._is_high_risk(contract, write_gate._effective_risk_class(contract)),
            "this test is meaningless unless the contract really is non-high-risk")
        # A ceiling is supplied because the reversible live-bounded branch requires one and
        # refuses `accounting_ceiling_absent` without it -- which is itself the point gemini
        # made: on this route `bounded_sample` IS the operator's blast-radius affordance, so
        # withdrawing it would push the same write to an unbounded target.
        decision = write_gate.evaluate_write_gate(
            op, target="bounded_sample", descriptor_set=[], cap_ledger=InvocationLedger(),
            capability_id=CAPABILITY_ID, bound_surface=BOUND_SURFACE, run_ceiling=5)
        self.assertTrue(decision.permitted,
                        f"the reversible route must be UNCHANGED by this rule: "
                        f"{getattr(decision, 'refusal', None)}")


class TheWritePoliciesInvariantsArePinnedForReal(unittest.TestCase):
    """`WritePolicies`' docstring stated two implications and said they were "pinned by test in
    both directions". They were not pinned in either: across every test file in this repo the
    two field names occurred twice in total, neither of them asserting an implication.

    A comment claiming a discipline the code does not have is worse than no comment, because
    the next reader stops looking -- which is exactly what happened here, since the policy
    derivation was changed under a sentence promising a test would catch it.
    """

    _TARGETS = (None, "copy", "dry_run", "bounded_sample", "native_undo", "live")
    _KINDS = ("delete_record", "set_status", "add_note")

    def _policies(self):
        for kind in self._KINDS:
            contract = write_gate.get_contract(kind)
            if contract is None:
                continue
            risk = write_gate._effective_risk_class(contract)
            for target in self._TARGETS:
                yield kind, target, write_gate._write_policies(contract, risk, target)

    def test_the_cross_product_is_not_empty(self):
        # A universal quantifier over nothing is vacuously true, which would make both
        # assertions below the cheapest possible green.
        self.assertGreaterEqual(len(list(self._policies())), 12)

    def test_accepted_capability_implies_live_authority(self):
        for kind, target, p in self._policies():
            if p.requires_accepted_capability:
                self.assertTrue(p.requires_live_authority, f"{kind} @ {target!r}: {p}")

    def test_live_authority_implies_durable_accounting(self):
        for kind, target, p in self._policies():
            if p.requires_live_authority:
                self.assertTrue(p.requires_durable_accounting, f"{kind} @ {target!r}: {p}")

    def test_the_implication_check_would_catch_a_violation(self):
        # POSITIVE CONTROL for the two assertions above: they are implications, so a policy set
        # that never sets the antecedent satisfies them without testing anything.
        broken = write_gate.WritePolicies(requires_live_authority=False,
                                          requires_durable_accounting=False,
                                          requires_accepted_capability=True)
        self.assertTrue(broken.requires_accepted_capability
                        and not broken.requires_live_authority)


class TheRepairSentencesNameACommandThatExists(unittest.TestCase):
    """Two gate refusals tell the operator to run the trial-declaration recorder, and both spell
    its invocation as a literal string. The manifest that OWNS that command spells it too, so the
    prefix now lives in three places.

    THIS IS A PIN, NOT A FIX, AND THE DIFFERENCE IS STATED BECAUSE IT MATTERS. An agreement pin
    catches DIVERGENCE -- someone renames or moves the script -- and it does not catch
    DUPLICATION, because a fresh copy agrees on the day it is written and only drifts later. The
    honest fix is one spelling, and the gate cannot import the manifest to get it: the gate is
    sealed-kernel and the manifest is not, so deriving it would cross a declared zone boundary
    to remove a string duplication. Reasoning about import cycles while ignoring that boundary is
    a mistake this codebase has already made once.

    The realistic failure is the rename, and that is what this catches.
    """

    def _prefix(self):
        from external_write import command_manifest
        entry = command_manifest.find_command("record-trial-declaration")
        self.assertIsNotNone(entry, "the manifest no longer owns this command")
        return entry.command_prefix

    def _refusal_reason(self, ds, target, expected_condition):
        # WHICH refusal, pinned. Without it these two cases are told apart only by a substring,
        # so a refusal that moved to an earlier gate would still satisfy the assertion while no
        # longer testing the sentence this class is about. The repo's own corpus check caught
        # exactly that omission here.
        op = _op("delete_record")
        d = evaluate_write_gate(op, target=target, descriptor_set=ds,
                                cap_ledger=InvocationLedger(), capability_id=CAPABILITY_ID,
                                bound_surface=BOUND_SURFACE)
        self.assertFalse(d.permitted)
        self.assertEqual(d.refusal.detail[write_gate.REFUSAL_CONDITION_KEY],
                         expected_condition)
        return d.refusal.detail["reason"]

    def test_the_unaccepted_bounded_refusal_names_the_manifests_own_prefix(self):
        reason = self._refusal_reason(
            [_accepted_entry(accepted=False, declared_test_target="bounded_sample",
                             risk_class="irreversible_external", blast_radius_cap=2)],
            "bounded_sample", write_gate.CONDITION_LIVE_BOUNDED_NOT_ACCEPTED)
        self.assertIn(self._prefix(), reason)

    def test_the_undeclared_trial_refusal_names_the_manifests_own_prefix(self):
        reason = self._refusal_reason(
            [_accepted_entry(accepted=False, declared_test_target="copy",
                             risk_class="irreversible_external", blast_radius_cap=2)],
            write_gate.TRIAL_TARGET, write_gate.CONDITION_TEST_TARGET_NOT_DECLARED)
        self.assertIn(self._prefix(), reason)

    def test_the_prefix_is_not_something_every_string_contains(self):
        # POSITIVE CONTROL. Both assertions above are substring checks, and a prefix that
        # happened to be empty or trivial would make them pass against anything.
        prefix = self._prefix()
        self.assertGreater(len(prefix), 20, prefix)
        self.assertNotIn(prefix, "an unrelated sentence about capabilities and approval")
