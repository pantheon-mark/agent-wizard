"""Deriving a hold ledger for a project that only has MARKERS.

The line this file holds: **the bootstrap refuses rather than understating.** A ledger that
records fewer holds than the markers do would be fail-open at a write-authorizing surface, and
because the gate unions the ledger WITH the markers, refusing costs nothing -- the project is
refused exactly as it is today.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import hold_ledger as hl  # noqa: E402
from external_write import lifecycle_state as ls  # noqa: E402
from external_write import durable_write as dw  # noqa: E402

CONSENT_ENTRY = {"mechanism_id": "alpha", "kind": "acceptance_stale", "status": "pending"}
INTEGRITY_ENTRY = {"mechanism_id": "beta", "kind": "external_write_gate_violation",
                   "status": "pending", "writer_relpath": "agents/x.py"}


class BootstrapBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.markers = self.root / ls.PAUSED_MECHANISMS_DIR_REL
        self.markers.mkdir(parents=True, exist_ok=True)

    def _marker(self, capability_id, op_kinds=("k1",), declared=None, raw=None,
                provenance=None):
        """``provenance`` is the marker's OWN cause evidence, and it is the axis a hold's class
        is now taken from -- ``None`` means the marker declares no cause at all.

        ★ IT USED TO BE ABSENT ENTIRELY, and that is why several tests in this file were named
        for a class their fixture could not produce. `_marker("alpha")` wrote no ``reason`` and no
        integrity fields, so a test called "a consent marker becomes a CONSENT hold" was in fact
        asserting that a marker with NO evidence takes its class from a QUEUE LOOKUP ON ITS
        OWNER -- the defect, encoded as a passing test. The fixture and the code were consistent
        and wrong together. Pass ``provenance="consent"`` or ``"integrity"`` to build a marker
        that really carries what the test's name says.
        """
        p = self.markers / f"{capability_id}.json"
        if raw is not None:
            p.write_text(raw, encoding="utf-8")
            return p
        body = {"canonical_id": capability_id if declared is None else declared,
                "mechanism_id": capability_id, "paused_op_kinds": list(op_kinds),
                "state": "paused_live_write"}
        if provenance == "consent":
            # The consent path's own declared reason, read off the module that writes it.
            body["reason"] = ls.CONSENT_PAUSE_REASON
        elif provenance == "integrity":
            # The upgrade-time integrity writers' four structural fields, quantified over the
            # DECLARED set rather than hand-listed, so a field added to the declaration is
            # covered here without editing this fixture.
            from external_write import hold_classification as _hc
            for field in sorted(_hc.MARKER_INTEGRITY_PROVENANCE_FIELDS):
                body[field] = "x"
            body["reason"] = "external-write gate violation detected on upgrade"
        elif provenance is not None:
            raise AssertionError(f"unknown provenance shape {provenance!r}")
        p.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
        return p

    def _view(self):
        return hl.active_holds(str(self.root))


class ItDerivesHolds(BootstrapBase):

    def test_a_consent_marker_becomes_a_CONSENT_hold_with_the_queue_as_its_evidence(self):
        """The marker now really is a consent marker -- it carries this path's own declared
        reason. The queue entry is still required (a marker may not be the sole authority for
        the dischargeable class) and is still the hold's recorded EVIDENCE; what it no longer
        does is decide the class."""
        self._marker("alpha", op_kinds=("k1", "k2"), provenance="consent")
        report = ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        self.assertTrue(report["created"], report["reason"])
        v = self._view()
        self.assertEqual(v.status, hl.STATUS_OK, v.reason)
        self.assertEqual(len(v.holds), 1)
        h = v.holds[0]
        self.assertEqual(h.capability_id, "alpha")
        self.assertEqual(h.hold_class, hl.HOLD_CONSENT)
        self.assertEqual(h.op_kinds, frozenset({"k1", "k2"}))
        self.assertTrue(h.cause_evidence, "the hold carries no evidence")

    def test_an_integrity_marker_becomes_an_INTEGRITY_hold(self):
        """An integrity marker is one carrying the upgrade writers' structural provenance --
        not one whose OWNER happens to have an integrity queue entry."""
        self._marker("beta", provenance="integrity")
        ls.bootstrap_hold_ledger(self.root, [INTEGRITY_ENTRY])
        self.assertEqual(self._view().holds[0].hold_class, hl.HOLD_INTEGRITY)

    def test_a_marker_with_NO_queue_entry_becomes_UNKNOWN_not_consent(self):
        """★ The class that refuses and that no consent trial can release. Guessing `consent`
        here would invent a releasable state out of missing evidence."""
        self._marker("orphan")
        ls.bootstrap_hold_ledger(self.root, [])
        h = self._view().holds[0]
        self.assertEqual(h.hold_class, hl.HOLD_UNKNOWN,
                         "a pause with no recorded cause was guessed to be releasable")

    def test_several_markers_become_several_holds_each_with_its_own_class(self):
        self._marker("alpha", provenance="consent")
        self._marker("beta", provenance="integrity")
        ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY, INTEGRITY_ENTRY])
        got = {h.capability_id: h.hold_class for h in self._view().holds}
        self.assertEqual(got, {"alpha": hl.HOLD_CONSENT, "beta": hl.HOLD_INTEGRITY})

    def test_the_derived_holds_appear_in_the_union_the_gate_reads(self):
        self._marker("alpha", op_kinds=("k1",))
        ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        self.assertIn("k1", hl.union_op_kinds(self._view()))


class ItREFUSESRatherThanUnderstating(BootstrapBase):

    def _refused(self, because):
        report = ls.bootstrap_hold_ledger(self.root, [])
        self.assertFalse(report["created"], because)
        self.assertEqual(report["holds"], 0, "it wrote holds while reporting refusal")
        self.assertFalse((self.root / hl.LEDGER_REL).exists(),
                         "a refused bootstrap created the ledger")
        return report

    def test_an_UNATTRIBUTED_marker_aborts_the_whole_bootstrap(self):
        """Such a marker holds EVERY capability and a hold record has to name one. There is no
        faithful single hold to write, so nothing is written."""
        self._marker("alpha")
        (self.markers / "mystery.json").write_text(
            json.dumps({"paused_op_kinds": ["k9"]}), encoding="utf-8")
        r = self._refused("an unattributed marker did not abort the bootstrap")
        self.assertIn("declares no capability", r["reason"])

    def test_a_MALFORMED_marker_aborts_the_whole_bootstrap(self):
        self._marker("alpha")
        self._marker("broken", raw="{not json")
        r = self._refused("a malformed marker did not abort the bootstrap")
        self.assertIn("could not be read as a whole", r["reason"])

    def test_a_MIS_STAMPED_marker_aborts_it_too(self):
        """The gate loader's corroborated-only rule, inherited rather than re-implemented: a
        marker whose declared id disagrees with its filename is corrupt."""
        self._marker("alpha", declared="a_completely_different_capability")
        self._refused("a mis-stamped marker did not abort the bootstrap")

    def test_it_REFUSES_when_a_ledger_already_exists(self):
        self._marker("alpha")
        ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        before = (self.root / hl.LEDGER_REL).read_text(encoding="utf-8")
        report = ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        self.assertFalse(report["created"])
        self.assertIn("already exists", report["reason"])
        self.assertEqual((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"), before,
                         "a second bootstrap changed the ledger")

    def test_a_marker_that_names_NO_OPERATION_KIND_writes_nothing(self):
        """A reachable state, verified rather than assumed: the marker loader keeps the owner with
        an EMPTY kind set (``scoped={'alpha': frozenset()}``), so the derivation loop skips it and
        there is nothing to record. Added after a mutation of the refusal SURVIVED -- cause (a),
        an uncovered reachable branch, not a second guard covering the same case.
        """
        self._marker("alpha", op_kinds=())
        report = self._refused("a marker naming no operation kind still wrote a hold")
        self.assertIn("no operation kind", report["reason"])

    def test_no_markers_at_all_writes_nothing_and_says_so(self):
        report = ls.bootstrap_hold_ledger(self.root, [])
        self.assertFalse(report["created"])
        self.assertIn("no pause markers", report["reason"])



class APartialBootstrapMustBeIMPOSSIBLE(BootstrapBase):
    """A bootstrap either completes or writes nothing. There is no third outcome.

    WHY THIS CLASS EXISTS. The bootstrap's own contract is that it REFUSES rather than
    understating, because a ledger recording fewer holds than the markers do is fail-open at a
    write-authorizing surface. A bootstrap that writes some holds and then fails produces exactly
    that understating ledger -- and because the create path deliberately never merges into a log
    whose head it did not read, the incomplete ledger can never afterwards be completed. So the
    partial outcome is PERMANENT, and it is the one outcome the contract forbids.
    """

    CAPS = ("alpha", "beta", "gamma")

    def _markers_for_all(self):
        for cap in self.CAPS:
            self._marker(cap, op_kinds=("k-%s" % cap,))

    def _fail_on_nth_write(self, n):
        """Make the n-th ledger write raise. Returns the real function so a caller can restore it
        at a point of its own choosing rather than only at cleanup."""
        real = hold_ledger_atomic_write = hl._atomic_write
        state = {"calls": 0}

        def fake(path, text):
            state["calls"] += 1
            if state["calls"] == n:
                raise OSError("injected failure on ledger write #%d" % n)
            return real(path, text)

        hl._atomic_write = fake
        self.addCleanup(lambda: setattr(hl, "_atomic_write", real))
        return real, state

    def test_every_injection_point_leaves_the_ledger_COMPLETE_or_ABSENT_never_PARTIAL(self):
        """The invariant, asserted at every point a commit could fail.

        Three markers, so an implementation that appends once per capability performs three
        separate writes. Injecting at write #1 leaves nothing, which is already correct. Injecting
        at #2 or #3 leaves an UNDERSTATING ledger that the create path can never complete -- which
        is what this test forbids.
        """
        pristine = hl._atomic_write
        for n in (1, 2, 3):
            # RESET AT THE TOP, NOT THE BOTTOM. A failing assertion raises, so any teardown
            # placed after it is skipped and the next iteration inherits the previous one's
            # ledger -- which produced a contaminated "1 of 3 holds, 0 writes attempted" red
            # the first time this test was written.
            hl._atomic_write = pristine
            for stale in self.markers.glob("*.json"):
                stale.unlink()
            led = self.root / hl.LEDGER_REL
            if led.exists():
                led.unlink()
            with self.subTest(injected_at_write=n):
                self._markers_for_all()
                _real, counter = self._fail_on_nth_write(n)
                ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
                view = self._view()
                observed = 0 if view.status == hl.STATUS_ABSENT else len(view.holds)
                self.assertIn(
                    observed, (0, len(self.CAPS)),
                    "injecting at write #%d left %d of %d holds -- a PARTIAL ledger, which the "
                    "create path can never afterwards complete (status=%r, writes attempted=%d)"
                    % (n, observed, len(self.CAPS), view.status, counter["calls"]))

    def test_a_bootstrap_that_failed_on_its_FIRST_write_is_RETRYABLE(self):
        """REGRESSION PIN. GREEN BEFORE THE FIX AS WELL AS AFTER -- stated, not banked as evidence.

        This property already holds, because a failure on the very first append leaves no file
        behind. It is pinned because retryability is precisely what the permanent-partial defect
        destroys, and because a fix that "rolled back" by deleting a partly-written ledger could
        plausibly break it.
        """
        self._markers_for_all()
        real, _counter = self._fail_on_nth_write(1)
        first = ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        self.assertFalse(first["created"])
        self.assertFalse((self.root / hl.LEDGER_REL).exists(),
                         "a failure on the first write still left a ledger behind")

        hl._atomic_write = real          # restore ONLY the injection, keeping the fixture intact
        second = ls.bootstrap_hold_ledger(self.root, [CONSENT_ENTRY])
        self.assertTrue(second["created"], second["reason"])
        self.assertEqual(second["holds"], len(self.CAPS))
        self.assertEqual(len(self._view().holds), len(self.CAPS))



class ABespokeWriterMarkerIsADEFERRALAndItIsPINNED(BootstrapBase):
    """A pause marker for a writer that has NO declared capability blocks the bootstrap, ON PURPOSE.

    ★ THIS CLASS PINS A DEFERRAL RATHER THAN A FIX, AND THAT IS DELIBERATE. Read this before
    "fixing" what it asserts.

    Write-capable code comes in two shapes on purpose. A capability under the capabilities
    directory has a DECLARED descriptor and a resolved identity. A bespoke writer -- a cron
    script, a hand-rolled runner -- has NO descriptor at all, because the id-declaration
    convention only applies under the capabilities directory. Its pause marker therefore declares
    no capability, and that is not a bug in the writer: it is the truth about it.

    The hold log requires every hold to name a subject, so the derivation REFUSES rather than
    inventing one. The cost is bounded and is measured by the second assertion below: the write
    gate STILL refuses the operation, because the coarse union it reads includes kinds from
    markers that name no owner. So no ledger exists for such a project, and nothing is less safe
    for it.

    ★★ TWO REPAIRS LOOK OBVIOUS HERE AND BOTH ARE REFUTED. Neither may be built.

    1. **Do not key a hold on the marker's declared ``mechanism_id``.** That value is not durable.
       The upgrade flow computes it from the writer's own file stem while that stem is unique
       among the writers found in one pass, and switches it to a normalised-path-plus-digest form
       as soon as a second writer with the same stem appears -- then RENAMES the marker and
       REWRITES the declared field to match. A hold frozen on the old value would name no marker
       afterwards, and the derived hold id would change, so the original hold could never be
       resolved and a duplicate would open for the same writer.

    2. **Do not classify a subject from the ABSENCE of a declared capability id.** The same
       upgrade-time writer produces the same shape for BOTH kinds of writer, so a missing
       capability id can equally mean a capability marker that the reconciler has not back-filled
       yet. Absence is ambiguous; it is not a declaration.

    The real repair is a schema that can carry an OPAQUE, NON-AUTHORIZING subject plus the
    evidence a hold was derived from, and a shared marker reader that returns one typed record per
    marker instead of a collapsed union. Until that exists, this refusal is the safe state and
    this class keeps it from being quietly removed.
    """

    BESPOKE_ID = "agents_inbox_runner_1a2b3c4d"
    KIND = "inbox.labels.modify"

    def _bespoke_marker(self):
        """Exactly the shape the upgrade-time writer produces: named by the migration identity,
        that identity declared as ``mechanism_id``, and NO capability id."""
        body = {
            "mechanism_id": self.BESPOKE_ID,
            "writer_relpath": "agents/inbox/runner.py",
            "entrypoint_relpath": None,
            "state": "paused_live_write",
            "paused_op_kinds": [self.KIND],
            "migration_status": "pending",
        }
        path = self.markers / ("%s.json" % self.BESPOKE_ID)
        path.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
        return path

    def test_PRECONDITION_the_marker_really_declares_no_capability(self):
        """Without this the refusal below could be some other marker defect."""
        from external_write import write_gate
        self._bespoke_marker()
        holds = write_gate._load_capability_holds(str(self.markers))
        self.assertIsNotNone(holds, "the marker did not even parse")
        self.assertEqual(dict(holds.scoped), {},
                         "the marker was attributed, so this fixture is not the bespoke shape")
        self.assertIn(self.KIND, holds.unattributed,
                      "the marker's kind did not land in the unattributed set")

    def test_the_bootstrap_writes_NOTHING_and_the_state_is_not_transient(self):
        self._bespoke_marker()
        first = ls.bootstrap_hold_ledger(self.root, [])
        self.assertFalse(first["created"],
                         "a hold was derived for a writer that declares no capability -- see this "
                         "class's docstring before changing this")
        self.assertEqual(first["holds"], 0)
        self.assertFalse((self.root / hl.LEDGER_REL).exists(),
                         "the derivation created a log it could not faithfully fill")

        second = ls.bootstrap_hold_ledger(self.root, [])
        self.assertFalse(second["created"], "the second attempt behaved differently from the first")
        self.assertFalse((self.root / hl.LEDGER_REL).exists())

    def test_the_GATE_STILL_REFUSES_so_the_deferral_costs_no_safety(self):
        """The measured bound on the deferral. If this ever fails, the refusal above stops being
        free and the schema work stops being deferrable."""
        from external_write import write_gate
        self._bespoke_marker()
        ls.bootstrap_hold_ledger(self.root, [])
        holds = write_gate._load_capability_holds(str(self.markers))
        self.assertIn(self.KIND, holds.all_op_kinds,
                      "a writer that declares no capability is no longer refused by the coarse "
                      "union -- the deferral is no longer safe")


class TheMarkerWriteIsIDEMPOTENTAcrossCALLERORDER(BootstrapBase):
    """Ensuring a marker twice with permuted operation kinds must not rewrite it.

    Found by external review. The idempotency check is a list equality against the caller's raw
    order, and this runs on EVERY status read through reconcile -- so a caller whose resolver
    returned the same kinds in a different order rewrote the marker and reported a change on a
    read path, every time, forever.
    """

    def test_permuting_the_operation_kinds_does_not_rewrite_the_marker(self):
        first = ls._ensure_paused_marker(self.root, "alpha", ["k2", "k1"])
        self.assertTrue(first, "the first call should have created the marker")
        path = self.root / ls.PAUSED_MECHANISMS_DIR_REL / "alpha.json"
        before = path.read_text(encoding="utf-8")

        second = ls._ensure_paused_marker(self.root, "alpha", ["k1", "k2"])
        self.assertFalse(second,
                         "the same operation kinds in a different order reported a change")
        self.assertEqual(path.read_text(encoding="utf-8"), before,
                         "the marker was rewritten for a permutation of its own content")

    def test_a_GENUINELY_different_kind_set_still_rewrites(self):
        """CONTROL: the idempotency must not have become "never rewrite"."""
        ls._ensure_paused_marker(self.root, "alpha", ["k1"])
        self.assertTrue(ls._ensure_paused_marker(self.root, "alpha", ["k1", "k2"]),
                        "adding a real operation kind did not rewrite the marker")

    def test_DUPLICATES_in_the_caller_list_do_not_cause_churn_either(self):
        ls._ensure_paused_marker(self.root, "alpha", ["k1", "k2"])
        self.assertFalse(ls._ensure_paused_marker(self.root, "alpha", ["k2", "k1", "k1"]),
                         "a duplicated kind reported a change")


class TheENFORCINGMarkerIsWrittenBeforeTheSENTINEL(BootstrapBase):
    """Two artifacts, two different readers, and the order between them is a safety property.

    The pause-state ``.json`` record is what the WRITE GATE reads -- it contains no reference to
    the ``.pause`` sentinel at all. The sentinel is what the inserted entrypoint guard's own
    existence test reads, and the health surface answers "paused" on EITHER file.

    So a crash between the two writes, in the old order, left the sentinel with no state record:
    the status surface reported the capability switched off while the write gate refused nothing.
    For a capability shape with no entrypoint wrapper to gate, that is a claim with no enforcement
    behind it. Written enforcing-first, a crash leaves either nothing or a real refusal.
    """

    def _state_path(self, cid="alpha"):
        return self.markers / ("%s.json" % cid)

    def _sentinel_path(self, cid="alpha"):
        return self.markers / ("%s.pause" % cid)

    def test_a_failure_writing_the_STATE_RECORD_leaves_NO_sentinel_behind(self):
        """The discriminating case. In the old order the sentinel was already on disk by the time
        the state write ran, so this failure produced the claim-without-enforcement state."""
        real = ls._atomic_write
        ls._atomic_write = lambda *a, **k: (_ for _ in ()).throw(
            OSError("injected failure writing the pause-state record"))
        self.addCleanup(lambda: setattr(ls, "_atomic_write", real))
        with self.assertRaises(OSError):
            ls._ensure_paused_marker(self.root, "alpha", ["k1"])
        ls._atomic_write = real

        self.assertFalse(self._sentinel_path().exists(),
                         "the sentinel was written before the enforcing record, so a crash "
                         "between them reports 'paused' with nothing refusing")
        self.assertFalse(self._state_path().exists())

    def test_a_SUCCESSFUL_call_writes_BOTH(self):
        """CONTROL: the reorder must not have dropped the sentinel altogether."""
        self.assertTrue(ls._ensure_paused_marker(self.root, "alpha", ["k1"]))
        self.assertTrue(self._state_path().exists(), "no enforcing record")
        self.assertTrue(self._sentinel_path().exists(), "no sentinel")

    def test_a_MISSING_sentinel_is_restored_even_when_the_state_record_is_already_correct(self):
        """The early-return path. The entrypoint guard reads the sentinel ALONE, so a missing one
        silently un-gates the wrapper while every other surface still reports paused -- and the
        state record may never change again to trigger a rewrite."""
        ls._ensure_paused_marker(self.root, "alpha", ["k1"])
        self._sentinel_path().unlink()
        changed = ls._ensure_paused_marker(self.root, "alpha", ["k1"])
        self.assertTrue(self._sentinel_path().exists(),
                        "an already-correct state record left the sentinel missing")
        self.assertTrue(changed, "restoring the sentinel was not reported as a change")

    def test_the_atomic_write_fsyncs_the_PARENT_DIRECTORY_not_only_the_file(self):
        """Without the directory fsync the RENAME is not durable, so a committed pause record can
        vanish across a crash while its temporary file is already gone."""
        import os as _os
        seen = []
        real_fsync = _os.fsync

        def counting_fsync(fd):
            seen.append(fd)
            return real_fsync(fd)

        # ★ INSTRUMENT THE MODULE THAT DOES THE WORK, WHICH IS NO LONGER THE ONE CALLED.
        # `_ensure_paused_marker` still reaches `lifecycle_state._atomic_write`; that function
        # now DELEGATES to the one shared durable replacement, so `lifecycle_state` no longer
        # holds an `os` to patch. Patching it would raise -- and had it merely returned nothing,
        # this test would have reported ZERO fsyncs and read as "the directory was never
        # flushed", which is precisely the finding it exists to make.
        dw.os.fsync = counting_fsync
        self.addCleanup(lambda: setattr(dw.os, "fsync", real_fsync))
        ls._ensure_paused_marker(self.root, "alpha", ["k1"])
        dw.os.fsync = real_fsync
        self.assertGreaterEqual(len(seen), 2,
                                "only %d fsync(s) -- the file was synced but the directory "
                                "entry that makes the rename durable was not" % len(seen))


if __name__ == "__main__":
    unittest.main()
