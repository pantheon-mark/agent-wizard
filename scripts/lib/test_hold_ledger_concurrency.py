"""The ledger under ACTUAL concurrent processes.

Everything else in this package tests the ledger in one process, where the ``flock`` is
uncontended and the compare-and-swap never loses. The ledger's whole safety story rests on those
two mechanisms working ACROSS processes -- a lost append is a hold transition that never became
durable, and a hold that never became durable is a refusal that is not on disk.

This file spawns real interpreters. It is deliberately not a mock: a counted call to a patched
writer cannot fail to acquire a lock, and cannot lose a read-modify-write to a genuine race.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
if str(_AGENTS_LIB) not in sys.path:
    sys.path.insert(0, str(_AGENTS_LIB))

from external_write import hold_ledger as hl  # noqa: E402

#: Each worker opens ONE hold and retries on a lost compare-and-swap. Retrying is the point: a
#: correct implementation makes every worker's transition land eventually, in SOME order, with the
#: chain intact -- so "all of them are present" is a real assertion about the lock rather than
#: about scheduling luck.
_WORKER = r"""
import sys, time
sys.path.insert(0, {lib!r})
from external_write import hold_ledger as hl

root, tag = sys.argv[1], sys.argv[2]
deadline = time.time() + 30
while True:
    view = hl.active_holds(root)
    if view.status not in (hl.STATUS_OK, hl.STATUS_ABSENT):
        print("UNTRUSTWORTHY:" + view.status)
        raise SystemExit(2)
    try:
        hl.append_event(
            root, kind=hl.EVENT_HOLD_OPENED, hold_id="hold-" + tag,
            expected_head_event_id=view.head_event_id, capability_id="cap-" + tag,
            hold_class=hl.HOLD_CONSENT, op_kinds=["kind-" + tag], cycle_id="cyc-" + tag)
        print("LANDED")
        raise SystemExit(0)
    except hl.HoldLedgerError as exc:
        if "moved since this decision" not in str(exc):
            print("UNEXPECTED:" + str(exc)[:120])
            raise SystemExit(3)
        if time.time() > deadline:
            print("TIMEOUT")
            raise SystemExit(4)
        continue
"""


class TheLedgerSurvivesREALConcurrentWriters(unittest.TestCase):

    WORKERS = 8

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._script = self.root / "_worker.py"
        self._script.write_text(_WORKER.format(lib=str(_AGENTS_LIB)), encoding="utf-8")
        # ★ THE LEDGER IS ESTABLISHED BEFORE THE RACE, AND THAT IS THE SUBJECT NARROWING RATHER
        # THAN THE TEST WEAKENING. This file is about N writers APPENDING concurrently -- that
        # each one's event lands, that the chain stays unbroken, that no id repeats. Previously
        # the first worker to win the lock also CREATED the log, so the race silently conflated
        # "who creates" with "who appends next", and a creation race is a different question with
        # a different answer: exactly one winner and N-1 refusals, not N successes.
        #
        # Creation is now its own operation, so the append race is now purely an append race.
        hl.establish_ledger(str(self.root), initial_holds=[])

    def _run_all(self):
        procs = [
            subprocess.Popen([sys.executable, "-B", str(self._script), str(self.root), str(i)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for i in range(self.WORKERS)
        ]
        results = []
        for pr in procs:
            out, err = pr.communicate(timeout=120)
            results.append((pr.returncode, out.strip(), err.strip()))
        return results

    def test_every_concurrent_append_LANDS_and_the_chain_is_intact(self):
        results = self._run_all()
        failed = [(rc, out, err[-200:]) for rc, out, err in results if rc != 0]
        self.assertEqual(failed, [], "a worker did not land its transition: %r" % (failed,))

        view = hl.active_holds(str(self.root))
        self.assertEqual(view.status, hl.STATUS_OK, view.reason)
        self.assertEqual(
            sorted(h.hold_id for h in view.holds),
            sorted("hold-%d" % i for i in range(self.WORKERS)),
            "a concurrent append was LOST -- the lock or the compare-and-swap did not hold")

    def test_the_log_has_no_duplicate_event_ids_and_one_unbroken_chain(self):
        self._run_all()
        raw = json.loads((self.root / hl.LEDGER_REL).read_text(encoding="utf-8"))
        events = raw["events"]
        self.assertEqual(len(events), self.WORKERS)

        ids = [e["event_id"] for e in events]
        self.assertEqual(len(set(ids)), len(ids), "duplicate event ids under concurrency")

        prev = None
        for event in events:
            self.assertEqual(event["prev_event_id"], prev,
                             "the chain is broken, so the log's order cannot be established")
            prev = event["event_id"]

    def test_the_union_holds_EVERY_workers_operation_kind(self):
        """The property that actually matters to the gate: nothing silently stopped being held."""
        self._run_all()
        union = hl.union_op_kinds(hl.active_holds(str(self.root)))
        self.assertEqual(sorted(union), sorted("kind-%d" % i for i in range(self.WORKERS)),
                         "an operation kind is not in the refusal set after a concurrent run")


if __name__ == "__main__":
    unittest.main()
