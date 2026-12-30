"""The terminal KEEP-DISABLED exit for a re-trial-class queue entry.

The state this file is about
----------------------------
A capability's approval is revoked for one of two CONSENT reasons -- the operator withdrew it
(``acceptance_repudiated``), or their approved code moved under them (``acceptance_stale``) --
and a re-trial entry lands on ``agents/handoffs/pending_migrations.json``. That entry holds the
project non-green and holds the operator's decision pending, and NOTHING in this package could
settle it: the machine may close a build-time repair ticket, but a machine settling an
operator's consent is forging it.

So the operator's own words settle it, and the capability STAYS OFF. The blocking condition is
the OPEN ENTRY, not the capability being switched off -- switched off is the safe state.

The line this file exists to hold
----------------------------------
**Nothing here unpauses anything.** The queue entry is never removed, the pause marker is never
cleared, and ``accepted`` is never written. Removing the entry would be the unpause path: with
nothing queued, ``reconcile_state``'s third branch runs ``_pause_release_is_proven``, which
releases a marker whose recorded build-time causes are all repaired -- and a marker that
recorded gate-violation causes and was LATER held open by a withdrawn approval is kept shut by
the OPEN-ENTRY branch condition alone. That case is asserted below.

Every fixture is written at the real emitted relative paths inside a fresh
``tempfile.TemporaryDirectory()``.
"""

import ast
import json
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
_KEEP_DISABLED_SOURCE = _AGENTS_LIB / "external_write" / "capability_keep_disabled.py"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import capability_health  # noqa: E402
from external_write import capability_keep_disabled as keep_disabled  # noqa: E402
from external_write import command_manifest  # noqa: E402
from external_write import lifecycle_state  # noqa: E402
from external_write import write_gate  # noqa: E402
from external_write import zones  # noqa: E402

CAP_ID = "demo"
CAP_RELPATH = f"agents/capabilities/{CAP_ID}_capability.py"
OP_KIND = "demo.write"
QUEUE_REL = "agents/handoffs/pending_migrations.json"
DESCRIPTOR_REL = "security/capability_descriptors.json"
PAUSED_DIR_REL = ".wizard/paused-mechanisms"

# Scanner-clean AND importable with no lib on disk, so the fixture's health verdict is decided
# by the state under test rather than by an import that could not resolve in a temp directory.
CLEAN_SRC = '''"""Demo capability."""

OP_KIND = "demo.write"


def describe():
    return "demo"


def propose_operations(facade, batch_id):
    return []
'''

# The same module with a hand-rolled sealed-kernel import: scanner-RED, verified by the real
# scanner in the test that uses it.
RED_SRC = CLEAN_SRC.replace(
    '"""Demo capability."""',
    '"""Demo capability -- hand-rolled mint loop."""\n'
    'from external_write.run_envelope import mint_run_envelope')


def _write(root: Path, relpath: str, text: str) -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _queue(root: Path):
    return json.loads((root / QUEUE_REL).read_text(encoding="utf-8"))


def _put_queue(root: Path, entries) -> None:
    _write(root, QUEUE_REL, json.dumps(entries, indent=2, sort_keys=True) + "\n")


def _descriptor(accepted=False, **extra):
    entry = {
        "id": CAP_ID,
        "name": "Demo",
        "risk_class": "standing_automation",
        "declared_test_target": "copy",
        "blast_radius_cap": 25,
        "accepted": accepted,
        "phase_id": "phase1",
    }
    entry.update(extra)
    return [entry]


def _retrial_entry(kind=lifecycle_state.RETRIAL_KIND_REPUDIATED,
                   requested_at="2026-08-13T12:05:38Z", **extra):
    entry = {
        "mechanism_id": CAP_ID,
        "requested_at": requested_at,
        "reason": "you took your approval for this capability back",
        "suggested_next_step": "whatever the constant said when this was written",
        "status": "pending",
    }
    if kind is not None:
        entry["kind"] = kind
    entry.update(extra)
    return entry


def _project(tmp: str, *, entries=None, descriptor=None, marker=True):
    """A fresh project with a clean capability, a re-trial entry and a pause marker."""
    root = Path(tmp)
    _write(root, CAP_RELPATH, CLEAN_SRC)
    _write(root, DESCRIPTOR_REL,
           json.dumps(_descriptor() if descriptor is None else descriptor, indent=2) + "\n")
    _put_queue(root, [_retrial_entry()] if entries is None else entries)
    if marker:
        _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.pause", "")
        _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json", json.dumps({
            "canonical_id": CAP_ID,
            "mechanism_id": CAP_ID,
            "writer_relpath": CAP_RELPATH,
            "entrypoint_relpath": None,
            "state": "paused_live_write",
            "paused_op_kinds": [OP_KIND],
            "paused_at": "2026-08-13T12:05:38Z",
            "reason": "capability descriptor not accepted; migration pending (reconcile_state)",
            "credentials_preserved": True,
            "migration_status": "pending",
        }, indent=2, sort_keys=True) + "\n")
    return root


def _settle(root: Path, words="I do not want this back. Leave it off."):
    """Run the real ceremony end to end: read the offer, then record the decision."""
    offer = keep_disabled.pending_capability_decisions(str(root))[CAP_ID]
    return keep_disabled.keep_capability_disabled(
        str(root), CAP_ID,
        decision_ref=offer["decision_ref"], operator_confirmation=words)


# ---------------------------------------------------------------------------
# 0. THE PREMISE THE OPERATOR-FACING WORDING RESTS ON
# ---------------------------------------------------------------------------

class TheTrialIsAWriteThePauseRefuses(unittest.TestCase):
    """The re-trial route out of a consent-class pause does not work, and the two
    ``*_NEXT_STEP`` sentences must not promise it does.

    ``evaluate_write_gate``'s paused-op_kind deny branch sits BEFORE target resolution and
    before any trial branch, so it refuses a trial write exactly as it refuses a live one.
    Pinned here because a shipped operator-facing sentence is about to depend on it."""

    def test_a_paused_op_kind_is_refused_even_for_the_trial_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json", json.dumps({
                "mechanism_id": CAP_ID, "paused_op_kinds": [OP_KIND],
            }) + "\n")
            verdict = write_gate.evaluate_write_gate(
                write_gate.Operation(surface="demo", op_kind=OP_KIND, batch_id="b1"),
                descriptor_set=[], target=write_gate.TRIAL_TARGET,
                paused_root=str(root / PAUSED_DIR_REL))
            self.assertFalse(verdict.permitted, verdict.refusal)
            self.assertEqual(verdict.refusal.detail["condition"],
                             write_gate.CONDITION_OP_KIND_PAUSED)


# ---------------------------------------------------------------------------
# 1. WHICH ENTRIES ARE RE-TRIAL-CLASS -- one implementation, never reason TEXT
# ---------------------------------------------------------------------------

