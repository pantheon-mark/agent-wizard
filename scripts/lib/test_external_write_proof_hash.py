import dataclasses
import sys
import unittest
from pathlib import Path

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write.proof_hash import (  # noqa: E402
    compute_implementation_hash,
    compute_contract_hash,
    ProofHashError,
    AcceptedWriteKey,
    is_accepted,
    ACCEPTED_WRITE_REGISTRY,
    SHA256_HEX_LEN,
)
import external_write.contracts as _contracts  # noqa: E402
from external_write.contracts import OperationContract  # noqa: E402

_LIB_DIR = _AGENTS_LIB / "external_write"


class TestProofHash(unittest.TestCase):
    def test_implementation_hash_is_deterministic_hex(self):
        h1 = compute_implementation_hash("set_status", lib_dir=_LIB_DIR)
        h2 = compute_implementation_hash("set_status", lib_dir=_LIB_DIR)
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), SHA256_HEX_LEN)
        int(h1, 16)  # hex

    def test_runtime_params_change_implementation_hash(self):
        base = compute_implementation_hash("set_status", lib_dir=_LIB_DIR)
        changed = compute_implementation_hash("set_status", lib_dir=_LIB_DIR,
                                              runtime_params={"dry_run": False})
        self.assertNotEqual(base, changed)

    def test_missing_dependency_file_fails_closed(self):
        empty = _LIB_DIR.parent  # a dir that does NOT contain adapters.py etc.
        with self.assertRaises(ProofHashError):
            compute_implementation_hash("set_status", lib_dir=empty)

    def test_unknown_op_kind_fails(self):
        with self.assertRaises(ProofHashError):
            compute_implementation_hash("nope", lib_dir=_LIB_DIR)

    def test_contract_hash_is_deterministic_hex(self):
        h1 = compute_contract_hash("set_status")
        h2 = compute_contract_hash("set_status")
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), SHA256_HEX_LEN)

    def test_distinct_ops_have_distinct_contract_hashes(self):
        self.assertNotEqual(compute_contract_hash("set_status"),
                            compute_contract_hash("update_due_date"))

    def test_accepted_registry_is_empty_by_default(self):
        self.assertEqual(ACCEPTED_WRITE_REGISTRY, ())

    def test_is_accepted_true_only_when_both_hashes_match(self):
        k = AcceptedWriteKey(implementation_hash="a" * SHA256_HEX_LEN,
                             contract_hash="b" * SHA256_HEX_LEN)
        self.assertTrue(is_accepted(k, [k]))
        other = AcceptedWriteKey(implementation_hash="a" * SHA256_HEX_LEN,
                                 contract_hash="c" * SHA256_HEX_LEN)
        self.assertFalse(is_accepted(k, [other]))
        self.assertFalse(is_accepted(k, []))


    def test_implementation_hash_changes_when_dependency_file_content_changes(self):
        import shutil
        import tempfile
        # Build a temp dir that mirrors _LIB_DIR so compute_implementation_hash
        # can resolve all dependency files for set_status.
        # The dependency_set is ("adapters.py", "broker.py", "operations.py", "verifiers.py");
        # compute_implementation_hash resolves them as lib_dir / fname.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Copy only the dependency files (and contracts.py / verification_modes.py
            # which are imported by the module but are not in the dependency_set —
            # they do not need to be present in the temp dir for the hash to resolve).
            dep_names = ("adapters.py", "broker.py", "operations.py", "verifiers.py")
            for fname in dep_names:
                shutil.copy2(_LIB_DIR / fname, tmp_path / fname)

            # --- stability leg: two calls on the same bytes must agree ---
            h1 = compute_implementation_hash("set_status", lib_dir=tmp_path)
            h2 = compute_implementation_hash("set_status", lib_dir=tmp_path)
            self.assertEqual(h1, h2, "hash must be deterministic across calls")
            self.assertEqual(len(h1), SHA256_HEX_LEN)

            # --- sensitivity leg: mutating ONE byte in a dependency file must
            #     produce a different hash ---
            target = tmp_path / "adapters.py"
            with target.open("ab") as f:
                f.write(b"\n# mutation-sentinel\n")
            h_mutated = compute_implementation_hash("set_status", lib_dir=tmp_path)
            self.assertNotEqual(
                h1,
                h_mutated,
                "hash must change when a dependency file's bytes change",
            )

    # -- B1-3: risk fields are hash-bound (D-B1-b) -------------------------

    def test_risk_class_downgrade_changes_contract_hash_and_invalidates_stale_proof(self):
        """D-B1-b: risk_class enters _contract_canon. A post-hoc downgrade of
        delete_record's risk_class must change compute_contract_hash's output, and a
        registry entry accepted under the OLD hash must be rejected by is_accepted
        once the contract has been downgraded (fail-safe: a stale accepted proof does
        not carry over a risk-class change)."""
        original = _contracts.OPERATION_CONTRACTS["delete_record"]
        pre_downgrade_key = AcceptedWriteKey(
            implementation_hash=compute_implementation_hash("delete_record", lib_dir=_LIB_DIR),
            contract_hash=compute_contract_hash("delete_record"),
        )
        downgraded = OperationContract(
            op_kind=original.op_kind, writes=original.writes, produces=original.produces,
            dependency_set=original.dependency_set, verifier_set=original.verifier_set,
            introduces_persistent_binding=original.introduces_persistent_binding,
            risk_class="reversible_external",  # the downgrade under test
            requires_accepted_phase=original.requires_accepted_phase,
            blast_radius_cap=original.blast_radius_cap,
        )
        try:
            _contracts.OPERATION_CONTRACTS["delete_record"] = downgraded
            post_downgrade_hash = compute_contract_hash("delete_record")
            self.assertNotEqual(pre_downgrade_key.contract_hash, post_downgrade_hash,
                                 "downgrading risk_class must change the contract hash")
            post_downgrade_key = AcceptedWriteKey(
                implementation_hash=compute_implementation_hash("delete_record", lib_dir=_LIB_DIR),
                contract_hash=post_downgrade_hash,
            )
            # The registry only holds the pre-downgrade key (as if accepted before the
            # downgrade). A fresh confirm() would recompute post_downgrade_key and find
            # no match -> the stale accepted proof is correctly rejected.
            self.assertFalse(is_accepted(post_downgrade_key, [pre_downgrade_key]))
        finally:
            _contracts.OPERATION_CONTRACTS["delete_record"] = original

    def test_requires_accepted_phase_change_alone_changes_contract_hash(self):
        original = _contracts.OPERATION_CONTRACTS["delete_record"]
        h_before = compute_contract_hash("delete_record")
        flipped = OperationContract(
            op_kind=original.op_kind, writes=original.writes, produces=original.produces,
            dependency_set=original.dependency_set, verifier_set=original.verifier_set,
            introduces_persistent_binding=original.introduces_persistent_binding,
            risk_class=original.risk_class,
            requires_accepted_phase=not original.requires_accepted_phase,
            blast_radius_cap=original.blast_radius_cap,
        )
        try:
            _contracts.OPERATION_CONTRACTS["delete_record"] = flipped
            h_after = compute_contract_hash("delete_record")
            self.assertNotEqual(h_before, h_after)
        finally:
            _contracts.OPERATION_CONTRACTS["delete_record"] = original

    def test_blast_radius_cap_change_alone_changes_contract_hash(self):
        original = _contracts.OPERATION_CONTRACTS["delete_record"]
        h_before = compute_contract_hash("delete_record")
        widened = OperationContract(
            op_kind=original.op_kind, writes=original.writes, produces=original.produces,
            dependency_set=original.dependency_set, verifier_set=original.verifier_set,
            introduces_persistent_binding=original.introduces_persistent_binding,
            risk_class=original.risk_class,
            requires_accepted_phase=original.requires_accepted_phase,
            blast_radius_cap=(original.blast_radius_cap or 0) + 100,
        )
        try:
            _contracts.OPERATION_CONTRACTS["delete_record"] = widened
            h_after = compute_contract_hash("delete_record")
            self.assertNotEqual(h_before, h_after)
        finally:
            _contracts.OPERATION_CONTRACTS["delete_record"] = original

    def test_existing_status_op_contract_hash_unaffected_by_delete_record_addition(self):
        """Non-breaking behavior: adding delete_record must not change set_status's own
        contract hash (each op_kind's canon is computed independently)."""
        # This is a regression guard, not a golden hash: it recomputes from the live
        # contract and only asserts internal self-consistency (deterministic + distinct
        # from delete_record), never a hand-written expected digest.
        h_status = compute_contract_hash("set_status")
        h_status_again = compute_contract_hash("set_status")
        self.assertEqual(h_status, h_status_again)
        self.assertNotEqual(h_status, compute_contract_hash("delete_record"))


