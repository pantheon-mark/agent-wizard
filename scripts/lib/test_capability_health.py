"""Tests for the emitted capability health-check module
(external_write.capability_health — F-55 C).

This is the deterministic, composite per-capability health signal an agent's
session-start orientation (T5) reads BEFORE inviting the operator into a
capability, so it can refuse to invite the operator into one that is broken
(import-broken or scanner-red) or paused/pending-migration — the remedy for
the estate finding that inviting the operator into an import-broken
capability was never caught by anything deterministic.

AST-FIRST, IMPORT-SECOND is the safety property under direct test: a
scanner-red capability (one referencing the raw kernel write primitive,
``run_operation``) must NEVER be imported by this checker, even though
importing it might otherwise "work" -- proven here by having the red fixture
write a side-effect marker file at module scope and asserting it is never
created.

ANTI-OVERFIT (v0.13.0 T7 lesson): every fixture in this file is written at
the REAL emitted relative path (``agents/capabilities/<id>_capability.py``)
inside a fresh temp project tree -- never a ``copytree`` of the dev tree,
which previously masked a real-emit-path bug. At least two distinct
capability_ids are exercised at that real path (see
``test_multiple_capabilities_enumerated_at_real_relpath``).

Uses stub/synthetic capability source only; no network, no real vendor SDK.
"""

import ast
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Single-home: import from wizard/agents/lib/external_write (canonical
# location) -- mirrors test_external_write_write_gate.py's own convention.
_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write import run_envelope  # noqa: E402
from external_write import lifecycle_state  # noqa: E402
from external_write import consent_narration  # noqa: E402

# Build-side owners of the four values capability_health.py duplicates by
# value (see TestPathConstantsAntiDrift below) -- both importable here
# because this test file, run from wizard/scripts/lib, can see both the
# agents/lib/external_write tree (inserted above) and the scripts/lib tree
# (its own directory, already on sys.path under ``python3 -m unittest``).
import capability_code_scaffold  # noqa: E402
import upgrade_reconcile  # noqa: E402


CAPABILITIES_DIR_REL = capability_health.CAPABILITIES_DIR_REL
DESCRIPTOR_SET_REL = capability_health.DESCRIPTOR_SET_REL
PAUSED_MECHANISMS_DIR_REL = capability_health.PAUSED_MECHANISMS_DIR_REL
MIGRATION_QUEUE_REL = capability_health.MIGRATION_QUEUE_REL
LEDGER_DIR_REL = capability_health.LEDGER_DIR_REL

_CLEAN_CAPABILITY_SOURCE = '''"""{display_name} -- trivial, gate-clean capability module (test fixture)."""

from typing import Any


def describe() -> str:
    return "{display_name} ready"


def propose_operations(facade: Any, batch_id: str):
    return []
'''

_RETIRED_SURFACE_SOURCE = '''"""{display_name} -- retired-surface capability (test fixture).

References the raw kernel write primitive directly -- the shape
external_write.scan's raw_run_operation_reference rule exists to catch. Also
writes a side-effect marker file at MODULE SCOPE so a test can prove this
module was never actually imported/executed by the health checker.
"""

from pathlib import Path

Path(r"{marker_path}").write_text("imported", encoding="utf-8")

from external_write.adapters import run_operation


def run():
    return run_operation
'''

_BROKEN_IMPORT_SOURCE = '''"""{display_name} -- static-clean but raises on import (test fixture)."""

raise ImportError("simulated broken dependency for {display_name}")
'''

_SPLIT_IDENTITY_CAPABILITY_SOURCE = '''"""{display_name} -- gate-clean capability whose descriptor id
differs from its module stem (F-61 estate-split fixture)."""

from typing import Any

SURFACE = "{surface}"


def describe() -> str:
    return "{display_name} ready"


def propose_operations(facade: Any, batch_id: str):
    return []
'''


class CapabilityHealthTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.project_root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _capabilities_dir(self) -> Path:
        d = self.project_root / CAPABILITIES_DIR_REL
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _write_capability(self, capability_id: str, source: str) -> Path:
        path = self._capabilities_dir() / f"{capability_id}_capability.py"
        path.write_text(source, encoding="utf-8")
        return path

    def _write_descriptor_set(self, entries):
        path = self.project_root / DESCRIPTOR_SET_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries), encoding="utf-8")

    def _write_pause_marker(self, capability_id: str):
        d = self.project_root / PAUSED_MECHANISMS_DIR_REL
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{capability_id}.pause").write_text("", encoding="utf-8")

    def _write_pending_migration(self, capability_id: str):
        path = self.project_root / MIGRATION_QUEUE_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps([{"mechanism_id": capability_id, "reason": "test fixture"}]),
            encoding="utf-8",
        )

    def _record_for(self, records, capability_id):
        matches = [r for r in records if r["capability_id"] == capability_id]
        self.assertEqual(
            len(matches), 1,
            f"expected exactly one record for {capability_id!r}, got {matches!r}",
        )
        return matches[0]


class TestCleanCapabilityGreen(CapabilityHealthTestBase):
    def test_clean_capability_green(self):
        self._write_capability(
            "clean_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Clean Cap"))

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "clean_cap")

        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertEqual(record["violations"], [])
        self.assertFalse(record["paused"])
        self.assertFalse(record["pending_migration"])
        self.assertEqual(record["health"], "green")


class TestScannerRedNotImported(CapabilityHealthTestBase):
    def test_scanner_red_capability_is_red_and_not_imported(self):
        marker_path = self.project_root / "side_effect_marker.txt"
        self._write_capability(
            "retired_cap",
            _RETIRED_SURFACE_SOURCE.format(
                display_name="Retired Cap", marker_path=str(marker_path)),
        )

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "retired_cap")

        self.assertEqual(record["health"], "red")
        self.assertFalse(record["scanner_clean"])
        self.assertFalse(record["importable"])
        self.assertTrue(
            any(v.startswith("raw_run_operation_reference:") for v in record["violations"]),
            f"expected a raw_run_operation_reference violation, got {record['violations']!r}",
        )
        # The decisive assertion: a scanner-red module must NEVER be
        # imported, so its module-scope side effect must never have run.
        self.assertFalse(
            marker_path.exists(),
            "checker imported a scanner-red capability module (side-effect marker was written)",
        )


class TestBrokenImportDoesNotCrash(CapabilityHealthTestBase):
    def test_broken_import_does_not_crash_checker(self):
        self._write_capability(
            "broken_cap",
            _BROKEN_IMPORT_SOURCE.format(display_name="Broken Cap"),
        )

        # Must not raise.
        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "broken_cap")

        self.assertTrue(record["scanner_clean"])
        self.assertEqual(record["violations"], [])
        self.assertFalse(record["importable"])
        self.assertEqual(record["health"], "red")


class TestPausedCapabilityRed(CapabilityHealthTestBase):
    def test_paused_capability_is_red(self):
        self._write_capability(
            "paused_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Paused Cap"))
        self._write_pause_marker("paused_cap")

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "paused_cap")

        # Otherwise-healthy on every OTHER axis -- paused alone must flip it red.
        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertTrue(record["paused"])
        self.assertFalse(record["pending_migration"])
        self.assertEqual(record["health"], "red")


class TestPendingMigrationCapabilityRed(CapabilityHealthTestBase):
    def test_pending_migration_capability_is_red(self):
        self._write_capability(
            "pending_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Pending Cap"))
        self._write_pending_migration("pending_cap")

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "pending_cap")

        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertFalse(record["paused"])
        self.assertTrue(record["pending_migration"])
        self.assertEqual(record["health"], "red")


class TestAcceptanceStaleCapabilityRed(CapabilityHealthTestBase):
    """(Task B2b-fix, Critical 2) health surfaces -- READ-ONLY -- a capability whose acceptance
    has gone stale (its code changed since it was approved), the same way it already surfaces
    paused/pending-migration. capability_health NEVER itself forces accepted:false -- it only
    reports the SAME verdict lifecycle_state.acceptance_hash_is_stale already computes."""

    def _accept(self, capability_id, phase_id="phase-1"):
        cap_path = self.project_root / CAPABILITIES_DIR_REL / f"{capability_id}_capability.py"
        module_hash = hashlib.sha256(cap_path.read_bytes()).hexdigest()
        from external_write.acceptance_ceremony import ACCEPTANCE_RECORD_SCHEMA
        from external_write.proof_hash import compute_implementation_hash

        log_path = self.project_root / "security" / "capability_acceptance_log.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": ACCEPTANCE_RECORD_SCHEMA, "capability_id": capability_id,
            "phase_id": phase_id, "risk_class": "irreversible_external",
            "op_kind": "delete_record", "copy_run_proof_ref": "proof.json",
            "operator_receipt_ref": "receipt.json", "contract_hash": "0" * 64,
            "implementation_hash": compute_implementation_hash("delete_record"),
            "capability_module_hash": module_hash,
            "operator_confirmation": "Yes, accept this capability for live use.",
            "receipt_accepted_at": "2026-01-01T00:00:00Z",
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def test_accepted_capability_with_current_hash_stays_green(self):
        self._write_capability(
            "accepted_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Accepted Cap"))
        self._write_descriptor_set(
            [{"id": "accepted_cap", "accepted": True, "phase_id": "phase-1"}])
        self._accept("accepted_cap")

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "accepted_cap")
        self.assertFalse(record["acceptance_stale"])
        self.assertEqual(record["health"], "green")

    def test_accepted_capability_edited_since_approval_is_red(self):
        cap_path = self._write_capability(
            "accepted_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Accepted Cap"))
        self._write_descriptor_set(
            [{"id": "accepted_cap", "accepted": True, "phase_id": "phase-1"}])
        self._accept("accepted_cap")

        # Rebuild: edit the capability's own code AFTER it was approved. Adapter/call shape and
        # scanner-cleanliness are both untouched -- only capability_module_hash catches this.
        cap_path.write_text(
            _CLEAN_CAPABILITY_SOURCE.format(display_name="Accepted Cap Rebuilt"),
            encoding="utf-8")

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "accepted_cap")

        # Otherwise-healthy on every OTHER axis -- acceptance staleness alone must flip it red.
        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertFalse(record["paused"])
        self.assertFalse(record["pending_migration"])
        self.assertTrue(record["acceptance_stale"])
        self.assertEqual(record["health"], "red")

    def test_health_check_never_writes_the_descriptor_set(self):
        # READ-ONLY, decisively: health never itself forces accepted:false.
        cap_path = self._write_capability(
            "accepted_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Accepted Cap"))
        self._write_descriptor_set(
            [{"id": "accepted_cap", "accepted": True, "phase_id": "phase-1"}])
        self._accept("accepted_cap")
        cap_path.write_text(
            _CLEAN_CAPABILITY_SOURCE.format(display_name="Accepted Cap Rebuilt"),
            encoding="utf-8")

        before = (self.project_root / DESCRIPTOR_SET_REL).read_bytes()
        capability_health.check_capabilities(self.project_root)
        after = (self.project_root / DESCRIPTOR_SET_REL).read_bytes()
        self.assertEqual(before, after, "capability_health must never write the descriptor set")