class RetrialFamilyClassification(unittest.TestCase):
    """``lifecycle_state.is_retrial_family_entry`` is the ONE implementation of "is this a
    re-trial entry of this module's own family for this capability", lifted out of the queue
    writer's closure so this exit joins on the same rule the writer replaces on."""

    def test_the_queue_writers_replace_clause_uses_this_same_predicate(self):
        # Not "they agree" -- the writer's own replace behaviour is DERIVED from this
        # predicate, proven by observing the replace: queueing a fresh retrial for the same
        # capability replaces the legacy KINDLESS entry rather than leaving it beside the new.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[_retrial_entry(kind=None)])
            lifecycle_state._queue_retrial_migration(
                root, CAP_ID, kind=lifecycle_state.RETRIAL_KIND_STALE)
            mine = [e for e in _queue(root) if e.get("mechanism_id") == CAP_ID]
            self.assertEqual(len(mine), 1)
            self.assertEqual(mine[0]["kind"], lifecycle_state.RETRIAL_KIND_STALE)

    def test_a_legacy_kindless_entry_with_no_writer_relpath_is_ours(self):
        self.assertTrue(lifecycle_state.is_retrial_family_entry(
            _retrial_entry(kind=None), CAP_ID))

    def test_a_kindless_entry_naming_a_writer_is_not_ours(self):
        self.assertFalse(lifecycle_state.is_retrial_family_entry(
            _retrial_entry(kind=None, writer_relpath="agents/upkeep/runner.py"), CAP_ID))

    def test_a_foreign_kind_is_not_ours_however_its_reason_reads(self):
        # The reason text is this module's OWN repudiation wording; the kind is somebody
        # else's. Classifying by text would take it.
        foreign = _retrial_entry(kind="external_write_gate_violation")
        foreign["reason"] = lifecycle_state.REPUDIATION_RETRIAL_REASON
        self.assertFalse(lifecycle_state.is_retrial_family_entry(foreign, CAP_ID))

    def test_drifted_reason_text_does_not_stop_it_being_ours(self):
        # Measured on the operator estate: the live `acceptance_repudiated` entry carries a
        # reason tail (`; nothing about its code changed`) the current constant dropped.
        drifted = _retrial_entry()
        drifted["reason"] = (lifecycle_state.REPUDIATION_RETRIAL_REASON
                             + "; nothing about its code changed")
        self.assertTrue(lifecycle_state.is_retrial_family_entry(drifted, CAP_ID))

    def test_another_capabilitys_entry_is_not_ours(self):
        self.assertFalse(lifecycle_state.is_retrial_family_entry(
            _retrial_entry(), "somebody_else"))

    def test_junk_is_not_ours(self):
        for junk in (None, [], "x", 7, {"mechanism_id": CAP_ID, "kind": []}):
            self.assertFalse(lifecycle_state.is_retrial_family_entry(junk, CAP_ID), junk)


# ---------------------------------------------------------------------------
# 2. THE AUTHORIZATION SNAPSHOT AND ITS COMPARE-AND-SWAP TOKEN
# ---------------------------------------------------------------------------

class TheAuthorizationSnapshot(unittest.TestCase):

    def test_an_absent_descriptor_field_is_not_a_recorded_null(self):
        # Measured on the operator estate: `estate_upkeep` carries NO `surface` key while
        # `inbox_management` carries one. "nobody said" and "it is null" must not collapse.
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            absent = _project(a)
            explicit_null = _project(b, descriptor=_descriptor(surface=None))
            snap_a = keep_disabled.authorization_snapshot(str(absent), CAP_ID)
            snap_b = keep_disabled.authorization_snapshot(str(explicit_null), CAP_ID)
            self.assertEqual(snap_a["descriptor"]["surface"], {"present": False})
            self.assertEqual(snap_b["descriptor"]["surface"],
                             {"present": True, "value": None})
            self.assertNotEqual(keep_disabled.snapshot_digest(snap_a),
                                keep_disabled.snapshot_digest(snap_b))

    def test_the_digest_moves_when_a_security_relevant_field_moves(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            base = keep_disabled.authorization_snapshot(str(_project(a)), CAP_ID)
            wider = keep_disabled.authorization_snapshot(
                str(_project(b, descriptor=_descriptor(blast_radius_cap=9999))), CAP_ID)
            self.assertNotEqual(keep_disabled.snapshot_digest(base),
                                keep_disabled.snapshot_digest(wider))

    def test_the_digest_is_stable_across_recomputation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            first = keep_disabled.snapshot_digest(
                keep_disabled.authorization_snapshot(str(root), CAP_ID))
            second = keep_disabled.snapshot_digest(
                keep_disabled.authorization_snapshot(str(root), CAP_ID))
            self.assertEqual(first, second)

    def test_the_snapshot_carries_the_retrial_event_and_the_capability_module_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            snap = keep_disabled.authorization_snapshot(str(root), CAP_ID)
            self.assertEqual(snap["capability_id"], CAP_ID)
            self.assertEqual(snap["retrial_event"]["kind"],
                             lifecycle_state.RETRIAL_KIND_REPUDIATED)
            self.assertEqual(snap["retrial_event"]["requested_at"], "2026-08-13T12:05:38Z")
            self.assertEqual(
                snap["capability_module_sha256"],
                hashlib.sha256((root / CAP_RELPATH).read_bytes()).hexdigest())
            self.assertIn("status", snap["acceptance"])


# ---------------------------------------------------------------------------
# 3. WHAT IT REFUSES -- silence must refuse, and a refusal writes NOTHING
# ---------------------------------------------------------------------------

class ASnapshotOfAPictureItCouldNotSee(unittest.TestCase):
    """The module bytes are the one field this snapshot may not silently omit.

    ``authorization_snapshot``'s own docstring promises it raises "when a file that exists
    cannot be read -- never a snapshot of a picture it could not see". It kept that promise for
    the descriptor set and the acceptance log and broke it for the capability module: the helper
    that hashes those bytes turned any ``OSError`` into ``None``, and ``None`` was then hashed as
    ordinary snapshot content. So an unreadable module produced a STABLE, deterministic digest,
    and a compare-and-swap against it kept matching.

    WHY THAT FIELD AND NOT ANOTHER. The sibling re-approval store binds to this snapshot
    precisely because it pins the capability module's bytes -- its own docstring gives that as
    the reason its binding is stricter than this module's. A decision to stay OFF may ignore the
    code; a decision to move TOWARD on may not. A null digest that binds forever is that
    stricter binding silently not happening.

    The offers builder already caught this refusal and skipped, with a comment describing this
    exact case. The catch was written; only the raise was missing.
    """

    def test_an_UNREADABLE_capability_module_refuses_rather_than_hashing_a_null(self):
        # THE DISCRIMINATING ARM: the file is still THERE, so the identity index resolves and
        # the only thing that fails is reading the bytes.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            module = root / CAP_RELPATH
            module.chmod(0o000)
            try:
                with self.assertRaises(keep_disabled.CapabilityKeepDisabledError) as caught:
                    keep_disabled.authorization_snapshot(str(root), CAP_ID)
            finally:
                module.chmod(0o644)
            self.assertIn(CAP_RELPATH, str(caught.exception))

    def test_a_DELETED_capability_module_refuses_too(self):
        # ★ A GUARD, NOT A RED, and it is labelled because it went green before the fix. The
        # deleted case is already covered by a DIFFERENT mechanism: the identity index
        # enumerates capability modules on disk, so a missing file makes the id unresolvable
        # and `_resolve_canonical_id` refuses first. This test does not exercise the byte read.
        #
        # It stays because that coverage is incidental to the enumeration: if identity
        # resolution ever stops looking at disk, this case falls through to the byte read, and
        # this assertion is what keeps it refusing.
        #
        # CARRIED, NOT FIXED HERE: that refusal reads "does not name a capability in this
        # project", which is false for a capability that IS in the descriptor set and IS on the
        # repair queue. Correcting it means changing a message used by every caller of the
        # identity resolver, which is wider than this change.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            (root / CAP_RELPATH).unlink()
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.authorization_snapshot(str(root), CAP_ID)

    def test_the_operator_is_refused_FOR_THE_RIGHT_REASON_not_as_a_stale_reference(self):
        # ★ RETARGETED AFTER THE FIRST RUN, and the reason is the point. Asserting only that
        # this refuses was VACUOUS: it already refused, via the stale-reference branch, because
        # a null module digest differs from the reference taken while the file was readable.
        # Refused for a reason that is not true -- the situation had not changed; the code
        # could not be read -- and an operator told "something has changed" will go looking for
        # a change. So the assertion is on WHICH refusal, which only the snapshot builder's own
        # can satisfy.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            ref = keep_disabled.snapshot_digest(
                keep_disabled.authorization_snapshot(str(root), CAP_ID))
            module = root / CAP_RELPATH
            module.chmod(0o000)
            try:
                with self.assertRaises(keep_disabled.CapabilityKeepDisabledError) as caught:
                    keep_disabled.keep_capability_disabled(
                        str(root), CAP_ID, decision_ref=ref,
                        operator_confirmation="Leave it off.")
            finally:
                module.chmod(0o644)
            self.assertIn(CAP_RELPATH, str(caught.exception))
            self.assertNotIn("has changed since that command was printed",
                             str(caught.exception))

    def test_no_offer_is_printed_for_a_capability_whose_module_cannot_be_read(self):
        # Routed through the catch that already existed, whose comment says inventing an offer
        # whose command could not run would be naming a repair that cannot be performed.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            self.assertIn(CAP_ID, keep_disabled.pending_capability_decisions(str(root)))
            module = root / CAP_RELPATH
            module.chmod(0o000)
            try:
                self.assertEqual(keep_disabled.pending_capability_decisions(str(root)), {})
            finally:
                module.chmod(0o644)


