"""The lifecycle race, in REAL PROCESSES: a stale reconcile destroys a concurrent revocation's
hold, and nothing on disk records why.

The code review named this its highest-severity finding and stated the interleaving; nothing
reproduced it. This file is that reproduction. It is deliberately not a single-process patch:
the whole question is whether two processes writing the same four files need a lock, and a
patched writer inside one process cannot fail to acquire one.

THE INTERLEAVING, forced rather than raced for:

  A  reads ``accepted=True`` and an empty queue, then STOPS at its own destructive seam.
  B  runs the sanctioned revocation transition -- ``accepted`` back to False plus a named
     re-trial on the queue -- and then its promised reconcile, which installs the pause marker
     and opens the ledger hold.
  A  wakes and continues down its STALE accepted branch: clears the marker, resolves the hold,
     closes B's brand-new queue entry.

  Final state: authorization is revoked, and its cause and both hold projections are gone. Not
  a temporary disagreement -- there is no open cause left from which any later reconcile could
  reconstruct the hold.

WHY THE ASSERTION IS A CONJUNCTION AND NOT AN EQUALITY. Two safe outcomes exist once a project
lock is in place, and the test must accept both rather than pin one: B may run entirely after A
(revoked, and the hold is present), or B may be refused because the lock was held (nothing
written at all, so nothing is revoked and no hold is needed). What must NEVER hold is the
conjunction "revoked AND no cause AND no marker AND no hold". That is the defect, and it is the
invariant these tests assert.

THE RENDEZVOUS CANNOT HANG, and that is by construction. A's wait at the seam is BOUNDED. Before
the lock exists B completes promptly and releases A early; once the lock exists B is blocked
behind A, A's wait expires, A finishes and releases, and B proceeds. Neither regime waits on the
other indefinitely.

Synthetic fixtures at the real emitted relative paths inside a fresh temporary directory -- never
a copytree of the dev tree. Two capabilities in every fixture. No network.
"""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import hold_ledger as hl  # noqa: E402
from external_write import lifecycle_state as ls  # noqa: E402
from external_write.acceptance_ceremony import ACCEPTANCE_RECORD_SCHEMA  # noqa: E402

#: The capability under test, and a second one that must be left completely alone.
_CAP = "acme_widget_deleter"
_OTHER = "acme_report_reader"
_OP_KIND = "acme.widget.delete"
_PHASE = "phase-1"

#: How long A waits at its seam for B to finish.
#:
#: Tuned so BOTH regimes are exercised and neither is slow. Unlocked, B completes in well under a
#: second, so A is released immediately and the destruction is deterministic rather than lucky.
#: Locked, B blocks behind A, this wait expires, A finishes and releases, and B then runs to
#: completion -- which is the more interesting of the two safe outcomes, because it proves the
#: hold SURVIVES rather than merely that B was turned away.
_SEAM_WAIT_S = 3.0

#: A reads the SSOT, stops at its destructive seam, then continues on the stale snapshot.
#:
#: The seam is ``_clear_paused_marker``: it is the FIRST destructive act of the accepted branch,
#: and it runs after ``accepted`` has already been read -- which is precisely the window the
#: finding is about. Patching it pauses A without changing what A decides or what A then does.
_A_DRIVER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, {lib!r})
from external_write import lifecycle_state as ls

root, at_seam, b_done, wait_s = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4])

_original = ls._clear_paused_marker

def _rendezvous_then_clear(*a, **kw):
    at_seam.write_text("A reached its destructive seam\n", encoding="utf-8")
    deadline = time.time() + wait_s
    while not b_done.exists() and time.time() < deadline:
        time.sleep(0.02)
    return _original(*a, **kw)

ls._clear_paused_marker = _rendezvous_then_clear

try:
    result = ls.reconcile_state(root, {cap!r})
except Exception as exc:
    print("A_RAISED:" + type(exc).__name__ + ":" + str(exc)[:160])
    raise SystemExit(3)
print("A_DONE:accepted=" + str(result.accepted) + ",marker=" + str(result.marker_present))
"""

#: B is the REAL production revocation entry point, and this is the second version of this
#: driver. The first called the private shared transition ``_revoke_and_queue_retrial`` directly,
#: to spare the fixture from having to manufacture a staleness verdict -- and that made the test
#: exercise a path no production caller uses: the flip landed outside the region the public entry
#: holds, so once the lock existed only B's RECONCILE was refused while its FLIP still landed.
#: The symptom was a revoked descriptor beside an absent ledger, which reads exactly like the
#: defect and was in fact a fixture artefact.
#:
#: Retargeted rather than weakened, per the rule that a corrected surface means the test moves to
#: something real. Manufacturing the staleness turned out to be cheap: an acceptance record whose
#: ``capability_module_hash`` does not match the module on disk IS a stale acceptance, which is
#: precisely the conformant-rebuild case this entry point exists for.
_B_DRIVER = r"""
import sys
sys.path.insert(0, {lib!r})
from external_write import lifecycle_state as ls