class TestDescriptorOnlyCapabilityWithNoSourceFile(CapabilityHealthTestBase):
    def test_descriptor_only_capability_with_no_source_file_is_red_not_crashed(self):
        # Declared in the descriptor set but never written to disk -- e.g.
        # removed after being declared, or declared ahead of code landing.
        self._write_descriptor_set([{"id": "ghost_cap", "name": "ghost_cap"}])

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "ghost_cap")

        self.assertFalse(record["importable"])
        self.assertFalse(record["scanner_clean"])
        self.assertEqual(record["health"], "red")


class TestDescriptorAliasResolvesToOwningModuleGreen(CapabilityHealthTestBase):
    """F-61 (Task A3) -- the estate split: a descriptor id ("inbox-labels")
    differs from its module stem ("inbox_management"). Before this fix, the
    same-named-file check found no ``inbox-labels_capability.py`` on disk and
    reported the capability RED, even though the module for it is healthy and
    importable under its own (different) name. The health check must resolve
    the descriptor row to its OWNING module via the identity index (surface-
    corroborated: the module's own declared SURFACE equals the descriptor id)
    before that check, and report GREEN."""

    def test_split_identity_capability_reports_green_not_false_red(self):
        self._write_capability(
            "inbox_management",
            _SPLIT_IDENTITY_CAPABILITY_SOURCE.format(
                display_name="Inbox Management", surface="inbox-labels"),
        )
        self._write_descriptor_set([{"id": "inbox-labels", "name": "inbox-labels"}])

        records = capability_health.check_capabilities(self.project_root)

        record = self._record_for(records, "inbox_management")
        self.assertEqual(record["health"], "green")
        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertFalse(record["paused"])
        self.assertFalse(record["pending_migration"])

        # The alias id must be resolved away, not ALSO reported as a separate
        # (false-red) row for the same underlying capability.
        self.assertNotIn("inbox-labels", {r["capability_id"] for r in records})


class TestSameIdDescriptorTwinIsIdentityConflict(CapabilityHealthTestBase):
    """Task 4 (F-2) -- a LITERAL same-id descriptor twin (two rows in
    ``capability_descriptors.json`` sharing the exact same ``id``, neither of them yet
    accepted) is a data-integrity problem the registry never enforced as a primary key,
    NOT normal ambiguity. This is a distinct trigger from ``TestIdentityTwin*`` above
    (which fires on two DIFFERENT ids that merely normalize to the same identity) -- here
    the ids are byte-identical strings. Surfaced as the SAME ``identity_conflict`` health
    value (never a plain RED, which would look like an ordinary broken capability, and
    never GREEN/pending, since a corrupted registry must never be silently treated as
    fine) so an agent's orientation prose declines to invite the operator into it, and so
    ``operator_acceptance``'s CLI (see test_external_write_operator_acceptance.py) can
    refuse to emit an accept command for a corrupted entry."""

    def test_two_unaccepted_same_id_entries_report_identity_conflict(self):
        self._write_descriptor_set([
            {"id": "dup_cap", "name": "dup_cap", "accepted": False, "phase_id": "phase-1"},
            {"id": "dup_cap", "name": "dup_cap", "accepted": False, "phase_id": "phase-2"},
        ])

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "dup_cap")

        self.assertEqual(record["health"], "identity_conflict")
        self.assertIsNotNone(record["operator_message"])

    def test_single_entry_for_an_id_is_never_flagged_identity_conflict(self):
        # Regression guard: an ordinary, un-duplicated descriptor-only entry must be
        # completely unaffected by this new check (stays the existing red treatment).
        self._write_descriptor_set([{"id": "solo_cap", "name": "solo_cap"}])

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "solo_cap")

        self.assertNotEqual(record["health"], "identity_conflict")

    def test_one_accepted_one_unaccepted_same_id_not_flagged_by_this_check(self):
        # The locked design's trigger is specifically ">1 UNACCEPTED entry sharing an
        # id" -- one accepted + one unaccepted sharing an id is a different (out-of-scope
        # here) oddity, not this check's concern.
        self._write_descriptor_set([
            {"id": "mixed_cap", "name": "mixed_cap", "accepted": True, "phase_id": "phase-1"},
            {"id": "mixed_cap", "name": "mixed_cap", "accepted": False, "phase_id": "phase-1"},
        ])

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "mixed_cap")

        self.assertNotEqual(record["health"], "identity_conflict")


class TestUncorroboratedOrphanDescriptorNotMasked(CapabilityHealthTestBase):
    """CRITICAL regression (coordinator review round 2): the same-cardinality guess that used
    to live in ``capability_identity._build_name_alias_map`` (resolve an unmatched id to the
    sole capability purely because it's the only one around) meant a genuinely-unrelated, stale
    descriptor entry with ZERO corroboration (not the module's own stem, not a declared
    SURFACE) was silently swallowed into the one real capability's row and VANISHED from the
    report entirely -- a real broken/orphaned descriptor entry masked as if it did not exist,
    the opposite of this module's whole purpose. Re-attribution must require CORROBORATED
    resolution only; an uncorroborated orphan must stay its OWN row and get the normal
    no-source-file -> RED treatment, never be folded away."""

    def test_uncorroborated_orphan_descriptor_stays_its_own_red_row(self):
        # Exactly ONE real capability + exactly ONE uncorroborated descriptor entry (the
        # precise cardinality shape the removed guess fired on: "only one capability exists,
        # so this stray must mean that one"). No OTHER descriptor entry is needed for
        # inbox_management itself to resolve GREEN -- it already has its own source file
        # directly on disk (see the union enumeration in the module docstring); this fixture
        # isolates the guess so a 2-unmatched-id fixture (already covered by an earlier,
        # narrower fix) can't accidentally mask this regression.
        self._write_capability(
            "inbox_management",
            _SPLIT_IDENTITY_CAPABILITY_SOURCE.format(
                display_name="Inbox Management", surface="inbox-labels"),
        )
        self._write_descriptor_set([
            {"id": "totally_unrelated_orphan", "name": "orphan"},    # zero corroboration
        ])

        records = capability_health.check_capabilities(self.project_root)
        ids = {r["capability_id"] for r in records}

        # The orphan must NOT vanish -- it must be its own row, reported RED.
        self.assertIn("totally_unrelated_orphan", ids)
        orphan = self._record_for(records, "totally_unrelated_orphan")
        self.assertEqual(orphan["health"], "red")
        self.assertFalse(orphan["importable"])
        self.assertFalse(orphan["scanner_clean"])

        # The genuinely-linked split capability must still resolve and report GREEN.
        healthy = self._record_for(records, "inbox_management")
        self.assertEqual(healthy["health"], "green")


class TestUnreadablePauseMarkerFailsClosedRed(CapabilityHealthTestBase):
    def test_unreadable_pause_marker_is_red_not_green(self):
        # (xvendor Fix B) An otherwise-clean+importable capability whose
        # pause-marker file EXISTS but cannot be stat'd (e.g.
        # permission-denied) must be RED, not GREEN -- the prior
        # Path.is_file()-based check swallowed the OSError into a bare
        # False ("not paused"), a fail-OPEN hole this closes.
        self._write_capability(
            "clean_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Clean Cap"))
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL
        marker_dir.mkdir(parents=True, exist_ok=True)
        marker_path = marker_dir / "clean_cap.pause"
        marker_path.write_text("", encoding="utf-8")

        real_stat = capability_health.os.stat

        def _raising_stat(path, *a, **kw):
            if str(path) == str(marker_path):
                raise PermissionError("permission denied")
            return real_stat(path, *a, **kw)

        with mock.patch.object(capability_health.os, "stat", side_effect=_raising_stat):
            records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "clean_cap")

        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertFalse(record["paused"])
        self.assertTrue(record.get("state_read_error"))
        self.assertEqual(record["health"], "red")


class TestPauseMarkerAsDirectoryIsRedNotGreen(CapabilityHealthTestBase):
    def test_pause_marker_as_directory_is_paused_red(self):
        # (xvendor round-2, R2-3) A `.pause` marker existing as a DIRECTORY
        # (the wrong shape -- this module's own writer never creates it that
        # way) must still count as paused: the entrypoint wrapper this marker
        # gates checks for it with a plain shell `[ -e ... ]` test, which
        # pauses on ANY existing path regardless of shape. The prior
        # `stat.S_ISREG`-only check silently read this as "not paused" -- a
        # false green for a capability the wrapper itself would refuse to run.
        self._write_capability(
            "dirpause_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Dirpause Cap"))
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / "dirpause_cap.pause").mkdir()

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "dirpause_cap")

        # Otherwise-healthy on every other axis -- the directory-shaped
        # `.pause` marker alone must flip it red.
        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertTrue(record["paused"])
        self.assertEqual(record["health"], "red")


class TestUnreadableMigrationQueueFailsClosedRed(CapabilityHealthTestBase):
    def test_unreadable_migration_queue_is_red_not_green(self):
        # (xvendor Fix B) An otherwise-clean+importable capability whose
        # pending_migrations.json EXISTS but cannot be read must be RED, not
        # GREEN -- the prior implementation folded any read/parse error into
        # a bare False ("no pending migration").
        self._write_capability(
            "clean_cap2", _CLEAN_CAPABILITY_SOURCE.format(display_name="Clean Cap 2"))
        queue_path = self.project_root / MIGRATION_QUEUE_REL
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text("[]", encoding="utf-8")

        real_read_text = capability_health.Path.read_text

        def _raising_read_text(self, *a, **kw):
            if str(self) == str(queue_path):
                raise PermissionError("permission denied")
            return real_read_text(self, *a, **kw)

        with mock.patch.object(capability_health.Path, "read_text", new=_raising_read_text):
            records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, "clean_cap2")

        self.assertTrue(record["importable"])
        self.assertTrue(record["scanner_clean"])
        self.assertFalse(record["pending_migration"])
        self.assertTrue(record.get("state_read_error"))
        self.assertEqual(record["health"], "red")


class TestDescriptorEnumerationErrorSurfaced(CapabilityHealthTestBase):
    def test_malformed_descriptor_file_surfaces_sentinel_red_not_silently_dropped(self):
        # (xvendor Fix B) A malformed descriptor set (exists, but not valid
        # JSON) must NOT silently collapse to the empty set -- that would
        # DROP a descriptor-only capability_id (no source file) from
        # enumeration with zero signal. The checker itself must report
        # degraded via the sentinel record.
        path = self.project_root / DESCRIPTOR_SET_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ not valid json", encoding="utf-8")

        records = capability_health.check_capabilities(self.project_root)
        sentinel = self._record_for(
            records, capability_health.SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID)
        self.assertEqual(sentinel["health"], "red")
        self.assertTrue(sentinel["state_read_error"])

    def test_unreadable_descriptor_file_surfaces_sentinel_red_not_silently_dropped(self):
        # Same signal, permission-error flavor rather than malformed-JSON.
        path = self.project_root / DESCRIPTOR_SET_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"id": "ghost_cap_2"}]), encoding="utf-8")

        real_read_text = capability_health.Path.read_text

        def _raising_read_text(self, *a, **kw):
            if str(self) == str(path):
                raise PermissionError("permission denied")
            return real_read_text(self, *a, **kw)

        with mock.patch.object(capability_health.Path, "read_text", new=_raising_read_text):
            records = capability_health.check_capabilities(self.project_root)
        sentinel = self._record_for(
            records, capability_health.SENTINEL_DESCRIPTOR_ENUMERATION_ERROR_ID)
        self.assertEqual(sentinel["health"], "red")
        # ghost_cap_2 could not be positively enumerated this run -- it must
        # not silently appear as a normal (implicitly clean) record.
        self.assertNotIn("ghost_cap_2", {r["capability_id"] for r in records})