class WhatItRefuses(unittest.TestCase):

    def _ref(self, root):
        return keep_disabled.pending_capability_decisions(str(root))[CAP_ID]["decision_ref"]

    def test_a_blank_confirmation_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            before = (root / QUEUE_REL).read_bytes()
            for blank in (None, "", "   ", "\t"):
                with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                    keep_disabled.keep_capability_disabled(
                        str(root), CAP_ID, decision_ref=self._ref(root),
                        operator_confirmation=blank)
            self.assertFalse((root / keep_disabled.DECISIONS_REL).exists())
            self.assertEqual((root / QUEUE_REL).read_bytes(), before)

    def test_the_printed_placeholder_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref=self._ref(root),
                    operator_confirmation=keep_disabled.CONFIRMATION_PLACEHOLDER)
            self.assertFalse((root / keep_disabled.DECISIONS_REL).exists())

    def test_a_multi_line_confirmation_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref=self._ref(root),
                    operator_confirmation="I do not\nwant this back")

    def test_a_stale_decision_ref_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            stale = self._ref(root)
            # The picture moves under the operator between reading it and deciding.
            _write(root, DESCRIPTOR_REL,
                   json.dumps(_descriptor(blast_radius_cap=9999), indent=2) + "\n")
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError) as caught:
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref=stale,
                    operator_confirmation="leave it off")
            self.assertIn("changed", str(caught.exception))
            self.assertFalse((root / keep_disabled.DECISIONS_REL).exists())

    def test_a_missing_decision_ref_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            for absent in (None, "", "  "):
                with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                    keep_disabled.keep_capability_disabled(
                        str(root), CAP_ID, decision_ref=absent,
                        operator_confirmation="leave it off")

    def test_a_capability_with_no_retrial_entry_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[])
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref="anything",
                    operator_confirmation="leave it off")

    def test_a_contract_class_entry_is_not_settleable_here(self):
        # The machine may close a build-time repair ticket. This command is for the CONSENT
        # class only, and a gate-violation entry must not be reachable through it.
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[{
                "mechanism_id": CAP_ID, "kind": "external_write_gate_violation",
                "requested_at": "2026-08-13T12:05:38Z", "status": "pending",
                "writer_relpath": CAP_RELPATH,
            }])
            self.assertNotIn(CAP_ID, keep_disabled.pending_capability_decisions(str(root)))
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref="anything",
                    operator_confirmation="leave it off")

    def test_an_unreadable_queue_refuses_rather_than_reads_as_nothing_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _write(root, QUEUE_REL, "{not json")
            with self.assertRaises(keep_disabled.CapabilityKeepDisabledError):
                keep_disabled.keep_capability_disabled(
                    str(root), CAP_ID, decision_ref="anything",
                    operator_confirmation="leave it off")


# ---------------------------------------------------------------------------
# 4. WHAT IT RECORDS
# ---------------------------------------------------------------------------

class WhatItRecords(unittest.TestCase):

    def test_the_operators_own_words_are_stored_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            words = "No. I don't want the inbox one back at all."
            record = _settle(root, words)
            self.assertEqual(record["operator_confirmation"], words)
            self.assertEqual(record["capability_id"], CAP_ID)
            self.assertEqual(record["schema"], keep_disabled.DECISION_SCHEMA)
            on_disk = json.loads(
                (root / keep_disabled.DECISIONS_REL).read_text(encoding="utf-8"))
            self.assertEqual(on_disk, [record])

    def test_the_record_carries_the_snapshot_it_was_taken_against(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            record = _settle(root)
            self.assertEqual(
                keep_disabled.snapshot_digest(record["authorization_snapshot"]),
                record["authorization_snapshot_sha256"])

    def test_re_deciding_replaces_rather_than_accumulates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root, "first answer")
            # A second decision needs a fresh offer; the first one settled the entry.
            keep_disabled.keep_capability_disabled(
                str(root), CAP_ID,
                decision_ref=keep_disabled.snapshot_digest(
                    keep_disabled.authorization_snapshot(str(root), CAP_ID)),
                operator_confirmation="second answer")
            on_disk = json.loads(
                (root / keep_disabled.DECISIONS_REL).read_text(encoding="utf-8"))
            self.assertEqual(len(on_disk), 1)
            self.assertEqual(on_disk[0]["operator_confirmation"], "second answer")

    def test_the_record_is_valid_json_by_a_real_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = _settle(_project(tmp))
            self.assertEqual(json.loads(json.dumps(record)), record)


# ---------------------------------------------------------------------------
# 5. ★ NOTHING HERE UNPAUSES ANYTHING
# ---------------------------------------------------------------------------