root = sys.argv[1]
try:
    result = ls.revoke_stale_acceptance(root, {cap!r})
except Exception as exc:
    print("B_REFUSED:" + type(exc).__name__ + ":" + str(exc)[:160])
    raise SystemExit(0)
print("B_REVOKED:stale=" + str(result.stale) + ",revoked=" + str(result.revoked))
"""


def _write_capability(root, cap_id, op_kind):
    d = Path(root) / "agents" / "capabilities"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{cap_id}_capability.py").write_text(
        f'OP_KIND = "{op_kind}"\n# capability {cap_id}\n', encoding="utf-8")


def _write_descriptors(root, entries):
    d = Path(root) / "security"
    d.mkdir(parents=True, exist_ok=True)
    (d / "capability_descriptors.json").write_text(
        json.dumps(entries, indent=2), encoding="utf-8")


def _write_pending_migrations(root, entries):
    d = Path(root) / "agents" / "handoffs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "pending_migrations.json").write_text(
        json.dumps(entries, indent=2), encoding="utf-8")


def _write_stale_acceptance_record(root, cap_id, phase_id, op_kind):
    """An acceptance record that is STALE by construction: its ``capability_module_hash`` is a
    literal that cannot match the module on disk. Verified against the real predicate rather
    than assumed -- ``acceptance_hash_is_stale`` returns True for exactly this shape, which is
    what makes B's revocation reachable through its production entry point."""
    log = Path(root) / ls.ACCEPTANCE_LOG_REL
    log.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": ACCEPTANCE_RECORD_SCHEMA,
        "capability_id": cap_id,
        "phase_id": phase_id,
        "risk_class": "irreversible_external",
        "op_kind": op_kind,
        "copy_run_proof_ref": "proof.json",
        "operator_receipt_ref": "receipt.json",
        "contract_hash": "0" * 64,
        "implementation_hash": "1" * 64,
        "capability_module_hash": "deadbeef" * 8,
        "operator_confirmation": "Yes, accept this capability for live use.",
        "receipt_accepted_at": "2026-01-01T00:00:00Z",
    }
    log.write_text(json.dumps(record) + "\n", encoding="utf-8")