class TestMultipleCapabilitiesEnumeratedAtRealRelpath(CapabilityHealthTestBase):
    def test_multiple_capabilities_enumerated_at_real_relpath(self):
        # ANTI-OVERFIT: >=2 distinct capability_ids, both written at the REAL
        # emitted relative path inside a fresh tree built from scratch (never
        # a copytree of the dev tree -- see the v0.13.0 T7 lesson cited in
        # this module's docstring).
        self._write_capability(
            "alpha_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Alpha Cap"))
        self._write_capability(
            "bravo_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Bravo Cap"))

        records = capability_health.check_capabilities(self.project_root)
        ids = {r["capability_id"] for r in records}
        self.assertIn("alpha_cap", ids)
        self.assertIn("bravo_cap", ids)

        alpha = self._record_for(records, "alpha_cap")
        bravo = self._record_for(records, "bravo_cap")
        for rec in (alpha, bravo):
            self.assertEqual(rec["health"], "green")
            self.assertTrue(rec["importable"])
            self.assertTrue(rec["scanner_clean"])

        # Verify the source really did land at the real emitted relpath (not
        # some other fixture layout this test could have accidentally used).
        self.assertTrue(
            (self.project_root / CAPABILITIES_DIR_REL / "alpha_cap_capability.py").is_file())
        self.assertTrue(
            (self.project_root / CAPABILITIES_DIR_REL / "bravo_cap_capability.py").is_file())


class TestEmptyProjectYieldsNoRecords(CapabilityHealthTestBase):
    def test_empty_project_yields_empty_list_no_crash(self):
        records = capability_health.check_capabilities(self.project_root)
        self.assertEqual(records, [])


class ReconcileOnReadTestBase(CapabilityHealthTestBase):
    """Task A2 / F-70 (crash-safety half) shared fixtures. ``reconcile_state`` is only ever
    invoked from the normal accept path (Task A1) and ``complete_migration`` -- a crash BETWEEN
    an accept write and its own reconcile call (or any other drift) can leave an accepted
    capability's ``paused_live_write`` marker orphaned on disk forever, with nothing that only
    ever READS health ever clearing it. ``check_capabilities_with_self_heal`` is the fix: the
    read path an agent actually runs before inviting the operator into a capability
    (``operating_discipline.md``) self-heals first, fail-safe."""

    PHASE_ID = "phase_a2_test"

    def _accept(self, capability_id: str, cap_path: Path) -> None:
        # Mirrors TestAcceptanceStaleCapabilityRed._accept above -- a real, well-formed
        # acceptance-audit record whose hashes match the fixture's OWN current source, so
        # `acceptance_stale` reads False and does not mask the marker-residue signal this test
        # is actually isolating.
        from external_write.acceptance_ceremony import ACCEPTANCE_RECORD_SCHEMA
        from external_write.proof_hash import compute_implementation_hash

        module_hash = hashlib.sha256(cap_path.read_bytes()).hexdigest()
        log_path = self.project_root / "security" / "capability_acceptance_log.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": ACCEPTANCE_RECORD_SCHEMA, "capability_id": capability_id,
            "phase_id": self.PHASE_ID, "risk_class": "irreversible_external",
            "op_kind": "delete_record", "copy_run_proof_ref": "proof.json",
            "operator_receipt_ref": "receipt.json", "contract_hash": "0" * 64,
            "implementation_hash": compute_implementation_hash("delete_record"),
            "capability_module_hash": module_hash,
            "operator_confirmation": "Yes, accept this capability for live use.",
            "receipt_accepted_at": "2026-01-01T00:00:00Z",
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def _write_orphaned_marker(self, capability_id: str) -> None:
        # Mirrors the real on-disk shape a genuine orphaned marker carries (see
        # lifecycle_state._fresh_marker_state) -- the exact estate/F-70 shape, hand-planted here
        # to simulate a crash between an accept write and its own reconcile call.
        d = self.project_root / PAUSED_MECHANISMS_DIR_REL
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{capability_id}.pause").write_text("", encoding="utf-8")
        (d / f"{capability_id}.json").write_text(json.dumps({
            "mechanism_id": capability_id,
            "canonical_id": capability_id,
            "writer_relpath": f"{CAPABILITIES_DIR_REL}/{capability_id}_capability.py",
            "entrypoint_relpath": None,
            "state": "paused_live_write",
            "paused_op_kinds": ["delete_record"],
            "paused_at": "2026-01-01T00:00:00Z",
            "reason": "capability descriptor not accepted; migration pending (reconcile_state)",
            "credentials_preserved": True,
            "migration_status": "pending",
        }), encoding="utf-8")

    def _accept_with_orphaned_marker(self, capability_id: str) -> Path:
        cap_path = self._write_capability(
            capability_id, _CLEAN_CAPABILITY_SOURCE.format(display_name=capability_id))
        self._write_descriptor_set(
            [{"id": capability_id, "accepted": True, "phase_id": self.PHASE_ID}])
        self._accept(capability_id, cap_path)
        self._write_orphaned_marker(capability_id)
        return cap_path


class TestReconcileOnReadSelfHeals(ReconcileOnReadTestBase):
    def test_accepted_capability_with_orphaned_marker_reports_green_after_read(self):
        cap_id = "widget_sync"
        self._accept_with_orphaned_marker(cap_id)
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL
        self.assertTrue((marker_dir / f"{cap_id}.pause").exists())
        self.assertTrue((marker_dir / f"{cap_id}.json").exists())

        records = capability_health.check_capabilities_with_self_heal(self.project_root)
        record = self._record_for(records, cap_id)

        # The marker is genuinely gone from disk -- not merely reported clear in-memory -- so a
        # subsequent write-gate read (which reads these SAME files) observes the healed state.
        self.assertFalse((marker_dir / f"{cap_id}.pause").exists())
        self.assertFalse((marker_dir / f"{cap_id}.json").exists())
        self.assertFalse(record["paused"])
        self.assertFalse(record["pending_migration"])
        self.assertFalse(record["acceptance_stale"])
        self.assertEqual(record["health"], "green")

    def test_plain_check_capabilities_does_not_self_heal(self):
        # check_capabilities itself stays exactly as it was (no parameter, no side effect) --
        # the self-heal lives ONLY in check_capabilities_with_self_heal. This is what keeps
        # lifecycle_state.check_completion's own explicit "never writes to disk" contract intact:
        # it calls check_capabilities directly, never the self-healing wrapper.
        cap_id = "widget_sync_plain"
        self._accept_with_orphaned_marker(cap_id)
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL

        records = capability_health.check_capabilities(self.project_root)
        record = self._record_for(records, cap_id)

        self.assertTrue((marker_dir / f"{cap_id}.pause").exists())
        self.assertTrue(record["paused"])
        self.assertEqual(record["health"], "red")


class TestReconcileOnReadNeverUnpausesUnaccepted(ReconcileOnReadTestBase):
    """(A2 review, Important) Pins the safety property at the WRAPPER call site
    (``check_capabilities_with_self_heal``), not just at ``reconcile_state`` (already tested
    directly elsewhere): self-heal-on-read must NEVER unpause a genuinely non-accepted
    capability. A legitimately-paused, NOT-accepted capability -- ``descriptor.accepted`` is
    False AND a migration is queued for it, the real pending-migration/not-yet-rebuilt shape
    ``reconcile_state``'s own not-accepted-and-migration-open branch ensures/preserves a marker
    for -- must still report the marker present and the capability paused AFTER a read through
    the self-healing wrapper. Unpausing it would be a safety regression: a broken/unaccepted
    capability silently unblocked. This test exists so a future edit to ``_attempt_self_heal`` or
    to ``reconcile_state``'s own branching cannot silently reopen that window without a
    wrapper-level test noticing."""

    def _not_accepted_paused_with_pending_migration(self, capability_id: str) -> Path:
        # Same real on-disk shape as `_accept_with_orphaned_marker` above, EXCEPT the descriptor
        # entry is accepted:False (never accepted) and a real migration is queued for it -- this
        # is the LEGITIMATE not-accepted-and-paused state `reconcile_state`'s own
        # not-accepted-and-migration-open branch is meant to preserve, not the crash-orphan case.
        cap_path = self._write_capability(
            capability_id, _CLEAN_CAPABILITY_SOURCE.format(display_name=capability_id))
        self._write_descriptor_set(
            [{"id": capability_id, "accepted": False, "phase_id": self.PHASE_ID}])
        self._write_pending_migration(capability_id)
        self._write_orphaned_marker(capability_id)
        return cap_path

    def test_not_accepted_paused_capability_stays_paused_after_self_heal_read(self):
        cap_id = "widget_sync_pending"
        cap_path = self._not_accepted_paused_with_pending_migration(cap_id)
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL
        self.assertTrue((marker_dir / f"{cap_id}.pause").exists())
        self.assertTrue((marker_dir / f"{cap_id}.json").exists())

        records = capability_health.check_capabilities_with_self_heal(self.project_root)
        record = self._record_for(records, cap_id)

        # The decisive assertion: self-heal-on-read must NEVER clear a legitimately-paused,
        # not-accepted capability's marker -- it must still be on disk, and the read must still
        # report it paused/red, exactly as it was before the read.
        self.assertTrue((marker_dir / f"{cap_id}.pause").exists())
        self.assertTrue((marker_dir / f"{cap_id}.json").exists())
        self.assertTrue(record["paused"])
        self.assertEqual(record["health"], "red")

        # ANTI-VACUOUS CONTRAST: flip this SAME capability's descriptor to accepted:True (with a
        # matching real acceptance record) -- NOW reconcile-on-read WOULD clear the very same
        # marker. This proves the prior assertions are actually exercising the not-accepted
        # branch's PRESERVE behavior, not merely a checker that never clears any marker at all
        # (which would trivially pass the assertions above for the wrong reason).
        self._write_descriptor_set(
            [{"id": cap_id, "accepted": True, "phase_id": self.PHASE_ID}])
        self._accept(cap_id, cap_path)

        records_after_accept = capability_health.check_capabilities_with_self_heal(
            self.project_root)
        record_after_accept = self._record_for(records_after_accept, cap_id)
        self.assertFalse((marker_dir / f"{cap_id}.pause").exists())
        self.assertFalse((marker_dir / f"{cap_id}.json").exists())
        self.assertFalse(record_after_accept["paused"])