class NothingHereUnpausesAnything(unittest.TestCase):

    def test_the_queue_entry_survives_the_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            mine = [e for e in _queue(root) if e.get("mechanism_id") == CAP_ID]
            self.assertEqual(len(mine), 1, "the entry must never be removed")

    def test_the_pause_marker_survives_a_reconcile_after_the_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            result = lifecycle_state.reconcile_state(str(root), CAP_ID)
            self.assertTrue(result.marker_present)
            self.assertTrue(result.migration_open)
            self.assertFalse(result.accepted)
            self.assertTrue((root / f"{PAUSED_DIR_REL}/{CAP_ID}.pause").exists())
            self.assertTrue((root / f"{PAUSED_DIR_REL}/{CAP_ID}.json").exists())

    def test_the_descriptor_is_never_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            before = (root / DESCRIPTOR_REL).read_bytes()
            _settle(root)
            self.assertEqual((root / DESCRIPTOR_REL).read_bytes(), before)

    def test_a_marker_recording_repaired_causes_still_cannot_be_released(self):
        """The hazard that decided the whole shape. A marker written by an upgrade records
        build-time causes; the operator repairs them; a LATER withdrawal holds it open. If the
        decision removed the entry, ``reconcile_state``'s third branch would run
        ``_pause_release_is_proven`` -- and every recorded cause is repaired, so it would
        RELEASE. Keeping the entry is what makes that unreachable."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            gone = "agents/upkeep/deleted_writer.py"   # repaired by deletion == proven
            _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json", json.dumps({
                "canonical_id": CAP_ID, "mechanism_id": CAP_ID,
                "writer_relpath": CAP_RELPATH, "entrypoint_relpath": None,
                "state": "paused_live_write", "paused_op_kinds": [OP_KIND],
                "paused_at": "2026-08-13T12:05:38Z", "reason": "upgrade found violations",
                "credentials_preserved": True, "migration_status": "pending",
                "violations": [{"path": gone, "kind": "forbidden_import", "line": 1}],
            }, indent=2, sort_keys=True) + "\n")
            # The release WOULD fire if nothing were queued -- proven, not assumed.
            self.assertTrue(lifecycle_state._pause_release_is_proven(root, CAP_ID))
            _settle(root)
            lifecycle_state.reconcile_state(str(root), CAP_ID)
            self.assertTrue((root / f"{PAUSED_DIR_REL}/{CAP_ID}.pause").exists())
            self.assertTrue((root / f"{PAUSED_DIR_REL}/{CAP_ID}.json").exists())

    def test_the_module_references_no_marker_clearing_machinery_in_its_CODE(self):
        """Over the parsed module's identifiers, not its text: a prose reference in a
        docstring explaining WHY the marker is left alone must not fail this, and a real call
        to any of it must."""
        tree = ast.parse(_KEEP_DISABLED_SOURCE.read_text(encoding="utf-8"))
        named = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                named.add(node.id)
            elif isinstance(node, ast.Attribute):
                named.add(node.attr)
            elif isinstance(node, ast.alias):
                named.add(node.name.split(".")[-1])
                if node.asname:
                    named.add(node.asname)
        for forbidden in ("_clear_paused_marker", "_ensure_paused_marker",
                          "PAUSED_MECHANISMS_DIR_REL", "reconcile_state",
                          "revoke_stale_acceptance", "repudiate_acceptance",
                          "accept_capability_for_live_use"):
            self.assertNotIn(forbidden, named, forbidden)

    def test_the_only_file_this_module_writes_is_its_own_decision_store(self):
        """Structural, over the parsed module rather than its text: every atomic write in this
        file targets ``DECISIONS_REL`` and nothing else. A write aimed at the queue or the
        descriptor set could not pass this, whatever it was called."""
        tree = ast.parse(_KEEP_DISABLED_SOURCE.read_text(encoding="utf-8"))
        targets = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "_atomic_write":
                targets.append(ast.dump(node.args[0]))
        self.assertTrue(targets, "no atomic write found -- has the writer been renamed?")
        for dumped in targets:
            self.assertIn("DECISIONS_REL", dumped)
            self.assertNotIn("MIGRATION_QUEUE_REL", dumped)
            self.assertNotIn("DESCRIPTOR_SET_REL", dumped)

    def test_the_only_deletion_in_this_module_is_its_own_write_tempfile(self):
        tree = ast.parse(_KEEP_DISABLED_SOURCE.read_text(encoding="utf-8"))
        owners = []
        for func in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            for node in ast.walk(func):
                if isinstance(node, ast.Attribute) and node.attr in ("unlink", "remove",
                                                                     "rmtree"):
                    owners.append(func.name)
        self.assertEqual(sorted(set(owners)), ["_atomic_write"])


# ---------------------------------------------------------------------------
# 6. A FRESH RE-TRIAL EVENT PUTS THE DECISION BACK IN FRONT OF THE OPERATOR
# ---------------------------------------------------------------------------

class AFreshRetrialEventVoidsTheDecision(unittest.TestCase):

    def test_a_new_event_for_the_same_capability_is_pending_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            self.assertIn(CAP_ID, keep_disabled.settled_capability_decisions(str(root)))
            # A new revocation replaces the entry with a fresh event.
            lifecycle_state._queue_retrial_migration(
                root, CAP_ID, kind=lifecycle_state.RETRIAL_KIND_STALE)
            self.assertNotIn(CAP_ID, keep_disabled.settled_capability_decisions(str(root)))
            self.assertIn(CAP_ID, keep_disabled.pending_capability_decisions(str(root)))

    def test_a_decision_never_binds_to_another_capabilitys_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            settled = keep_disabled.settled_capability_decisions(str(root))
            self.assertEqual(list(settled), [CAP_ID])

    def test_the_decision_survives_a_capability_code_change(self):
        """gpt's corollary: the decision binds to the RE-TRIAL EVENT, never to the code,
        because the capability stays disabled regardless of what the code does next. No
        ongoing hash invalidation exists here, and none is needed."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            _write(root, CAP_RELPATH, CLEAN_SRC + "\n# edited after the decision\n")
            self.assertIn(CAP_ID, keep_disabled.settled_capability_decisions(str(root)))


# ---------------------------------------------------------------------------
# 7. THE OPERATOR'S OWN SURFACE
# ---------------------------------------------------------------------------