class AStaleReconcileMustNotDestroyAConcurrentRevocationsHold(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        # The SSOT A will read and act on: accepted, with nothing queued.
        _write_capability(self.root, _CAP, _OP_KIND)
        _write_capability(self.root, _OTHER, "acme.report.read")
        _write_descriptors(self.root, [
            {"id": _CAP, "accepted": True, "phase_id": _PHASE},
            {"id": _OTHER, "accepted": False},
        ])
        _write_pending_migrations(self.root, [])
        # An acceptance whose recorded module hash no longer matches the module on disk. That IS
        # a stale acceptance -- the conformant-rebuild case the revocation entry point exists for
        # -- so B reaches its revocation through the real production path rather than through a
        # private helper.
        _write_stale_acceptance_record(self.root, _CAP, _PHASE, _OP_KIND)

        self._signals = self.root / "_race_signals"
        self._signals.mkdir()
        self._at_seam = self._signals / "a_at_seam"
        self._b_done = self._signals / "b_done"

        self._a_script = self._signals / "_a.py"
        self._b_script = self._signals / "_b.py"
        self._a_script.write_text(
            _A_DRIVER.format(lib=str(_AGENTS_LIB), cap=_CAP), encoding="utf-8")
        self._b_script.write_text(
            _B_DRIVER.format(lib=str(_AGENTS_LIB), cap=_CAP), encoding="utf-8")

    # -- running the interleaving -------------------------------------------------

    def _run_interleaving(self):
        """Returns ``(a_out, b_out)``. Raises if A never reached its seam -- a run in which A
        did not stop in the window proves nothing either way, and must never be read as a pass."""
        a = subprocess.Popen(
            [sys.executable, "-B", str(self._a_script), str(self.root),
             str(self._at_seam), str(self._b_done), str(_SEAM_WAIT_S)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        deadline = time.time() + 30
        while not self._at_seam.exists() and time.time() < deadline:
            if a.poll() is not None:
                out, err = a.communicate()
                self.fail("A exited before reaching its seam; the interleaving never "
                          f"happened. stdout={out.strip()!r} stderr={err.strip()[-400:]!r}")
            time.sleep(0.02)
        self.assertTrue(self._at_seam.exists(),
                        "A never reached its destructive seam within 30s")

        b = subprocess.run(
            [sys.executable, "-B", str(self._b_script), str(self.root)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
        self._b_done.write_text("B finished\n", encoding="utf-8")

        a_out, a_err = a.communicate(timeout=120)
        return (a_out.strip() + a_err.strip()[-400:], b.stdout.strip() + b.stderr.strip()[-400:])

    # -- reading the end state ----------------------------------------------------

    def _final_state(self):
        descriptors = json.loads(
            (self.root / "security" / "capability_descriptors.json").read_text(encoding="utf-8"))
        accepted = any(
            e.get("id") == _CAP and e.get("accepted") is True for e in descriptors)

        queue = json.loads(
            (self.root / "agents" / "handoffs" / "pending_migrations.json").read_text(
                encoding="utf-8"))
        cause_on_disk = any(
            _CAP in json.dumps(entry) and str(entry.get("status", "pending")) != "closed"
            for entry in queue)

        marker_dir = self.root / ".wizard" / "paused-mechanisms"
        marker = (marker_dir / f"{_CAP}.pause").exists() or (
            marker_dir / f"{_CAP}.json").exists()

        view = hl.active_holds(str(self.root))
        held = bool(hl.active_holds_for(view, _CAP)) if view.status == hl.STATUS_OK else False

        return {"accepted": accepted, "cause_on_disk": cause_on_disk,
                "marker": marker, "held": held, "ledger_status": view.status}

    # -- the tests ----------------------------------------------------------------

    def test_the_revocations_hold_is_not_destroyed_by_the_stale_reconcile(self):
        """THE FINDING. A revoked capability must never be left with no cause, no marker and no
        hold -- there would then be nothing on disk from which any later reconcile could
        reconstruct the refusal, and nothing recording why it was ever refused."""
        a_out, b_out = self._run_interleaving()
        state = self._final_state()

        stranded = (
            state["accepted"] is False
            and not state["cause_on_disk"]
            and not state["marker"]
            and not state["held"]
        )
        self.assertFalse(
            stranded,
            "authorization was revoked and every trace of the hold is gone: "
            f"state={state}, A={a_out!r}, B={b_out!r}")

    def test_the_trial_has_power__B_really_ran(self):
        """A CONTROL, not a finding. If B silently did nothing the test above would pass for a
        reason that has nothing to do with a lock -- so B's own outcome is asserted to be one of
        the two it is allowed to have."""
        _a_out, b_out = self._run_interleaving()
        self.assertTrue(
            b_out.startswith("B_REVOKED:") or b_out.startswith("B_REFUSED:"),
            f"B neither revoked nor refused; it is not exercising the transition: {b_out!r}")

    def test_the_log_shows_the_hold_was_OPENED_and_then_RESOLVED(self):
        """STRICTLY STRONGER THAN "no hold at the end", and the append-only log is what makes it
        sayable: the hold was CREATED and then DESTROYED, not merely never created.

        Without this the finding above is ambiguous in the direction that understates it -- an
        end state with no hold is equally consistent with B never having opened one. The log
        carries both events, so the distinction is on disk rather than inferred.

        The resolved event carries ``hold_id`` alone and no ``capability_id``. That is the
        recorder's design, not a gap: the reducer keys by hold id, so a resolution closes an
        identity rather than restating an owner. The join back to the opening event is what
        attributes it, and that is what this test does."""
        a_out, b_out = self._run_interleaving()
        ledger = self.root / "security" / "capability_hold_ledger.json"
        self.assertTrue(ledger.exists(),
                        f"no ledger was written at all; B cannot have opened a hold. B={b_out!r}")

        raw = json.loads(ledger.read_text(encoding="utf-8"))
        events = raw.get("events", raw if isinstance(raw, list) else [])
        opened = [e for e in events
                  if e.get("kind") == hl.EVENT_HOLD_OPENED and e.get("capability_id") == _CAP]
        self.assertTrue(opened, f"B never opened a hold for {_CAP}: events={events}")

        opened_ids = {e.get("hold_id") for e in opened}
        resolved_ids = {e.get("hold_id") for e in events
                        if e.get("kind") == hl.EVENT_HOLD_RESOLVED}
        destroyed = opened_ids & resolved_ids
        self.assertFalse(
            destroyed,
            "a hold this capability legitimately opened was resolved by the concurrent stale "
            f"reconcile: hold_ids={sorted(destroyed)}, A={a_out!r}, B={b_out!r}")

    def test_the_trial_has_power__the_unrelated_capability_is_untouched(self):
        """A CONTROL. Whatever the race does, it must not move the second capability's
        descriptor -- a fixture in which everything changes cannot discriminate."""
        self._run_interleaving()
        descriptors = json.loads(
            (self.root / "security" / "capability_descriptors.json").read_text(encoding="utf-8"))
        other = [e for e in descriptors if e.get("id") == _OTHER]
        self.assertEqual(len(other), 1, f"the unrelated descriptor entry is gone: {descriptors}")
        self.assertIs(other[0].get("accepted"), False,
                      f"the unrelated capability's acceptance moved: {other[0]}")


if __name__ == "__main__":
    unittest.main()