class TestReconcileOnReadFailSafeOnReadOnlyFilesystem(ReconcileOnReadTestBase):
    def test_readonly_paused_mechanisms_dir_reports_orphan_without_crashing(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root -- permission bits do not block the write")

        cap_id = "widget_sync_ro"
        self._accept_with_orphaned_marker(cap_id)
        marker_dir = self.project_root / PAUSED_MECHANISMS_DIR_REL
        original_mode = marker_dir.stat().st_mode

        # Read + execute only, no write -- os.unlink() of an entry INSIDE this directory (what
        # reconcile_state's own marker-clear does) requires write permission on the directory
        # itself, not the file, so this reproduces a read-only filesystem's refusal without
        # needing an actual read-only mount.
        marker_dir.chmod(0o555)
        try:
            records = capability_health.check_capabilities_with_self_heal(
                self.project_root)  # must not raise
        finally:
            marker_dir.chmod(original_mode)

        record = self._record_for(records, cap_id)
        # The write it attempted could not complete -- the orphan is REPORTED honestly, not
        # silently healed and not a crash.
        self.assertTrue(record["paused"])
        self.assertEqual(record["health"], "red")
        self.assertTrue((marker_dir / f"{cap_id}.pause").exists())


class IdentityTwinTestBase(CapabilityHealthTestBase):
    """(Task A4 / F-72) shared fixtures for the identity-twin classification tests -- generic,
    op-kind-agnostic ids (cap_alpha / cap-alpha), never the real estate inbox names, per the
    task's own anti-overfit instruction. ``cap_alpha`` (underscore) is the REAL, built, live
    canonical capability throughout; ``cap-alpha`` (hyphen) is the never-built descriptor-only
    twin whose classification is under test.

    EVERY TWIN HERE IS CONSTRUCTED, AND THAT IS THE POPULATION. The one operator estate this
    family has been measured against holds exactly TWO descriptor ids, neither of which
    normalizes to the other, so it carries no identity twin at all and the classification
    under test is reached zero times there. Nothing in this file is a real-data result and
    nothing in it may be reported as one."""

    def _write_audit_record(self, capability_id: str):
        log_path = self.project_root / "security" / "capability_acceptance_log.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"capability_id": capability_id, "note": "test fixture"}) + "\n")

    def _write_run_envelope(self, capability_id: str, op_kind: str = "field_write",
                            run_id=None, run_state=None):
        """Write ONE real run record on disk and return the blast-radius window identity it
        names. Built through the run record's OWN dataclass and its OWN serializer, never a
        hand-assembled dict, so the six inputs the window id is derived from are exactly the six
        the shipped loader reads back.

        FINALIZED by default, which is what every run record on the measured operator estate is
        (26 of 26) -- and it matters twice: a finalized run is NOT spendable, so an attribution
        that required spendability would attribute nothing on a real estate; and a finalized run
        never appears in the orphaned-run list, so a fixture that adds one does not move the
        project's overall verdict."""
        run_id = run_id or f"run-for-{capability_id}"
        reviewed_set = ({"id": "unit-1"},)
        env = run_envelope.RunEnvelope(
            run_id=run_id,
            capability_id=capability_id,
            op_kind=op_kind,
            contract_hash="contract-hash",
            implementation_hash="implementation-hash",
            reviewed_set=reviewed_set,
            reviewed_set_digest=run_envelope.compute_reviewed_set_digest(reviewed_set),
            population_count=1,
            stratification_summary={},
            ceiling=None,
            consent=None,
            evidence_policy={},
            tranches=(),
            run_state=run_state or run_envelope.RUN_STATE_FINALIZED,
        )
        envelope_dir = self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
        envelope_dir.mkdir(parents=True, exist_ok=True)
        path = Path(run_envelope._envelope_path(run_id, str(envelope_dir)))
        path.write_text(json.dumps(run_envelope._to_disk_dict(env)), encoding="utf-8")
        return env.ledger_scope

    def _write_ledger_run(self, window_id: str, entries=None, aggregate: int = 1,
                          file_stem=None):
        """Write ONE persisted blast-radius record in the EARLIER format -- the shape every
        record already on an operator's disk is in, and everything a project that has not
        upgraded still writes.

        THE SHAPE IS THE ONE MEASURED ON THE REAL ESTATE: a whole-run total under the aggregate
        key, plus (on 13 of the 15 real records) one per-action entry. It used to write a
        per-action entry and NO total, which no writer has ever produced and which the strict
        decoder refuses outright -- a fixture that had stopped being the thing it was named for.

        ``file_stem`` defaults to the window id because that is what the real writer produces,
        and is separable because the FILENAME IS A LOCATOR, NOT AN IDENTITY: on all 15 real
        records the stem equals the stored window id, but both were written by the same act, so
        comparing them establishes nothing. A test that varies one against the other is the only
        way to show which of the two the attribution actually joins on."""
        ledger_dir = self.project_root / LEDGER_DIR_REL
        ledger_dir.mkdir(parents=True, exist_ok=True)
        counts = {write_gate.AGGREGATE_LEDGER_KEY: aggregate}
        counts.update(entries or {})
        payload = {
            "schema": write_gate.LEDGER_SCHEMA_V1,
            "ledger_window_id": window_id,
            "counts": counts,
        }
        path = ledger_dir / f"{file_stem or window_id}.ledger.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def _write_current_format_ledger(self, scope, units: int = 1):
        """Write ONE persisted blast-radius record in the CURRENT format, through the REAL
        writer -- so the record under test is the producer's own output, and so the writer's own
        lock file lands in the same directory (which is the fixture falsifier 2 needs: a
        directory holding a zero-byte lock beside every record is what every project that has
        ever run one operation has)."""
        ledger = write_gate.PersistentInvocationLedger(
            scope, ledger_dir=str(self.project_root / LEDGER_DIR_REL))
        ledger.record(units)
        return Path(ledger.path)


class TestLedgerAttributionJoinsOnTheDeclaredSchema(IdentityTwinTestBase):
    """WHOSE RECORD IS THIS? Answered from the identity the record DECLARES, or from a
    recomputation against a run record that the blast-radius record could not have reached
    -- never from a per-operation dictionary key, which was the outside-system name the
    caller happened to choose and matched neither the capability's id nor its descriptor
    name on the one real estate this was measured against.

    THE THREE ANSWERS ARE THREE, NOT TWO. A record can name this capability (history), name
    another one (not this capability's history), or name nobody this reader can establish --
    and the third is reported as a state that could not be determined, never as an absence.
    An absence is what licenses retiring a stale identity, and retiring one that carried real
    runs destroys the only evidence they happened."""

    def _write_record(self, payload: dict, window_id: str = "w1"):
        ledger_dir = self.project_root / LEDGER_DIR_REL
        ledger_dir.mkdir(parents=True, exist_ok=True)
        (ledger_dir / f"{window_id}.ledger.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def _history(self, capability_id="cap-alpha"):
        return capability_health._ledger_run_history_for_twin(
            self.project_root, capability_id)

    def test_a_current_format_record_is_attributed_to_the_identity_it_declares(self):
        # THE RECORD ANSWERS FOR ITSELF. The current format carries the whole six-part
        # window identity and re-derives its own window id from it, so the reader learns
        # whose record this is from the record, with no run record in hand at all. This
        # test asserted the opposite -- that such a record is SKIPPED -- which was the
        # honest answer while the only join available was a key that had been deleted.
        scope = write_gate.LedgerScope(
            run_id="r", capability_id="cap-alpha", op_kind="k",
            contract_hash="ch", implementation_hash="ih", reviewed_set_digest="rsd")
        self._write_current_format_ledger(scope, units=3)
        self.assertEqual(self._history(), (True, False))

    def test_a_current_format_record_whose_scope_is_not_a_dict_is_a_read_error(self):
        # A record that declares the current format and cannot produce the identity that
        # format is defined by is DAMAGED, and damage is a finding this check must raise.
        # It used to be reported as a clean (False, False) -- correct while the shape was
        # merely unattributable-by-key, and wrong now that the same record is one the
        # strict decoder refuses.
        self._write_record({
            "schema": write_gate.LEDGER_SCHEMA_V2,
            "ledger_window_id": "w1",
            "scope": "not-a-dict",
            "reserved_units": 3,
        })
        self.assertEqual(self._history(), (False, True))

    def test_a_record_that_merely_looks_current_is_not_treated_as_current(self):
        # A record declaring some other format, which happens to carry the fields the
        # current one uses, must NOT be read as though it were current. Which shape a
        # record is comes from the tag it declares, and the one decoder joins on that same
        # declaration; a shape this reader cannot read is a state it could not determine.
        self._write_record({
            "schema": "invocation_ledger-v0-from-somewhere-else",
            "ledger_window_id": "w1",
            "scope": {"capability_id": "cap-alpha"},
            "reserved_units": 3,
        })
        self.assertEqual(self._history(), (False, True))

    def test_the_earlier_format_is_attributed_by_recomputation_against_a_run_record(self):
        # THE EARLIER FORMAT NAMES NOBODY BY ITSELF -- it carries a stored window id and no
        # description of the run, so it cannot show whose it is. What can show it is a
        # window id DERIVED from a run record's own six inputs equalling the id the record
        # stores: two values from two different files, one of which cannot be forged into
        # agreement without inverting the digest. This replaces the assertion that the
        # earlier format is attributed BY ITS KEY, which is the reader being retired.
        scope = self._write_run_envelope("cap-alpha")
        self._write_ledger_run(scope.window_id,
                               entries={"some-outside-system::field_write": 1})
        self.assertEqual(self._history(), (True, False))

    def test_the_earlier_format_with_no_run_record_is_undetermined_never_absence(self):
        # THE HARD CASE, AND THE WHOLE FAIL-DIRECTION DECISION IN ONE TEST. Run records
        # are not durable; blast-radius records are. So a real long-lived project can hold
        # exactly this: a record that certainly belongs to someone, with nothing left on
        # disk to say who. "I could not determine" and "there is no history" are different
        # findings and only the second may retire an identity.
        self._write_ledger_run("some-window-id",
                               entries={"some-outside-system::field_write": 1})
        self.assertEqual(self._history(), (False, True))

    def test_an_earlier_format_record_recomputing_to_another_capability_is_excluded(self):
        # The other direction, and it is what keeps the undetermined answer above from
        # being a function that blocks on everything: a record whose identity WAS
        # established, and is somebody else's, is not this capability's history.
        scope = self._write_run_envelope("cap_alpha")
        self._write_ledger_run(scope.window_id,
                               entries={"some-outside-system::field_write": 1})
        self.assertEqual(self._history("cap-alpha"), (False, False))

    def test_the_bare_total_shape_is_attributed_by_recomputation_like_any_other(self):
        # The ordinary shape for an action that was never gated, and for a real first run:
        # a whole-run total and no per-action entry at all (2 of the 15 real records).
        # Nothing branches on the shape.
        scope = self._write_run_envelope("cap-alpha")
        self._write_ledger_run(scope.window_id, aggregate=3)
        self.assertEqual(self._history(), (True, False))

    def test_the_bare_total_shape_alone_still_establishes_no_identity(self):
        # ★ THE SAME RECORD, THE SAME CONDITION FROM THE DECODER, TWO DIFFERENT IDENTITY
        # ANSWERS. With no run record this record reads perfectly cleanly -- the decoder
        # reports it as sound earlier-format, exactly as in the test above -- and reports
        # that nobody established whose it is. If this reader keyed on the condition alone
        # it would attribute this record to whichever capability happened to be asking.
        # It keys on the identity verdict the decoder declares instead.
        self._write_ledger_run("some-window-id", aggregate=3)
        decode = write_gate.decode_ledger_file(
            str(self.project_root / LEDGER_DIR_REL / "some-window-id.ledger.json"),
            expected_scope=None)
        self.assertFalse(decode.decoded)
        self.assertEqual(decode.refusal.condition, write_gate.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
        self.assertEqual(decode.refusal.legacy_history.identity_status,
                         write_gate.LEDGER_LEGACY_IDENTITY_UNESTABLISHED)
        self.assertEqual(self._history(), (False, True))

    def test_an_unestablished_identity_never_names_an_owner_even_with_a_run_in_hand(self):
        # THE IMPOSTOR, run against the pin. The two refusals below are identical in
        # everything the reader could key on EXCEPT the identity verdict -- same condition,
        # same total, same run identity supplied -- so a reader that keyed on the condition,
        # or on the mere presence of a history, accepts both. Today's decoder cannot emit
        # the first combination (it reports RECOMPUTED whenever it was given a run to
        # recompute against), which is exactly why this is asserted at this function's own
        # interface: what must not happen is that a record which says nobody established
        # its identity gets attributed anyway.
        scope = write_gate.LedgerScope(
            run_id="r", capability_id="cap-alpha", op_kind="k",
            contract_hash="ch", implementation_hash="ih", reviewed_set_digest="rsd")

        def refusal(identity_status):
            return write_gate.LedgerDecode(False, None, write_gate.LedgerRefusal(
                write_gate.LEDGER_REFUSAL_SCHEMA_LEGACY_V1, "reason", "path",
                write_gate.LegacyLedgerHistory(reserved_units=3,
                                               identity_status=identity_status)))

        self.assertIsNone(capability_health._owner_named_by(
            refusal(write_gate.LEDGER_LEGACY_IDENTITY_UNESTABLISHED), scope))
        self.assertEqual(capability_health._owner_named_by(
            refusal(write_gate.LEDGER_LEGACY_IDENTITY_RECOMPUTED), scope), "cap-alpha")
        # A refusal carrying no history at all names nobody either.
        self.assertIsNone(capability_health._owner_named_by(
            write_gate.LedgerDecode(False, None, write_gate.LedgerRefusal(
                write_gate.LEDGER_REFUSAL_SCHEMA_LEGACY_V1, "reason", "path")), scope))

    def test_the_filename_is_a_locator_and_the_stored_identity_is_what_is_joined_on(self):
        # On all 15 real records the file stem EQUALS the stored window id, because the
        # same act wrote both -- so a check that compared them would agree 15 times out of
        # 15 and establish nothing. Here they are made to disagree, in both directions.
        scope = self._write_run_envelope("cap-alpha")
        # (a) the NAME matches the real window, the record inside says otherwise.
        self._write_ledger_run("a-different-window", entries={"s::field_write": 1},
                               file_stem=scope.window_id)
        self.assertEqual(self._history(), (False, True))
        # (b) the name is arbitrary and the record inside is this window's.
        (self.project_root / LEDGER_DIR_REL / f"{scope.window_id}.ledger.json").unlink()
        self._write_ledger_run(scope.window_id, entries={"s::field_write": 1},
                               file_stem="not-a-window-id-at-all")
        self.assertEqual(self._history(), (True, False))

    def test_the_join_on_the_declared_identity_is_exact_never_folded(self):
        # The two spellings ARE the twin shape this whole classification is about, so
        # folding them here would hand every twin its canonical sibling's history and no
        # twin could ever be retired. The question is whether THIS spelling ran.
        scope = write_gate.LedgerScope(
            run_id="r", capability_id="cap_alpha", op_kind="k",
            contract_hash="ch", implementation_hash="ih", reviewed_set_digest="rsd")
        self._write_current_format_ledger(scope, units=3)
        self.assertEqual(self._history("cap-alpha"), (False, False))
        # Anti-vacuous: the same record IS history for the identity it names.
        self.assertEqual(self._history("cap_alpha"), (True, False))

    def test_the_lock_file_beside_a_record_is_not_read_as_a_record(self):
        # Every project that has ever run one operation has one of these per window, and
        # they are zero bytes -- so an enumerator that did not filter would refuse on 15 of
        # the 30 entries on the real estate and report every project damaged.
        #
        # ★ THE RECORD DELIBERATELY BELONGS TO SOMEBODY ELSE. Written the obvious way --
        # the asking capability's own record -- this test passed whether or not the filter
        # existed, because the record sorts before its own lock, attributes, and returns
        # before the lock is ever reached. Measured: dropping the filter left this test
        # green. The answer that discriminates is (False, False): the lock must be walked
        # past, not short-circuited around.
        scope = write_gate.LedgerScope(
            run_id="r", capability_id="cap_alpha", op_kind="k",
            contract_hash="ch", implementation_hash="ih", reviewed_set_digest="rsd")
        record = self._write_current_format_ledger(scope, units=1)
        lock = Path(str(record) + ".lock")
        self.assertTrue(lock.exists(), "the real writer did not leave its lock file")
        self.assertEqual(lock.stat().st_size, 0)
        self.assertEqual(self._history("cap-alpha"), (False, False))

    def test_an_absent_ledger_directory_is_no_history_and_not_an_error(self):
        # The one sound absence, and the fresh-emit shape: no directory at all.
        self.assertFalse((self.project_root / LEDGER_DIR_REL).exists())
        self.assertEqual(self._history(), (False, False))

    def test_an_unlistable_ledger_directory_is_an_error_not_an_absence(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root -- permission bits do not block the listing")
        ledger_dir = self.project_root / LEDGER_DIR_REL
        ledger_dir.mkdir(parents=True, exist_ok=True)
        original_mode = ledger_dir.stat().st_mode
        ledger_dir.chmod(0o000)
        try:
            self.assertEqual(self._history(), (False, True))
        finally:
            ledger_dir.chmod(original_mode)

    def test_a_record_that_is_not_json_is_an_error_not_an_absence(self):
        ledger_dir = self.project_root / LEDGER_DIR_REL
        ledger_dir.mkdir(parents=True, exist_ok=True)
        (ledger_dir / "w1.ledger.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self._history(), (False, True))

    def test_a_current_shape_record_does_not_manufacture_history_for_a_twin(self):
        # End to end, because the tuple above is only interesting for what it does
        # to the operator-visible verdict: a twin with no history of its own stays
        # `pending` (safe to retire) rather than becoming an identity conflict on
        # the strength of a record that belongs to its already-built sibling.
        #
        # THE FIXTURE IS NOW THE PRODUCER'S OWN OUTPUT. It was a hand-assembled
        # payload whose stored window id was the string "w1" while its scope derives
        # a digest -- a record no writer has ever produced and which the strict
        # decoder calls tampered. It passed anyway while the record was merely
        # skipped for having no key, so nothing noticed the fixture had stopped being
        # the shape it was named for.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_current_format_ledger(write_gate.LedgerScope(
            run_id="r", capability_id="cap_alpha", op_kind="k",
            contract_hash="ch", implementation_hash="ih", reviewed_set_digest="rsd"), units=3)
        records = capability_health.check_capabilities(self.project_root)
        self.assertEqual(self._record_for(records, "cap-alpha")["health"], "pending")


class TestARunRecordOfItsOwnIsRecordedHistory(IdentityTwinTestBase):
    """A RUN RECORD NAMING THE TWIN IS HISTORY, AND IT USED TO BE THROWN AWAY.

    The blast-radius records are not the only durable evidence a capability ran. A run
    record carries the identity it was approved for as a DECLARED field, and this reader
    was already loading every one of them (to recompute earlier-format ownership) while
    answering "no history" for a twin that one of those very records names. When there
    was no blast-radius directory at all the reader returned before it ever looked --
    an absence of one record family read as an absence of every kind of history.

    That is the tombstone-eligible direction: the verdict this produces tells an operator
    the entry is safe to retire. So the two record families are read as two independent
    signals and composed by the caller, exactly like the acceptance flag, the pause
    marker, the queued migration and the acceptance-audit log already are.

    THE JOIN IS THE EXACT DECLARED ID, never folded -- same rule as the blast-radius side
    and for the same reason: two spellings of one identity is the thing being resolved,
    so folding them would hand every twin its sibling's runs and no twin could be
    retired."""

    def _run_history(self, capability_id="cap-alpha"):
        return capability_health._run_record_history_for_twin(
            self.project_root, capability_id)

    def _write_run_record_with_applied_tranche(self, capability_id):
        """A FINALIZED run record for ``capability_id`` carrying one APPLIED, VERIFIED
        tranche -- the strongest form of "this really ran": an external effect was
        applied and its restore was verified. Built through the run record's own
        dataclasses and its own serializer, never a hand-assembled dict."""
        reviewed = ({"id": "unit-1"},)
        tranche = run_envelope.Tranche(
            applied_unit_ids=("unit-1",),
            per_unit_result={"unit-1": "applied"},
            verification_status="verified",
            restore_verified=True)
        env = run_envelope.RunEnvelope(
            run_id=f"run-{capability_id}", capability_id=capability_id,
            op_kind="field_write", contract_hash="contract-hash",
            implementation_hash="implementation-hash", reviewed_set=reviewed,
            reviewed_set_digest=run_envelope.compute_reviewed_set_digest(reviewed),
            population_count=1, stratification_summary={}, ceiling=None, consent=None,
            evidence_policy={}, tranches=(tranche,),
            run_state=run_envelope.RUN_STATE_FINALIZED)
        envelope_dir = self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
        envelope_dir.mkdir(parents=True, exist_ok=True)
        path = Path(run_envelope._envelope_path(env.run_id, str(envelope_dir)))
        path.write_text(json.dumps(run_envelope._to_disk_dict(env)), encoding="utf-8")
        return path

    def test_a_run_record_naming_this_exact_id_is_recorded_history(self):
        self._write_run_record_with_applied_tranche("cap-alpha")
        self.assertEqual(self._run_history(), (True, False))

    def test_a_run_record_naming_the_built_sibling_is_not_this_twins_history(self):
        # Anti-vacuous contrast against the test above, differing in EXACTLY the
        # spelling of the declared id: the same record shape, the same directory, the
        # same reader. If the join folded, these two would be indistinguishable.
        self._write_run_record_with_applied_tranche("cap_alpha")
        self.assertEqual(self._run_history("cap-alpha"), (False, False))
        self.assertEqual(self._run_history("cap_alpha"), (True, False))

    def test_an_absent_run_record_directory_is_no_history_and_not_an_error(self):
        # The one sound absence, and the freshly-built-project shape: no directory.
        self.assertFalse(
            (self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR).exists())
        self.assertEqual(self._run_history(), (False, False))

    def test_an_unlistable_run_record_directory_is_an_error_not_an_absence(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root -- permission bits do not block the listing")
        envelope_dir = self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
        envelope_dir.mkdir(parents=True, exist_ok=True)
        original_mode = envelope_dir.stat().st_mode
        envelope_dir.chmod(0o000)
        try:
            self.assertEqual(self._run_history(), (False, True))
        finally:
            envelope_dir.chmod(original_mode)

    def test_a_run_record_that_could_not_be_read_is_undetermined_never_an_absence(self):
        envelope_dir = self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
        envelope_dir.mkdir(parents=True, exist_ok=True)
        (envelope_dir / "broken.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self._run_history(), (False, True))

    def test_a_run_record_naming_nobody_is_undetermined_never_an_absence(self):
        # A record that exists and declares no identity could be anybody's, including
        # this twin's. Reading it as "not this one" is the fail-open direction.
        envelope_dir = self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
        envelope_dir.mkdir(parents=True, exist_ok=True)
        (envelope_dir / "nameless.json").write_text(
            json.dumps({"run_id": "nameless", "run_state": "finalized",
                        "tranches": []}), encoding="utf-8")
        summaries = run_envelope.survey_run_envelopes(
            str(self.project_root)).summaries
        # The record really was read -- this is not the unreadable case wearing a
        # different hat.
        self.assertEqual([s.run_id for s in summaries], ["nameless"])
        self.assertEqual([s.capability_id for s in summaries], [""])
        self.assertEqual(self._run_history(), (False, True))

    def test_a_twin_with_its_own_run_record_and_no_ledger_record_is_not_retired(self):
        # END TO END, and this is the case that was classified `pending` with the
        # scope naming the twin sitting in the reader's own candidate set: a run
        # record of the twin's own, carrying an applied and verified change, with no
        # blast-radius directory anywhere on the project.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_run_record_with_applied_tranche("cap-alpha")
        self.assertFalse((self.project_root / LEDGER_DIR_REL).exists())

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")
        # ...and the operator is not told it is safe to discard.
        self.assertNotIn("safe to retire", twin["operator_message"])

    def test_the_projects_verdict_is_identical_whether_or_not_its_run_record_is_there(self):
        # The ADR-precedent property, re-proved for the second evidence source:
        # precision is a UX affordance and never a safety input, so what this reader
        # can work out about ONE descriptor entry may not move the project's verdict.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        path = self._write_run_record_with_applied_tranche("cap-alpha")

        with_record = capability_health.overall_status(self.project_root)
        with_health = self._record_for(
            capability_health.check_capabilities(self.project_root), "cap-alpha")["health"]

        path.unlink()  # ONE change

        without_record = capability_health.overall_status(self.project_root)
        without_health = self._record_for(
            capability_health.check_capabilities(self.project_root), "cap-alpha")["health"]

        self.assertEqual(with_record, without_record)
        # ...and the two fixtures really did differ, so the equality above is not the
        # trivial equality of two identical runs.
        self.assertEqual(with_health, "identity_conflict")
        self.assertEqual(without_health, "pending")


class TestTheTombstoneSentenceClaimsOnlyWhatWasEstablished(IdentityTwinTestBase):
    """The retirement sentence is the one operator-facing claim this classification
    makes, and it named a population no reader here can enumerate: "no recorded run of
    ANY KIND -- including a bounded live-write trial". Measured: the sanctioned trial
    entrypoint defaults its blast-radius counter to the in-memory one and mints no run
    record, so a trial can leave NOTHING on disk that names the capability it ran for.
    The sentence must state what was actually checked."""

    def _message(self):
        return capability_health._tombstone_eligible_message("cap-alpha", "cap_alpha")

    def test_the_sentence_does_not_claim_every_kind_of_run_was_ruled_out(self):
        self.assertNotIn("of any kind", self._message())

    def test_the_sentence_names_the_bound_it_actually_established(self):
        # The check is a join on the entry's own name over what is on disk. The
        # sentence has to say so, because an operator acting on it is deciding
        # whether to discard an identity.
        self.assertIn("under this exact name", self._message())

    def test_the_sentence_leaks_no_internal_field_name(self):
        message = self._message()
        leaked = [t for t in consent_narration.FORBIDDEN_INTERNAL_TERMS if t in message]
        self.assertEqual(leaked, [])
        # Positive control on the same instrument -- a sentence that DOES leak is
        # caught, so the empty list above is the query working.
        control = "the run_id could not be read"
        self.assertEqual(
            [t for t in consent_narration.FORBIDDEN_INTERNAL_TERMS if t in control],
            ["run_id"])


class TestIdentityTwinNeverBuiltNeverAcceptedIsPending(IdentityTwinTestBase):
    def test_never_built_never_accepted_twin_reports_pending_not_red(self):
        # The identity-twin shape this classification exists for, on generic ids: a
        # stale hyphenated descriptor entry that was never built and never accepted,
        # with no state of its own, alongside the real, already-built underscore
        # capability. This must NOT be a RED phantom.
        #
        # STATED AS A CONSTRUCTED CASE, because the population matters. On the one
        # operator estate this family was measured against, the descriptor set holds
        # exactly TWO ids and neither normalizes to the other, so there is no twin
        # there and this classification is reached zero times. The hyphenated
        # spelling that names the finding lives in a build-handoff file the
        # descriptor set never contained at any commit of that project's history,
        # and which this check does not read.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])

        records = capability_health.check_capabilities(self.project_root)

        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "pending")
        self.assertEqual(twin["identity_twin_of"], "cap_alpha")
        self.assertIsNotNone(twin["operator_message"])
        self.assertIn("cap-alpha", twin["operator_message"])
        self.assertIn("cap_alpha", twin["operator_message"])

        # The real, built capability is completely unaffected -- still green.
        real = self._record_for(records, "cap_alpha")
        self.assertEqual(real["health"], "green")

    def test_twin_with_absent_accepted_field_also_reports_pending(self):
        # No "accepted" key at all (not even False) -- must resolve fail-safe to "no accepted
        # state", not crash and not identity_conflict.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([{"id": "cap-alpha", "name": "cap-alpha"}])

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "pending")


class TestIdentityTwinWithStateIsConflict(IdentityTwinTestBase):
    def test_twin_marked_accepted_is_identity_conflict_not_pending(self):
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": True},
        ])

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")
        self.assertEqual(twin["identity_twin_of"], "cap_alpha")
        self.assertIsNotNone(twin["operator_message"])

    def test_twin_with_acceptance_audit_record_is_identity_conflict(self):
        # Never-accepted per its OWN descriptor entry, but a real acceptance-audit record on
        # file for this exact id -- real recorded history, so it cannot be silently tombstoned.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_audit_record("cap-alpha")

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")

    def test_twin_with_pending_migration_is_identity_conflict(self):
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_pending_migration("cap-alpha")

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")

    def test_twin_with_pause_marker_is_identity_conflict(self):
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_pause_marker("cap-alpha")

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")

    def test_never_accepted_twin_with_ledger_run_history_is_identity_conflict(self):
        # (Fix 2, A4 post-merge review) has_state soundness: a never-accepted twin can still have
        # authorized a REAL bounded-live write via the write-gate's LIVE_BOUNDED pre-acceptance
        # trial path (a DECLARED, not-yet-accepted descriptor entry is enough to authorize that
        # path -- see write_gate.py's `_declared_entry`). Silently tombstoning that would discard
        # genuine run history -- this must be identity_conflict, never pending.
        #
        # THE FIXTURE NOW CARRIES THE RUN RECORD THE ATTRIBUTION JOINS ON. Without it this
        # test still passed -- through the could-not-determine arm -- which would have made
        # it agree with a function that attributes nothing at all.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        scope = self._write_run_envelope("cap-alpha")
        self._write_ledger_run(scope.window_id,
                               entries={"some-outside-system::field_write": 1})
        self.assertEqual(
            capability_health._ledger_run_history_for_twin(self.project_root, "cap-alpha"),
            (True, False),
            "the fixture must reach identity_conflict through ATTRIBUTED history, not "
            "through a state that could not be determined")

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")
        self.assertIsNotNone(twin["operator_message"])

        # The real, built capability is completely unaffected -- still green.
        real = self._record_for(records, "cap_alpha")
        self.assertEqual(real["health"], "green")

    def test_a_run_is_never_attributed_by_the_outside_system_name_or_the_descriptor_name(self):
        # THIS TEST ASSERTED THE OPPOSITE, AND THE THING IT ASSERTED IS THE DEFECT. It
        # required a run to be attributed to a twin because the record's per-operation key
        # began with the twin's descriptor NAME. That key is the outside-system name the
        # caller chose; on the one real operator estate this was measured against it equals
        # neither the capability's id nor its descriptor name, so the capability with 26
        # runs and 13 records reported no history at all. Same fixture, inverted: the record
        # belongs to the built capability whose run record recomputes to it, and the twin
        # whose descriptor NAME the key happens to carry gets no history from it.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha-display-name", "accepted": False},
        ])
        scope = self._write_run_envelope("cap_alpha", op_kind="bounded_sample")
        self._write_ledger_run(
            scope.window_id,
            entries={"cap-alpha-display-name::bounded_sample": 1})

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "pending")

    def test_twin_ledger_run_for_a_different_capability_does_not_affect_this_twin(self):
        # Anti-vacuous contrast: a ledger record whose identity was ESTABLISHED, and is
        # somebody else's, must not cause a false identity_conflict for this twin. The run
        # record is what establishes it; the fixture used to rely on the record's key not
        # matching a string, which is the join being retired.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        scope = self._write_run_envelope("cap_alpha")
        self._write_ledger_run(scope.window_id,
                               entries={"totally_unrelated_surface::field_write": 1})

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "pending")

    def test_a_record_nobody_can_be_established_for_blocks_the_retirement(self):
        # The same project as the test above with the ONE run record removed -- the shape a
        # long-lived project reaches, because run records are not durable and blast-radius
        # records are. The twin is no longer safe to retire, and it is not claimed to have
        # run either: what changed is that this reader can no longer tell.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        self._write_ledger_run("some-window-id",
                               entries={"totally_unrelated_surface::field_write": 1})
        self.assertEqual(
            capability_health._ledger_run_history_for_twin(self.project_root, "cap-alpha"),
            (False, True))

        records = capability_health.check_capabilities(self.project_root)
        twin = self._record_for(records, "cap-alpha")
        self.assertEqual(twin["health"], "identity_conflict")