class TheOperatorsOwnSurface(unittest.TestCase):

    def test_before_the_decision_the_capability_is_red_and_the_command_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            status = capability_health.overall_status(str(root))
            self.assertIn(CAP_ID, status["red_capabilities"])
            self.assertIn(CAP_ID, status["capability_decision"]["pending"])
            action = status["capability_decision"]["actions"][CAP_ID]
            self.assertIn(keep_disabled.KEEP_DISABLED_ENTRYPOINT_REL, action)
            self.assertEqual(len(action.splitlines()), 1)

    def test_after_the_decision_it_is_no_longer_counted_but_is_still_visibly_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            status = capability_health.overall_status(str(root))
            self.assertNotIn(CAP_ID, status["red_capabilities"])
            self.assertIn(CAP_ID, status["paused_capabilities"])
            self.assertNotIn(CAP_ID, status["capability_decision"]["pending"])
            decided = status["capability_decision"]["decided_off"]
            self.assertEqual([d["capability_id"] for d in decided], [CAP_ID])
            self.assertTrue(decided[0]["operator_confirmation"])

    def test_the_contract_docstring_enumerates_the_value_the_code_produces(self):
        """M-1. `check_capabilities`' own contract listed three health values two lines above
        the code that returns a fourth. Discovered from the CODE, so a fifth value would fail
        this too rather than needing the list updated here."""
        tree = ast.parse(
            (_AGENTS_LIB / "external_write" / "capability_health.py").read_text(
                encoding="utf-8"))
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef) and n.name == "check_capabilities")
        doc = ast.get_docstring(fn) or ""
        produced = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "health" for t in node.targets):
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        produced.add(sub.value)
                    elif isinstance(sub, ast.Name) and sub.id == "HEALTH_OPERATOR_DISABLED":
                        produced.add(capability_health.HEALTH_OPERATOR_DISABLED)
        produced |= {"pending", "identity_conflict"}   # the twin branch's two, set literally
        self.assertTrue(produced)
        for value in sorted(produced):
            self.assertIn(f'"{value}"', doc,
                          f"the contract does not name the {value!r} it can return")

    def test_the_per_capability_record_says_switched_off_not_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            record = [c for c in capability_health.check_capabilities(str(root))
                      if c["capability_id"] == CAP_ID][0]
            self.assertEqual(record["health"], capability_health.HEALTH_OPERATOR_DISABLED)
            self.assertTrue(record["paused"])
            self.assertFalse(record["pending_migration"])
            self.assertIn("off", (record["operator_message"] or "").lower())

    def test_a_real_problem_still_wins_over_the_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            # Scanner-red source: a decided-off capability with a real defect stays RED.
            _write(root, CAP_RELPATH, RED_SRC)
            from external_write import scan as _scan
            self.assertTrue(_scan.scan_paths([root / CAP_RELPATH]),
                            "the fixture must really be scanner-red")
            record = [c for c in capability_health.check_capabilities(str(root))
                      if c["capability_id"] == CAP_ID][0]
            self.assertEqual(record["health"], "red")
            self.assertNotIn(CAP_ID, capability_health.overall_status(
                str(root))["operator_disabled_capabilities"])

    def test_a_repair_ticket_sharing_the_id_still_counts_as_pending(self):
        """The settled skip is scoped to the re-trial family, not to the capability. A
        contract-class repair entry that happens to carry the same ``mechanism_id`` is a
        BUILD-TIME fact the operator's consent decision says nothing about, and it must keep
        the capability red."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            _put_queue(root, _queue(root) + [{
                "mechanism_id": CAP_ID, "kind": "external_write_gate_violation",
                "requested_at": "2026-08-14T00:00:00Z", "status": "pending",
                "writer_relpath": "agents/upkeep/runner.py",
                "reason": "flagged non-conformant with the external-write gate on upgrade",
            }])
            record = [c for c in capability_health.check_capabilities(str(root))
                      if c["capability_id"] == CAP_ID][0]
            self.assertTrue(record["pending_migration"],
                            "somebody else's open repair ticket is not settled by this")
            self.assertEqual(record["health"], "red")

    def test_the_health_command_this_module_advertises_is_the_flag_it_parses(self):
        """The invocation is spelled in the manifest (``lifecycle_state`` names it and cannot
        import ``capability_health``, which imports it). Two files carrying one command is only
        safe if something fails on drift; this is that."""
        self.assertEqual(capability_health.HEALTH_CLI_COMMAND,
                         command_manifest.HEALTH_OVERALL_COMMAND)
        self.assertIn(capability_health.CLI_FLAG_OVERALL,
                      capability_health.HEALTH_CLI_COMMAND.split())
        entry = [e for e in command_manifest.BASELINE_COMMANDS
                 if e.name == "capability_health"][0]
        self.assertTrue(
            capability_health.HEALTH_CLI_COMMAND.startswith(entry.command_prefix))
        # And parsing the command's own tail really does select the composite status.
        options, error = capability_health.parse_health_cli_args(
            capability_health.HEALTH_CLI_COMMAND.split()[2:])
        self.assertIsNone(error, error)
        self.assertTrue(options["overall"])

    def test_an_unreadable_decision_store_never_reads_as_decided(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            _write(root, keep_disabled.DECISIONS_REL, "{not json")
            record = [c for c in capability_health.check_capabilities(str(root))
                      if c["capability_id"] == CAP_ID][0]
            self.assertEqual(record["health"], "red")
            status = capability_health.overall_status(str(root))
            self.assertIn(CAP_ID, status["red_capabilities"])
            self.assertTrue(status["capability_decision"]["read_error"])

    def test_an_unreadable_decision_store_does_not_brick_an_unrelated_capability(self):
        """The other half, and it is the one a mutation probe found. This value is computed
        once per call; folded into every record it turned a capability with nothing to do with
        the store RED. A fail-closed check whose input set is one file must not be able to
        brick a whole project's health read -- and it does not need to, because the empty set
        can only ever remove a red, never add a green."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            _write(root, keep_disabled.DECISIONS_REL, "{not json")
            _write(root, "agents/capabilities/other_capability.py",
                   CLEAN_SRC.replace("demo", "other"))
            by_id = {c["capability_id"]: c
                     for c in capability_health.check_capabilities(str(root))}
            self.assertEqual(by_id["other"]["health"], "green")
            self.assertFalse(by_id["other"]["state_read_error"])
            self.assertEqual(by_id[CAP_ID]["health"], "red")


# ---------------------------------------------------------------------------
# 8. THE COMMAND EXISTS, AND THE MANIFEST PINS THE ONE THAT DOES
# ---------------------------------------------------------------------------

class TheCommandExists(unittest.TestCase):

    def test_the_manifest_entry_names_a_file_that_is_really_there(self):
        entry = [e for e in command_manifest.BASELINE_COMMANDS
                 if e.name == keep_disabled.KEEP_DISABLED_COMMAND_NAME][0]
        self.assertEqual(entry.command_class, command_manifest.LIVE_WRITE)
        self.assertFalse(command_manifest.is_allowlist_eligible(entry))
        # EXISTENCE, not enrolment: the prefix's script path must be a real file.
        script = entry.command_prefix.split()[-1]
        self.assertTrue((_REPO_ROOT / "wizard" / "agents" / "lib" / script.replace(
            "agents/lib/", "", 1)).exists(), script)

    def test_the_command_as_printed_actually_clears_the_pending_decision(self):
        """The cardinal rule, exercised rather than asserted: take the command the operator is
        shown, run it VERBATIM from the project root as a separate process, and check that the
        decision it was printed for is no longer pending afterwards -- and that the capability
        is still switched off."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            # The emitted package, where an operator project really has it.
            (root / "agents" / "lib").mkdir(parents=True, exist_ok=True)
            os.symlink(str(_AGENTS_LIB / "external_write"),
                       str(root / "agents" / "lib" / "external_write"))
            rendered = capability_health.overall_status(
                str(root))["capability_decision"]["actions"][CAP_ID]
            proc = subprocess.run(
                ["/bin/sh", "-c", rendered.replace("python3 ", f"{sys.executable} ", 1)
                 .replace(keep_disabled.CONFIRMATION_PLACEHOLDER, "leave it off please")],
                cwd=str(root), capture_output=True, text=True)
            self.assertEqual(proc.returncode, keep_disabled.EXIT_RECORDED,
                             proc.stdout + proc.stderr)
            after = capability_health.overall_status(str(root))
            self.assertNotIn(CAP_ID, after["capability_decision"]["pending"])
            self.assertNotIn(CAP_ID, after["red_capabilities"])
            self.assertIn(CAP_ID, after["paused_capabilities"])

    def test_the_command_as_printed_refuses_the_untouched_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            (root / "agents" / "lib").mkdir(parents=True, exist_ok=True)
            os.symlink(str(_AGENTS_LIB / "external_write"),
                       str(root / "agents" / "lib" / "external_write"))
            rendered = capability_health.overall_status(
                str(root))["capability_decision"]["actions"][CAP_ID]
            proc = subprocess.run(
                ["/bin/sh", "-c", rendered.replace("python3 ", f"{sys.executable} ", 1)],
                cwd=str(root), capture_output=True, text=True)
            self.assertEqual(proc.returncode, keep_disabled.EXIT_BAD_ARGS,
                             proc.stdout + proc.stderr)
            self.assertFalse((root / keep_disabled.DECISIONS_REL).exists())

    def test_the_rendered_command_is_one_physical_line(self):
        rendered = keep_disabled.keep_disabled_command(CAP_ID, decision_ref="abc")
        self.assertEqual(len(rendered.splitlines()), 1)
        self.assertIn(keep_disabled.CONFIRMATION_PLACEHOLDER, rendered)

    def test_the_module_is_enrolled_where_an_emitted_project_gets_it(self):
        from agent_emitter import _EXTERNAL_WRITE_LIB_FILES
        self.assertIn("capability_keep_disabled.py", _EXTERNAL_WRITE_LIB_FILES)
        self.assertIn("capability_keep_disabled.py", zones.SEALED_KERNEL_MODULE_PATHS)


# ---------------------------------------------------------------------------
# 9. THE TWO SHIPPED SENTENCES
# ---------------------------------------------------------------------------

class TheAllClearIsNeverGivenOverASwitchedOffCapability(unittest.TestCase):
    """★ The regression this task introduced, and the invariant it restores.

    Before the keep-disabled exit, ``paused`` implied non-green implied a member of ``red``,
    so ``normal_status_allowed`` was already False over any switched-off capability without
    anything naming it. Dropping ``operator_disabled`` out of ``red`` broke that chain
    SILENTLY: a project with a capability the operator had decided to leave off reported
    ``overall: green`` and ``normal_status_allowed: True``.

    Two questions had been conflated. "Is anything WAITING on the operator?" -- which a
    settled decision really does answer no, and which is what this exit is for. And "may an
    agent say everything is running NORMALLY?" -- which a settled decision does not touch,
    because the capability is still off. The emitted orientation prose already said so in
    those words; the code did not.

    The real-data run could not have caught this: on that estate four open bespoke-writer
    entries hold ``normal_status_allowed`` False for an unrelated reason, so the True case was
    never exercised there. A fixture reaches it in one line.

    ★ 2026-12-30, by the maintainer's decision: a DECIDED-off capability no longer withholds the
    all-clear, because doing so left a real project permanently red with nothing for anyone to do.
    What the invariant protects is that it is never SILENT, so it must be named beside the
    all-clear. An UNDECIDED one still withholds it."""

    def test_a_settled_decision_does_not_buy_a_SILENT_all_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            status = capability_health.overall_status(str(root))
            self.assertIn(CAP_ID, status["paused_capabilities"])
            self.assertIn(CAP_ID, status["operator_disabled_capabilities"])
            self.assertTrue(status["normal_status_allowed"], status)
            self.assertEqual(status["settled_exceptions"]["switched_off_by_choice"], [CAP_ID])
            self.assertIn(CAP_ID, status["settled_exceptions"]["statement"],
                          "an all-clear that does not name what is off is the regression")

    def test_a_settled_capability_stays_off_when_its_pause_marker_is_GONE(self):
        """★ The verdict must rest on the OPERATOR'S DECISION, never on a marker file.

        The verdict arm for a switched-off capability required BOTH a settled decision and a
        pause marker on disk. The decision record is already the authority -- it is read from
        the operator's own decision store -- so conjoining it with marker presence made a
        file the co-author of a fact it does not own.

        WHY IT MATTERS NOW rather than being tidiness: the adopted consent-release design
        stops writing a pause marker for a hold that is purely about a lapsed approval. The
        moment that lands, a capability the operator has decided to leave off has a settled
        decision and NO marker -- and this arm would fall through to the last one, which
        reads ``green`` because nothing is paused and the settled decision already cleared
        the pending-migration signal.

        Reproduced on real operator data before this test was written: a capability settled
        off with its markers removed reported ``health='green'``, while a still-paused
        sibling in the same run reported ``red``. So the state is reachable and the sibling
        is the control.

        A capability that is OFF is not GREEN, whatever is or is not on disk beside it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            for suffix in (".pause", ".json"):
                (root / PAUSED_DIR_REL / f"{CAP_ID}{suffix}").unlink()
            # ★ ASSERTED AT `check_capabilities`, NOT `overall_status`, AND THE REASON IS A
            # FINDING. `overall_status` is a WRITE path: it RE-CREATES the pause marker it
            # then reads, so it reports `red` here no matter what this arm decides -- which
            # would make an assertion there pass for a reason that has nothing to do with the
            # guard. The verdict arm under test lives in `check_capabilities`, so that is
            # where it is measured. The re-create is pinned separately below.
            rows = capability_health.check_capabilities(str(root))
            rows = rows if isinstance(rows, list) else rows.get("capabilities", [])
            row = next(r for r in rows if r["capability_id"] == CAP_ID)
            # Precondition, asserted rather than assumed: the marker really is gone, so a pass
            # cannot be the old `paused`-conjunct arm answering.
            self.assertFalse(row["paused"],
                             "precondition failed -- the marker is still being seen")
            self.assertEqual(row["health"], capability_health.HEALTH_OPERATOR_DISABLED,
                             "a capability the operator switched off is not GREEN")

    def test_the_status_surface_RE_CREATES_the_marker_and_that_is_pinned(self):
        """CHARACTERISATION, not an endorsement. `overall_status` is a write path that
        re-ensures the pause marker, so removing a marker and reading that surface tells you
        nothing about the verdict arm above -- it tells you the self-heal ran.

        Pinned because the consent-release design had to survive this: a release that clears a
        marker which a subsequent status read puts straight back is not a release. If this test
        ever fails, the self-heal changed and the release design must be re-checked against it.

        ★ AND THE DESIGN HAS SINCE LANDED, so read this test for what it now asserts. The
        self-heal was NOT removed -- it exists for a real crash-safety reason. What changed is
        that the branch it reaches consults the composed release decision before re-asserting,
        so the marker still comes back HERE (this fixture settles a keep-disabled decision and
        records no re-approval request, so nothing authorises a release) and does NOT come back
        for a capability whose operator has asked and whose posture permits. That second half
        is asserted in `test_capability_reapproval`, at this same `overall_status` surface. The
        two tests are the two sides of one branch and neither is complete alone."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            pdir = root / PAUSED_DIR_REL
            for suffix in (".pause", ".json"):
                (pdir / f"{CAP_ID}{suffix}").unlink()
            self.assertEqual(sorted(p.name for p in pdir.iterdir()), [],
                             "precondition failed -- the markers are still on disk")
            capability_health.overall_status(str(root))
            self.assertNotEqual(sorted(p.name for p in pdir.iterdir()), [],
                                "the status surface no longer re-creates the marker -- the "
                                "consent-release design must be re-checked against that")

    def test_and_nothing_is_reported_as_waiting_on_the_operator(self):
        """The other half, and both must hold at once or the exit is pointless: the all-clear
        is withheld AND there is nothing left for the operator to do about it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp)
            _settle(root)
            status = capability_health.overall_status(str(root))
            self.assertEqual(status["red_capabilities"], [])
            self.assertEqual(status["capability_decision"]["pending"], [])
            self.assertEqual(status["orphaned_runs"], [])

    def test_a_project_with_nothing_paused_still_reaches_the_all_clear(self):
        """The conjunct must not brick the ordinary case: a healthy project with no pause and
        no queue still gets its green."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(tmp, entries=[], marker=False)
            status = capability_health.overall_status(str(root))
            self.assertEqual(status["paused_capabilities"], [])
            self.assertTrue(status["normal_status_allowed"], status)
            self.assertEqual(status["overall"], "green")


class TheEmittedProseMatchesWhatTheStatusMeans(unittest.TestCase):
    """The typed status is only as useful as the standing instruction that relays it. These
    pin the two precedence-bearing surfaces against the object they describe."""

    _WIZARD = _REPO_ROOT / "wizard"

    def _text(self, relpath):
        return (self._WIZARD / relpath).read_text(encoding="utf-8")

    def test_the_session_start_instruction_names_the_fields_carrying_the_nuance(self):
        for relpath in ("templates/root/CLAUDE.md", "skills/orientation.md"):
            text = self._text(relpath)
            self.assertIn("operator_disabled_capabilities", text, relpath)
            self.assertIn("capability_decision", text, relpath)

    #: The two session-start surfaces whose instruction outranks everything else the agent
    #: reads. Declared once; every assertion below sweeps both.
    _PRECEDENCE_SURFACES = ("templates/root/CLAUDE.md", "skills/orientation.md")

    def test_neither_surface_still_claims_a_pause_lifts_on_rebuild_and_re_accept(self):
        """I-2: the falsity corrected in `lifecycle_state` survived verbatim in the more
        precedence-bearing copy — a capability the operator decided to leave off does not come
        back on a rebuild."""
        for relpath in self._PRECEDENCE_SURFACES:
            self.assertNotIn("switched off until rebuilt + re-accepted", self._text(relpath),
                             relpath)

    def test_neither_surface_forbids_stating_the_route_that_really_exists(self):
        """N-1. The I-2 correction replaced one over-broad universal with its mirror image: an
        UNQUALIFIED "never tell the operator a switched-off capability comes back once it is
        rebuilt and re-accepted", justified by two cases only. For a capability safe-paused by
        a gate violation that route is real — it is the stated purpose of
        `rebuild-paused-capability.md`, the first bullet of `add-capability.md`, and the
        frozen refusal in `write_gate.py` — so the highest-precedence instruction was
        forbidding the agent from stating a true way back.

        Asserted as ABSENCE OF THE UNIVERSAL plus PRESENCE OF THE POSITIVE CASE, because
        absence alone would also pass on a file that simply said nothing."""
        for relpath in self._PRECEDENCE_SURFACES:
            text = self._text(relpath)
            for universal in ("Never tell the operator a switched-off capability comes back "
                              "once it is rebuilt and re-accepted",
                              "Do not tell the operator a switched-off capability will come "
                              "back once it is rebuilt and re-accepted"):
                self.assertNotIn(universal, text, relpath)
            self.assertIn("depends on", text, relpath)
            self.assertIn("rebuild-paused-capability", text, relpath)
            self.assertIn("fresh trial and a fresh approval", text, relpath)

    def test_neither_surface_asserts_the_refused_trial_as_a_universal(self):
        """N-1b, and it is the sharper half: both new sentences also asserted "the trial a
        fresh approval needs is a write the switch-off refuses" AS A UNIVERSAL — falsified by
        exactly the empty-``paused_op_kinds`` shape whose universal M-2 forced out of
        `lifecycle_state` IN THE SAME COMMIT. The mistake was retracted from one surface and
        written into two higher-precedence ones at once. Re-measured here rather than argued,
        and then asserted as the absence of the clause."""
        self.assertEqual(
            write_gate._load_capability_holds(
                str(self._empty_op_kinds_marker_dir())).all_op_kinds,
            frozenset(),
            "a marker recording no paused_op_kinds blocks nothing, so 'the pause refuses the "
            "trial' cannot be stated universally")
        for relpath in self._PRECEDENCE_SURFACES:
            text = self._text(relpath)
            for universal in ("is itself a write that the switch-off refuses",
                              "is a write the switch-off refuses"):
                self.assertNotIn(universal, text, relpath)
            self.assertIn("pause record blocks", text, relpath)

    def _empty_op_kinds_marker_dir(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json",
               json.dumps({"mechanism_id": CAP_ID, "paused_op_kinds": []}) + "\n")
        return root / PAUSED_DIR_REL

    def test_the_skills_do_not_read_a_queue_entry_as_proof_of_outstanding_work(self):
        """I-3: the entry is retained on purpose (removing it would unpause), so an entry's
        presence stops being evidence that anything is waiting. Both queue-reading skills must
        say so and must name the field that decides it."""
        for relpath in ("skills/rebuild-paused-capability.md", "skills/add-capability.md"):
            text = self._text(relpath)
            self.assertIn("operator_disabled_capabilities", text, relpath)
            self.assertIn(capability_health.HEALTH_CLI_COMMAND, text, relpath)

    def test_no_build_side_identifier_reached_the_public_subtree(self):
        """These four files are all under the public `wizard/` subtree."""
        import re
        pattern = re.compile(r"ADR-\d{4}|F-[A-Z0-9]+-\d|IDQ-\d{3}|S2\.\d{2}|AR-\d{3}")
        for relpath in ("templates/root/CLAUDE.md", "skills/orientation.md",
                        "skills/rebuild-paused-capability.md", "skills/add-capability.md"):
            self.assertIsNone(pattern.search(self._text(relpath)), relpath)


class TheTwoShippedSentences(unittest.TestCase):
    """One of them already offered keep-disabled and the mechanism did not deliver it; the
    other offered no such option at all. Both also named the re-trial route as the way back,
    which the pause refuses (pinned at the top of this file)."""

    def test_both_name_a_command_that_leads_to_the_decision(self):
        for text in (lifecycle_state.STALENESS_RETRIAL_NEXT_STEP,
                     lifecycle_state.REPUDIATION_RETRIAL_NEXT_STEP):
            self.assertIn(capability_health.HEALTH_CLI_COMMAND, text)

    def test_neither_promises_the_trial_route_works_from_here(self):
        for text in (lifecycle_state.STALENESS_RETRIAL_NEXT_STEP,
                     lifecycle_state.REPUDIATION_RETRIAL_NEXT_STEP):
            self.assertNotIn("trial_executor.py", text)
            self.assertNotIn("copy-run trial", text)

    def test_neither_makes_a_UNIVERSAL_claim_about_what_cannot_lift_the_pause(self):
        """M-2. The first version of this sentence ended "which nothing in this version can do
        for you", asserted from one measured case. It is false for a capability whose module
        carries no module-level ``OP_KIND`` literal: the marker then records an EMPTY
        ``paused_op_kinds``, and the gate's paused branch is a membership test against that
        set, so it refuses nothing. Measured directly below rather than argued -- the same
        over-reach as the trial-route claim this sentence exists to correct."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, CAP_RELPATH, '"""No OP_KIND literal."""\n\n\ndef describe():\n'
                                      '    return "demo"\n')
            self.assertEqual(lifecycle_state._resolve_op_kinds(root, CAP_ID), [],
                             "a module with no OP_KIND literal must yield no op_kinds")
            marker_dir = root / PAUSED_DIR_REL
            _write(root, f"{PAUSED_DIR_REL}/{CAP_ID}.json",
                   json.dumps({"mechanism_id": CAP_ID, "paused_op_kinds": []}) + "\n")
            self.assertEqual(write_gate._load_capability_holds(str(marker_dir)).all_op_kinds,
                             frozenset(),
                             "such a marker contributes nothing to the paused set")
        for text in (lifecycle_state.STALENESS_RETRIAL_NEXT_STEP,
                     lifecycle_state.REPUDIATION_RETRIAL_NEXT_STEP):
            self.assertNotIn("nothing in this version can do", text)

    def test_the_keep_disabled_outcome_is_offered_by_both(self):
        for text in (lifecycle_state.STALENESS_RETRIAL_NEXT_STEP,
                     lifecycle_state.REPUDIATION_RETRIAL_NEXT_STEP):
            self.assertIn("off", text.lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class TheKeepDisabledOfferIsNotPresentedAgainstAStandingOppositeDecision(unittest.TestCase):
    """The offer to settle a capability OFF must not be a way to sidestep an unresolved conflict.

    ★ 2026-12-30, by the maintainer's decision: it IS now offered to an operator who asked to earn
    the capability back. Withholding it removed their ability to change their mind; the conflict
    that taking it creates can be settled now, which it could not when this was written.

    THIS IS THE OTHER HALF OF HOW BOTH RECORDS CAME TO BIND AT ONCE. One surface reported a
    capability switched off while another cleared its marker on the strength of a re-approval
    request -- and the offer that produced the first record was still being presented to a
    capability that had already made the second. Suppressing it at the PRODUCER rather than at a
    call site is deliberate: the offer carries the paste-ready command, so every consumer of it
    must get the same filtered set or the next consumer re-opens the gap.

    THE ELIGIBLE SET IS POSITIVE, and the standing rule is why: a denylist of states that
    suppress the offer would make every state invented later eligible by default.
    """

    def setUp(self):
        from external_write import capability_keep_disabled as kd
        from external_write import operator_decision_log as odl
        self.kd, self.odl = kd, odl
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig = kd.pending_capability_decisions
        self._orig_reduce = odl.decision_for

    def _reducer_says(self, status):
        from external_write import operator_decision_log as odl
        def fake(project_root, capability_id, **kw):
            return odl.OperatorDecisionView(
                status=status, capability_id=capability_id,
                envelope_status=odl.STATUS_OK)
        odl.decision_for = fake
        self.addCleanup(lambda: setattr(odl, "decision_for", self._orig_reduce))

    def _one_raw_offer(self):
        """One offer, injected at the seam the filter wraps, so this class tests the FILTER and
        not the offer builder's own inputs (which have their own tests)."""
        return {"alpha": {"command": "python3 ... --capability alpha", "entry": {}}}

    def test_the_offer_SURVIVES_when_nothing_opposes_it(self):
        """POSITIVE CONTROL FIRST. Without this every emptiness below proves nothing."""
        self._reducer_says(self.odl.DECISION_NONE)
        kept = self.kd.filter_offers_against_standing_decisions(
            str(self.root), self._one_raw_offer())
        self.assertEqual(set(kept), {"alpha"})

    def test_the_offer_SURVIVES_for_a_capability_asking_to_re_approve(self):
        self._reducer_says(self.odl.DECISION_REAPPROVAL_REQUESTED)
        raw = self._one_raw_offer()
        self.assertTrue(raw, "fixture premise")
        kept = self.kd.filter_offers_against_standing_decisions(str(self.root), raw)
        self.assertEqual(set(kept), set(raw))

    def test_the_offer_is_SUPPRESSED_while_a_conflict_stands(self):
        """Otherwise the offer is a way to settle one direction without resolving the conflict
        the operator was asked to settle."""
        self._reducer_says(self.odl.DECISION_CONFLICT)
        kept = self.kd.filter_offers_against_standing_decisions(
            str(self.root), self._one_raw_offer())
        self.assertEqual(kept, {})

    def test_the_offer_is_SUPPRESSED_when_the_decision_cannot_be_established(self):
        """Fail-closed: recording a decision against a state we cannot read is how a second
        binding record gets created."""
        self._reducer_says(self.odl.DECISION_UNREADABLE)
        kept = self.kd.filter_offers_against_standing_decisions(
            str(self.root), self._one_raw_offer())
        self.assertEqual(kept, {})

    def test_the_offer_SURVIVES_a_decision_that_stopped_binding(self):
        """The operator genuinely owes a decision again here, so hiding the offer would hide
        work rather than prevent a conflict."""
        self._reducer_says(self.odl.DECISION_REDECISION_REQUIRED)
        kept = self.kd.filter_offers_against_standing_decisions(
            str(self.root), self._one_raw_offer())
        self.assertEqual(set(kept), {"alpha"})

    def test_the_offer_SURVIVES_when_the_log_is_not_established_yet(self):
        """★ THIS STATE IS UNREACHABLE THROUGH THE READER, AND SAYING SO IS THE POINT.

        This test passes only because it substitutes the reader. On the real path
        ``decision_for`` NEVER returns ``not_established``: when the log is absent it falls
        through to the read-only legacy projection, which always answers with a real decision
        state. So this asserts a defence-in-depth branch, not live coverage, and the class below
        pins the unreachability itself so a change to the reader surfaces as a failure rather
        than as a quietly re-activated branch."""
        self._reducer_says(self.odl.DECISION_NOT_ESTABLISHED)
        kept = self.kd.filter_offers_against_standing_decisions(
            str(self.root), self._one_raw_offer())
        self.assertEqual(set(kept), {"alpha"})

    def test_the_eligible_set_is_a_POSITIVE_frozenset(self):
        """A denylist would make every state invented later eligible by default."""
        eligible = self.kd.OFFER_ELIGIBLE_DECISION_STATES
        self.assertIsInstance(eligible, frozenset)
        self.assertIn(self.odl.DECISION_REAPPROVAL_REQUESTED, eligible)
        self.assertNotIn(self.odl.DECISION_KEEP_DISABLED, eligible)
        self.assertNotIn(self.odl.DECISION_CONFLICT, eligible)
        self.assertNotIn(self.odl.DECISION_UNREADABLE, eligible)