class TestContractOwnerIsHashBound(unittest.TestCase):
    """The contract's corroborating owner claim (`capability_id`) enters the canon.

    A hash test that only asserts "the digest moved" establishes almost nothing —
    nearly any edit to a contract moves it. Every test here is therefore paired
    against a control that differs in exactly ONE respect:

      * rebuilding the contract with NOTHING changed must leave the digest EXACTLY
        equal (so a later "it moved" is attributable to the field, not to the
        rebuild), and
      * changing `read_only_scope` — a real field of the same dataclass that is
        deliberately NOT in the canon — must ALSO leave the digest exactly equal.

    That second one is the load-bearing assertion: it is what distinguishes "the
    canon enumerates its fields and this one was added to it" from "the canon
    hashes the whole object, so of course it moved."
    """

    OP = "delete_record"

    def setUp(self):
        self._original = _contracts.OPERATION_CONTRACTS[self.OP]

    def tearDown(self):
        _contracts.OPERATION_CONTRACTS[self.OP] = self._original

    def _hash_with(self, **overrides):
        """contract_hash for OP with the registered contract replaced by a copy
        carrying `overrides`. `dataclasses.replace` copies every other field
        verbatim, so nothing here re-spells the contract's own values."""
        _contracts.OPERATION_CONTRACTS[self.OP] = dataclasses.replace(
            self._original, **overrides)
        return compute_contract_hash(self.OP)

    def _impl_hash_with(self, **overrides):
        _contracts.OPERATION_CONTRACTS[self.OP] = dataclasses.replace(
            self._original, **overrides)
        return compute_implementation_hash(self.OP, lib_dir=_LIB_DIR)

    def test_the_shipped_contract_declares_no_owner(self):
        """The population the canon change lands on. Every contract this toolkit
        ships is unowned, so the digest of a freshly built system is computed over
        `capability_id: null` — a real value in the canon, not an absent key."""
        self.assertIsNone(self._original.capability_id)

    def test_rebuilding_the_contract_unchanged_leaves_the_hash_exactly_equal(self):
        """The control that makes every "it moved" below mean something."""
        base = compute_contract_hash(self.OP)
        self.assertEqual(base, self._hash_with())

    def test_a_field_outside_the_canon_leaves_the_hash_exactly_equal(self):
        """THE NEGATIVE. `read_only_scope` is a field of the same dataclass,
        set to a value it has never had, and the canon must not see it."""
        base = compute_contract_hash(self.OP)
        self.assertEqual(base, self._hash_with(read_only_scope="probe.readonly"))

    def test_declaring_an_owner_moves_the_contract_hash(self):
        base = compute_contract_hash(self.OP)
        self.assertNotEqual(base, self._hash_with(capability_id="cap_alpha"))

    def test_two_different_owners_hash_differently(self):
        """Not just "declared vs not": which capability is claimed is in the digest."""
        alpha = self._hash_with(capability_id="cap_alpha")
        beta = self._hash_with(capability_id="cap_beta")
        self.assertNotEqual(alpha, beta)

    def test_blanking_a_declared_owner_is_tamper_evident(self):
        """The gate treats a blank claim as no claim, so blanking one turns the
        cross-check off. That is exactly why the field is hash-bound: the three
        states must be three digests, or turning the check off would be free."""
        declared = self._hash_with(capability_id="cap_alpha")
        blanked = self._hash_with(capability_id="")
        undeclared = self._hash_with(capability_id=None)
        self.assertEqual(3, len({declared, blanked, undeclared}))

    def test_the_owner_claim_reaches_the_implementation_hash_too(self):
        """compute_implementation_hash folds the same canon in under its
        "contract" section, so both halves of the accepted-write key move —
        paired against the same non-canon control."""
        base = compute_implementation_hash(self.OP, lib_dir=_LIB_DIR)
        self.assertEqual(base, self._impl_hash_with(read_only_scope="probe.readonly"))
        self.assertNotEqual(base, self._impl_hash_with(capability_id="cap_alpha"))

    def test_a_proof_accepted_under_the_old_owner_no_longer_matches(self):
        """The point of binding it: a previously-accepted key does not carry over
        a change of declared owner."""
        accepted_under_alpha = AcceptedWriteKey(
            implementation_hash=self._impl_hash_with(capability_id="cap_alpha"),
            contract_hash=self._hash_with(capability_id="cap_alpha"),
        )
        registry = (accepted_under_alpha,)
        self.assertTrue(is_accepted(accepted_under_alpha, registry))
        now_beta = AcceptedWriteKey(
            implementation_hash=self._impl_hash_with(capability_id="cap_beta"),
            contract_hash=self._hash_with(capability_id="cap_beta"),
        )
        self.assertFalse(is_accepted(now_beta, registry))


if __name__ == "__main__":
    unittest.main()