class TestNonTwinDescriptorOnlyEntryUnaffected(IdentityTwinTestBase):
    def test_descriptor_only_entry_with_no_twin_still_reports_red(self):
        # Anti-vacuous contrast (and a direct re-proof of
        # TestDescriptorOnlyCapabilityWithNoSourceFile alongside a REAL, unrelated built
        # capability in the same project): a descriptor-only id that does NOT normalize-collide
        # with anything built must be completely untouched by this task -- still RED, exactly as
        # before Task A4.
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "totally_unrelated_ghost", "name": "totally_unrelated_ghost"},
        ])

        records = capability_health.check_capabilities(self.project_root)
        ghost = self._record_for(records, "totally_unrelated_ghost")
        self.assertEqual(ghost["health"], "red")
        self.assertIsNone(ghost["identity_twin_of"])
        self.assertIsNone(ghost["operator_message"])


class TestAttributionIsAUxAffordanceAndNotASafetySignal(IdentityTwinTestBase):
    """Precision is a UX affordance, never a safety input. Whether attribution resolves
    changes WHAT THE OPERATOR IS TOLD about one descriptor entry; it must not change the
    project's verdict, because a verdict that moves with how much a reader could work out
    is a verdict that can be moved by deleting a file."""

    def test_the_projects_verdict_is_identical_whether_or_not_attribution_resolves(self):
        self._write_capability(
            "cap_alpha", _CLEAN_CAPABILITY_SOURCE.format(display_name="Cap Alpha"))
        self._write_descriptor_set([
            {"id": "cap-alpha", "name": "cap-alpha", "accepted": False},
        ])
        scope = self._write_run_envelope("cap_alpha")
        self._write_ledger_run(scope.window_id,
                               entries={"some-outside-system::field_write": 1})

        resolved_status = capability_health.overall_status(self.project_root)
        resolved_health = self._record_for(
            capability_health.check_capabilities(self.project_root), "cap-alpha")["health"]

        # ONE change: the run record this reader recomputes against is gone.
        (self.project_root / run_envelope.DEFAULT_ENVELOPE_DIR
         / f"{run_envelope._safe_run_id('run-for-cap_alpha')}.json").unlink()

        unresolved_status = capability_health.overall_status(self.project_root)
        unresolved_health = self._record_for(
            capability_health.check_capabilities(self.project_root), "cap-alpha")["health"]

        # The whole composite status object, not a chosen subset of it.
        self.assertEqual(resolved_status, unresolved_status)
        # ...and the fixtures really did differ, so the equality above is not the trivial
        # equality of two identical runs.
        self.assertEqual(resolved_health, "pending")
        self.assertEqual(unresolved_health, "identity_conflict")