class WhatTheDecisionReaderCanActuallyRETURNIsMeasured(unittest.TestCase):
    """The eligible set above is only meaningful over the states the reader can produce.

    Enumerated by RUNNING the reader on real paths rather than by reading its branches, because
    "which values can reach this predicate" is a question about behaviour and a branch that looks
    live can be shadowed by an earlier one -- which is exactly what happened here.
    """

    def _reader_states_on_real_paths(self):
        from external_write import operator_decision_log as odl
        seen = set()
        with tempfile.TemporaryDirectory() as d:                     # nothing at all
            seen.add(odl.decision_for(d, "alpha").status)
        with tempfile.TemporaryDirectory() as d:                     # established, empty
            odl.establish_log(d, initial_events=[])
            seen.add(odl.decision_for(d, "alpha").status)
        with tempfile.TemporaryDirectory() as d:                     # log exists, broken
            p = Path(d) / odl.LOG_REL
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{not json", encoding="utf-8")
            seen.add(odl.decision_for(d, "alpha").status)
        return seen

    def test_the_reader_never_returns_not_established(self):
        """The log-absent state is always overridden by the legacy projection. If this test ever
        fails, the reader changed and the eligible set's unreachable member became LIVE -- read
        its comment before deciding that is fine."""
        from external_write import operator_decision_log as odl
        seen = self._reader_states_on_real_paths()
        self.assertNotIn(odl.DECISION_NOT_ESTABLISHED, seen)
        self.assertTrue(seen, "POSITIVE CONTROL: the probe must observe SOME state")

    def test_a_decision_that_stopped_binding_IS_reachable(self):
        """The other surprising member of the eligible set, asserted reachable rather than
        assumed -- an eligible state nothing can produce is dead configuration."""
        from external_write import operator_decision_log as odl
        with tempfile.TemporaryDirectory() as d:
            odl.establish_log(d, initial_events=[{
                "kind": odl.EVENT_BEGIN_REAPPROVAL, "capability_id": "alpha",
                "retrial_cycle_id": "cyc-1", "authorization_snapshot_sha256": "a" * 64,
                "operator_confirmation": "want it back"}])
            view = odl.decision_for(d, "alpha", current_snapshot_sha256="b" * 64)
        self.assertEqual(view.status, odl.DECISION_REDECISION_REQUIRED)

    def test_a_CONFLICT_is_reachable_on_the_LEGACY_path_every_installed_project_is_on(self):
        """So the suppression is not theoretical: it fires on the population that exists today."""
        from external_write import operator_decision_log as odl
        from external_write import capability_keep_disabled as kd
        from external_write import capability_reapproval as ra
        orig = (kd.settled_capability_decisions, ra.reapproval_requests)
        try:
            kd.settled_capability_decisions = lambda r: {"alpha": {"s": "kd"}}
            ra.reapproval_requests = lambda r: {"alpha": {"s": "ra"}}
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(odl.decision_for(d, "alpha").status, odl.DECISION_CONFLICT)
        finally:
            kd.settled_capability_decisions, ra.reapproval_requests = orig


class TheOfferBUILDERActuallyAPPLIESTheFilter(unittest.TestCase):
    """★ THE FILTER EXISTING AND THE PRODUCER CALLING IT ARE TWO DIFFERENT CLAIMS.

    Written because a mutation removing the filter's application at the producer's return SURVIVED
    the whole suite: every test above drove the filter FUNCTION directly, so the wiring was
    unpinned. A mechanism that is correct and uncalled is the shape this package has a hard
    invariant against, and testing the function while leaving its one call site unasserted is how
    that shape survives review.

    So this drives the real ``pending_capability_decisions`` against a real queue entry, and
    substitutes only the two things whose own behaviour is tested elsewhere: the authorization
    snapshot builder (which legitimately refuses a capability with no module on disk, so without
    this no offer would be built at all and the filter could not be observed) and the decision
    reader (whose per-state answers are pinned in its own suite).
    """

    def setUp(self):
        from external_write import capability_keep_disabled as kd
        from external_write import operator_decision_log as odl
        self.kd, self.odl = kd, odl
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        q = self.root / "agents" / "handoffs" / "pending_migrations.json"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text(json.dumps([{
            "mechanism_id": "alpha", "kind": "acceptance_repudiated",
            "requested_at": "2026-08-01T00:00:00Z",
        }]), encoding="utf-8")
        self._orig = (kd.authorization_snapshot, kd.settled_capability_decisions,
                      odl.decision_for)
        self.addCleanup(self._restore)
        kd.authorization_snapshot = lambda root, cap: {"capability_id": cap, "retrial_event": {}}
        kd.settled_capability_decisions = lambda root: {}

    def _restore(self):
        (self.kd.authorization_snapshot, self.kd.settled_capability_decisions,
         self.odl.decision_for) = self._orig

    def _reader_says(self, status):
        odl = self.odl
        self.odl.decision_for = lambda project_root, capability_id, **kw: \
            odl.OperatorDecisionView(status=status, capability_id=capability_id,
                                     envelope_status=odl.STATUS_OK)

    def test_the_REAL_producer_builds_an_offer_when_nothing_opposes_it(self):
        """POSITIVE CONTROL FIRST -- and here it is load-bearing twice over: it proves the queue
        entry is one the real predicate accepts AND that the substitutions did not break the
        builder. Without it the suppression below could mean "nothing was ever built"."""
        self._reader_says(self.odl.DECISION_NONE)
        offers = self.kd.pending_capability_decisions(str(self.root))
        self.assertEqual(set(offers), {"alpha"})
        self.assertTrue(offers["alpha"]["command"], "the offer must carry its paste-ready command")

    def test_the_REAL_producer_KEEPS_the_offer_against_a_standing_reapproval(self):
        self._reader_says(self.odl.DECISION_REAPPROVAL_REQUESTED)
        self.assertEqual(len(self.kd.pending_capability_decisions(str(self.root))), 1)

    def test_the_REAL_producer_SUPPRESSES_the_offer_while_a_conflict_stands(self):
        self._reader_says(self.odl.DECISION_CONFLICT)
        self.assertEqual(self.kd.pending_capability_decisions(str(self.root)), {})

    def test_the_REAL_producer_SUPPRESSES_the_offer_when_the_state_is_unreadable(self):
        self._reader_says(self.odl.DECISION_UNREADABLE)
        self.assertEqual(self.kd.pending_capability_decisions(str(self.root)), {})