class TestTheEarlierFormatHasExactlyOneReader(unittest.TestCase):
    """The strict decoder reads an earlier-format record's numbers by matching a
    per-operation key against the WHOLE expected action suffix, and refuses the entire
    record on any entry it cannot recognise. This module used to read the same map with a
    split on the first separator and a match against a capability id -- two readers of one
    map, with rules that disagree about which records are readable at all.

    Retired, not reconciled: a second copy of a classification decision IS the defect, and
    the way to show it is gone is structural."""

    def _tree(self):
        source = Path(capability_health.__file__).read_text(encoding="utf-8")
        return ast.parse(source), source

    def _string_constants(self, tree):
        return [n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)]

    def test_this_module_never_splits_a_ledger_key(self):
        tree, _ = self._tree()
        splitters = [
            (n.lineno, n.func.attr) for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr in ("split", "rsplit", "partition", "rpartition")]
        self.assertEqual(splitters, [])

    def test_this_module_carries_no_second_spelling_of_the_record_format(self):
        tree, _ = self._tree()
        constants = self._string_constants(tree)
        for literal in ("::", "counts", write_gate.AGGREGATE_LEDGER_KEY,
                        write_gate.LEDGER_SCHEMA_V1, write_gate.LEDGER_SCHEMA_V2):
            self.assertEqual(constants.count(literal), 0,
                             f"{literal!r} is spelled in this module again")
        # POSITIVE CONTROL, and it measures the same thing the assertions above do: the
        # same query over the same source does find a ledger-related string literal this
        # module legitimately owns. A zero from a structural query is as suspect as a zero
        # from a text search. (The record-suffix literal is deliberately NOT the control
        # any more: this module now takes that value from its owner rather than spelling
        # it, which is the same rule the assertions above enforce.)
        self.assertEqual(constants.count(capability_health.LEDGER_DIR_REL), 1)

    def test_the_owner_of_a_record_is_established_through_the_one_decoder(self):
        # Scoped to the function that answers "whose record is this", not to the module:
        # a delegation pin that any call anywhere satisfies is satisfied by a module that
        # also keeps its own parse.
        tree, _ = self._tree()
        owner_fns = [n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef)
                     and n.name == "_ledger_record_owner"]
        self.assertEqual(len(owner_fns), 1)
        called = {n.func.attr for n in ast.walk(owner_fns[0])
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertIn("decode_ledger_file", called)
        # ...and it is the ONLY thing that function reads a record through.
        self.assertEqual(called, {"decode_ledger_file"})
        # POSITIVE CONTROL: the identical query, over a different function in the same
        # module, recovers that function's own attribute calls -- so the set above is what
        # this function does, not what the query can see.
        other = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                 and n.name == "_has_acceptance_audit_record"]
        self.assertEqual(len(other), 1)
        self.assertTrue({n.func.attr for n in ast.walk(other[0])
                         if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)})


class TestPathConstantsAntiDrift(unittest.TestCase):
    """BUILD<->RUNTIME value contract (FINAL-review Fix 1). capability_health.py
    is emitted runtime code and cannot import its four canonical owners
    across the build/runtime boundary, so each of its four path constants is
    duplicated BY VALUE from its owner instead. Nothing previously pinned
    those duplicates to their owners, so a real drift (the owner's value
    changing without this module's copy changing too) would go undetected
    until an operator hit it live. These four tests are that pin -- this
    test file, run from wizard/scripts/lib, can import all four owners,
    mirroring test_external_write_write_gate.py's own
    TestPausedMechanismsDirAntiDrift::test_matches_upgrade_reconcile_constant_by_value
    pattern for write_gate.PAUSED_MECHANISMS_DIR."""

    def test_capabilities_dir_rel_matches_capability_code_scaffold(self):
        self.assertEqual(
            capability_health.CAPABILITIES_DIR_REL,
            capability_code_scaffold.DEFAULT_CAPABILITIES_REL.as_posix(),
        )

    def test_descriptor_set_rel_matches_write_gate_descriptor_set_path(self):
        self.assertEqual(
            capability_health.DESCRIPTOR_SET_REL,
            write_gate.DESCRIPTOR_SET_PATH,
        )

    def test_paused_mechanisms_dir_rel_matches_write_gate_paused_mechanisms_dir(self):
        self.assertEqual(
            capability_health.PAUSED_MECHANISMS_DIR_REL,
            write_gate.PAUSED_MECHANISMS_DIR,
        )

    def test_no_record_format_tag_is_duplicated_into_this_module_at_all(self):
        # THE PIN THIS REPLACES HELD A DUPLICATE THAT NO LONGER EXISTS. A copy of the
        # current format's tag was kept here so the attribution loop could recognise the
        # shape it had no key for and skip it. Nothing here recognises a record's format
        # any more -- the one decoder does, and it joins on the same declaration -- so the
        # copy is gone, and what is pinned now is that no such copy comes back. A pin over
        # a deleted duplicate would agree with everything.
        self.assertFalse(hasattr(capability_health, "LEDGER_SCHEMA_CURRENT"))
        source = Path(capability_health.__file__).read_text(encoding="utf-8")
        constants = [n.value for n in ast.walk(ast.parse(source))
                     if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        self.assertEqual(constants.count(write_gate.LEDGER_SCHEMA_V2), 0)
        # Positive control: the query does find the one ledger-related literal this module
        # still legitimately owns and pins by value in this same class.
        self.assertEqual(constants.count(capability_health.LEDGER_DIR_REL), 1)

    def test_migration_queue_rel_matches_upgrade_reconcile_constant(self):
        self.assertEqual(
            capability_health.MIGRATION_QUEUE_REL,
            upgrade_reconcile.MIGRATION_QUEUE_REL,
        )

    def test_acceptance_log_rel_matches_lifecycle_state_constant(self):
        # (Task A4 / F-72) capability_health.ACCEPTANCE_LOG_REL is duplicated-by-value from
        # lifecycle_state.ACCEPTANCE_LOG_REL -- same anti-drift discipline as the four pins above.
        self.assertEqual(
            capability_health.ACCEPTANCE_LOG_REL,
            lifecycle_state.ACCEPTANCE_LOG_REL,
        )

    def test_ledger_dir_rel_matches_write_gate_default_ledger_dir(self):
        # (Fix 2, A4 post-merge review) capability_health.LEDGER_DIR_REL is duplicated-by-value
        # from write_gate.DEFAULT_LEDGER_DIR -- same anti-drift discipline as every other pin in
        # this class.
        self.assertEqual(
            capability_health.LEDGER_DIR_REL,
            write_gate.DEFAULT_LEDGER_DIR,
        )


class TestOverallStatus(CapabilityHealthTestBase):
    def test_normal_allowed_only_when_green_and_no_orphans(self):
        # one clean capability, no runs -> normal allowed
        self._write_capability(
            "clean_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Clean"))
        status = capability_health.overall_status(self.project_root)
        self.assertEqual(status["overall"], "green")
        self.assertTrue(status["normal_status_allowed"])
        self.assertEqual(status["red_capabilities"], [])
        self.assertEqual(status["orphaned_runs"], [])

    def test_paused_capability_blocks_normal(self):
        self._write_capability(
            "paused_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Paused"))
        self._write_pause_marker("paused_cap")
        status = capability_health.overall_status(self.project_root)
        self.assertEqual(status["overall"], "red")
        self.assertFalse(status["normal_status_allowed"])
        self.assertIn("paused_cap", status["red_capabilities"])
        self.assertIn("paused_cap", status["paused_capabilities"])

    def test_orphaned_run_blocks_normal_even_when_caps_green(self):
        self._write_capability(
            "clean_cap", _CLEAN_CAPABILITY_SOURCE.format(display_name="Clean"))
        env_dir = os.path.join(self.project_root, "security", "run_envelopes")
        os.makedirs(env_dir)
        with open(os.path.join(env_dir, "r1.json"), "w", encoding="utf-8") as fh:
            json.dump({"schema": "run_envelope-v1", "run_id": "r1",
                       "capability_id": "clean_cap", "run_state": "executing",
                       "minted_at": "2026-07-21T00:00:00Z",
                       "tranches": [{"tranche_id": 1}]}, fh)
        status = capability_health.overall_status(self.project_root)
        self.assertFalse(status["normal_status_allowed"])
        self.assertEqual([r["run_id"] for r in status["orphaned_runs"]], ["r1"])


class TestNoConsumerReadsTheKindBlindBypassMap(unittest.TestCase):
    """`bypass_actions_by_mechanism_id` is the KIND-BLIND route and nothing may
    read it. This is a STATIC pin, not a behavioural test, and the difference is
    the whole point: it fails when someone WRITES a reader, whether or not any
    test exercises the path. That is the actual historical failure mode -- the
    kind-blind map was read where a kind-aware one was needed TWICE (the
    completion surface's per-file step, and the suppression surface's way out),
    and both times the surrounding tests were green.

    Why a pin rather than deleting the map. Its own in-place comment states the
    two maps exist deliberately and a caller must pick between them: `actions`
    is the writer-STATE route, correct wherever the entry really IS a
    bespoke-writer bypass, while `descriptions` is that same string for a real
    bypass and the ENTRY'S OWN recorded next step for anything else sharing the
    queue. Deleting a documented alternative is a design change; forbidding a
    read of it is the property the two findings actually needed. The two-map
    shape itself is the GENERATOR and is routed, undecided, to its own id --
    fixing an instance without naming the generator is how a third arrives.
    """

    BLIND = "bypass_actions_by_mechanism_id"
    AWARE = "bypass_descriptions_by_mechanism_id"

    @staticmethod
    def _reads_of(tree: ast.Module, name: str):
        """Every line that READS `name`, excluding the container reference in
        its own subscript-assignment.

        `m[k] = v` puts the container Name in LOAD context, so a naive
        Load-context count reports the population line as a read. Only a
        Subscript in STORE context is a write to the map; everything else that
        loads the name -- a subscript read, `.get(...)`, an alias, passing it as
        an argument -- is a read.
        """
        populating = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript)
                    and isinstance(node.ctx, ast.Store)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == name):
                populating.add(id(node.value))
        return sorted(
            n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Name) and n.id == name
            and isinstance(n.ctx, ast.Load) and id(n) not in populating)

    def _tree(self):
        src = (Path(capability_health.__file__)).read_text(encoding="utf-8")
        return ast.parse(src)

    def test_the_detector_finds_the_kind_aware_maps_real_readers(self):
        """POSITIVE CONTROL FIRST. A zero from this detector is only meaningful
        if the same detector finds reads where reads exist -- otherwise the pin
        below is a dead query that passes forever."""
        aware_reads = self._reads_of(self._tree(), self.AWARE)
        self.assertGreaterEqual(
            len(aware_reads), 1,
            "the kind-aware map must have readers; if this is 0 the detector is "
            "broken, not the module")

    def test_nothing_reads_the_kind_blind_map(self):
        blind_reads = self._reads_of(self._tree(), self.BLIND)
        self.assertEqual(
            blind_reads, [],
            "a consumer reads the KIND-BLIND bypass map at these lines. Read "
            "`bypass_descriptions_by_mechanism_id` instead: for a real bespoke-"
            "writer bypass the two hold the SAME string, and for anything else "
            "sharing that queue the kind-aware one carries the entry's own "
            "recorded next step rather than telling the operator to rebuild a "
            "bypass that does not exist.")

    def test_the_kind_blind_map_is_still_populated_so_the_pin_is_not_vacuous(self):
        """If the map were deleted outright this pin would pass trivially and
        stop protecting anything. Assert the subject still exists."""
        tree = self._tree()
        populated = [
            n.value.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
            and isinstance(n.value, ast.Name) and n.value.id == self.BLIND]
        self.assertEqual(
            len(populated), 1,
            "expected exactly one population site for the kind-blind map; if it "
            "was deleted, retire this pin deliberately rather than leaving it "
            "green over nothing")



class TheSelfHealSaysWhetherItActuallyRan(ReconcileOnReadTestBase):
    """The repair pass that runs before a status read returns a TYPED outcome, and until now
    the only caller threw it away.

    ``reconcile_project`` was built to make "it did not run" a fact a caller can READ rather
    than one it has to infer from an absence -- a busy or unavailable project lock returns a
    typed status instead of raising. Its only production caller invoked it as a bare statement
    inside ``try: ... except Exception: pass``, so the distinction it exists to draw reached
    nobody: a status read taken while another process held the lock was byte-indistinguishable
    from one taken after a clean repair pass.

    These tests pin the outcome onto the composite status object, which is the surface an agent
    reads at session start and the CLI prints verbatim. REPORTED, NEVER GATING: the block does
    not touch ``normal_status_allowed``. Whether a skipped repair pass should withhold the
    all-clear is a separate question with its own risk, and it is deliberately not decided here.
    """

    def _busy(self, reason="another process is part-way through a change"):
        return lifecycle_state.ProjectReconcileResult(
            status=lifecycle_state.PROJECT_RECONCILE_BUSY, results=(), skipped={},
            reason=reason)

    def test_a_clean_pass_is_reported_as_having_run(self):
        self._accept_with_orphaned_marker("widget_sync_heal_ran")
        status = capability_health.overall_status(self.project_root)
        self.assertIn("self_heal", status)
        self.assertTrue(status["self_heal"]["ran"])
        self.assertEqual(status["self_heal"]["status"],
                         lifecycle_state.PROJECT_RECONCILE_OK)
        self.assertEqual(status["self_heal"]["reason"], "")

    def test_a_pass_that_could_not_run_is_reported_as_NOT_having_run(self):
        # Patched at the name THIS module reads, not at the name it came from: the callee is
        # imported by value at import time, so patching its defining module would leave the
        # already-bound reference untouched and the test would pass on the real function.
        with mock.patch.object(capability_health, "reconcile_project",
                               return_value=self._busy()):
            status = capability_health.overall_status(self.project_root)
        self.assertFalse(status["self_heal"]["ran"])
        self.assertEqual(status["self_heal"]["status"],
                         lifecycle_state.PROJECT_RECONCILE_BUSY)
        self.assertIn("part-way through", status["self_heal"]["reason"])

    def test_a_repair_pass_that_RAISED_is_indeterminate_and_never_reads_as_having_run(self):
        # A read must never hard-error over an attempted write, so the exception is still
        # absorbed -- but absorbing it must not become "the pass ran and found nothing".
        with mock.patch.object(capability_health, "reconcile_project",
                               side_effect=OSError("read-only file system")):
            status = capability_health.overall_status(self.project_root)
        self.assertFalse(status["self_heal"]["ran"])
        self.assertEqual(status["self_heal"]["status"],
                         lifecycle_state.PROJECT_RECONCILE_INDETERMINATE)
        self.assertIn("read-only file system", status["self_heal"]["reason"])

    def test_a_capability_the_pass_SKIPPED_is_named_rather_than_silently_dropped(self):
        skipped = lifecycle_state.ProjectReconcileResult(
            status=lifecycle_state.PROJECT_RECONCILE_OK, results=(),
            skipped={"widget_sync": "IdentityResolutionError: no module on disk"}, reason="")
        with mock.patch.object(capability_health, "reconcile_project",
                               return_value=skipped):
            status = capability_health.overall_status(self.project_root)
        # An OK pass with a skipped capability is NOT a clean pass for that capability, and the
        # per-capability reason is the only place that fact exists.
        self.assertEqual(status["self_heal"]["skipped"],
                         {"widget_sync": "IdentityResolutionError: no module on disk"})

    def test_the_whole_status_object_is_still_what_the_CLI_can_print(self):
        # The CLI does exactly this and nothing else, so an unserialisable value anywhere in the
        # object is an operator-visible crash rather than a formatting nit.
        self._accept_with_orphaned_marker("widget_sync_heal_json")
        json.dumps(capability_health.overall_status(self.project_root),
                   indent=2, sort_keys=True)

    def test_the_list_returning_wrapper_is_a_thin_view_of_ONE_implementation(self):
        # Identity, not equality: two independent reads of a healed project produce records
        # that COMPARE equal, so an equality assertion here would pass even if the wrapper ran
        # its own second pass -- which is the exact duplication this shape exists to prevent.
        sentinel = [{"capability_id": "sentinel_record"}]
        outcome = capability_health.SelfHealOutcome(
            records=sentinel,
            reconcile=lifecycle_state.ProjectReconcileResult(
                status=lifecycle_state.PROJECT_RECONCILE_OK, results=(), skipped={},
                reason=""))
        with mock.patch.object(capability_health, "self_heal_and_check",
                               return_value=outcome):
            self.assertIs(
                capability_health.check_capabilities_with_self_heal(self.project_root),
                sentinel)


if __name__ == "__main__":
    unittest.main()


class TheSettledSetComesFromTheONEDecisionReader(unittest.TestCase):
    """The health surface must not read a decision store directly any more.

    Two independent stores with two independent readers and no supersession between them meant
    both could bind to one capability at once, with each surface answering from its own half. The
    single reducer is the fix, and this class pins the one consequence that is visible HERE: a
    capability with opposed decisions on file is NOT terminally settled, so it does not belong in
    the settled set.

    THE DIRECTION IS CONSERVATIVE, which is what makes the change safe to make at this surface.
    That capability used to appear settled, which SUPPRESSED its pending-migration notice. It now
    does not, so the notice returns -- nothing becomes green that was not, and something stops
    being green that should not have been. That is the same direction this function's own
    docstring already sanctions for its other behaviour change.
    """

    def setUp(self):
        from external_write import capability_health as ch
        from external_write import capability_keep_disabled as kd
        from external_write import capability_reapproval as ra
        self.ch, self.kd, self.ra = ch, kd, ra
        self._orig = (kd.settled_capability_decisions, ra.reapproval_requests)
        self.addCleanup(self._restore)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _restore(self):
        self.kd.settled_capability_decisions, self.ra.reapproval_requests = self._orig

    def _stores(self, settled, requests):
        self.kd.settled_capability_decisions = lambda root: dict(settled)
        self.ra.reapproval_requests = lambda root: dict(requests)

    def test_a_terminally_settled_capability_IS_in_the_set(self):
        """POSITIVE CONTROL FIRST: without this the emptiness below proves nothing."""
        self._stores({"alpha": {"schema": "kd", "capability_id": "alpha"}}, {})
        self.assertEqual(self.ch._settled_keep_disabled_ids(self.root), {"alpha"})

    def test_a_capability_with_OPPOSED_decisions_is_NOT_in_the_set(self):
        self._stores({"alpha": {"schema": "kd", "capability_id": "alpha"}},
                     {"alpha": {"schema": "ra", "capability_id": "alpha"}})
        self.assertEqual(self.ch._settled_keep_disabled_ids(self.root), set())

    def test_a_capability_asking_to_re_approve_is_NOT_in_the_set(self):
        self._stores({}, {"alpha": {"schema": "ra", "capability_id": "alpha"}})
        self.assertEqual(self.ch._settled_keep_disabled_ids(self.root), set())

    def test_an_UNREADABLE_store_still_resolves_to_the_EMPTY_set(self):
        """The fail-closed-by-emptiness property this function was built on must SURVIVE the
        rewiring. A one-file read error must not become a project-wide verdict here -- that fold
        is what this module's own docstring records as having turned an unrelated healthy
        capability red."""
        def boom(root):
            raise self.kd.CapabilityKeepDisabledError("unreadable")
        self.kd.settled_capability_decisions = boom
        self.ra.reapproval_requests = lambda root: {}
        self.assertEqual(self.ch._settled_keep_disabled_ids(self.root), set())
