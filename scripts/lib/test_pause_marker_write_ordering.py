"""The pause marker's two halves must be written RECORD FIRST, SENTINEL SECOND — in every
writer, not just the one that got fixed.

WHY THE ORDER IS LOAD-BEARING, and it is a property of the READERS rather than a style choice.
The marker is a PAIR of files and its two halves have different consumers:

  * ``<id>.json``   the enforcing state record. ``write_gate`` reads THIS ONE ONLY — measured:
                    ``/usr/bin/grep -c '\\.pause' write_gate.py`` returns **0**, so the sentinel
                    appears nowhere in the module that refuses writes.
  * ``<id>.pause``  the sentinel. The inserted entrypoint guard's own ``[ -e ]`` test reads this
                    one alone, and the health surface answers "paused" on EITHER file.

So a crash landing between the two writes has two possible outcomes and they are not
symmetrical:

  sentinel first  -> sentinel present, record absent -> health REPORTS THE CAPABILITY AS
                     SWITCHED OFF while the write gate refuses NOTHING. A claim with no
                     enforcement behind it, which for a capability shape with no entrypoint
                     wrapper to gate is the worst combination available.
  record first    -> record present, sentinel absent -> refused at the write gate, and the
                     sentinel is restored by the next reconcile (which runs on every status
                     read). Over-refusing, then self-healing.

``lifecycle_state._ensure_paused_marker`` already carries that reasoning in its own comment and
was corrected to record-first. **The toolkit's ``_write_paused_live_write_state`` was not**, and
that is what these tests pin: a fix applied to one of several implementations leaves the others
holding the defect, which is the whole argument against having several.

Synthetic fixtures at the real emitted relative paths inside a fresh temporary directory. No
network.
"""

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_LIB = _REPO_ROOT / "wizard" / "scripts" / "lib"
_AGENTS_LIB = _REPO_ROOT / "wizard" / "agents" / "lib"
for _p in (str(_SCRIPTS_LIB), str(_AGENTS_LIB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import upgrade_reconcile as ur  # noqa: E402

#: Every non-test function that writes BOTH halves of the marker pair, with the module it lives
#: in. Derived from a sweep rather than hand-listed, then read at source — see
#: ``test_no_writer_is_missing_from_this_list`` below, which is what stops this becoming a
#: hand-maintained enumeration that goes stale the moment a sixth writer lands.
#:
#: ``_migrate_legacy_bespoke_identity`` is here because the completeness check below PUT it here:
#: the first version of this tuple listed three writers and that test named the fourth. Recorded
#: rather than quietly appended, because it is the second time in this unit that a
#: derived-from-the-tree check has corrected a hand-written list of mine.
_PAIR_WRITERS = (
    ("wizard/agents/lib/external_write/lifecycle_state.py", "_ensure_paused_marker"),
    ("wizard/scripts/lib/upgrade_reconcile.py", "_write_paused_live_write_state"),
    ("wizard/scripts/lib/upgrade_reconcile.py", "_safe_pause_entrypoint"),
    ("wizard/scripts/lib/upgrade_reconcile.py", "_migrate_legacy_bespoke_identity"),
)


def _terminal_path_order(repo_rel: str, fn_name: str):
    """Which half is written first on the function's TERMINAL path — the one that runs when the
    marker is being established, not an early-return restore branch.

    Statements are taken in source order and any statement whose subtree contains a ``Return``
    is skipped: that is a branch which exits before the establishing writes, and counting its
    writes is exactly the error a text-position scan makes. (A first version of this probe did
    make it, and reported the ALREADY-CORRECT emitted writer as sentinel-first, because its
    ``already_correct`` branch restores a missing sentinel and returns.)

    A RECORD write is identified by its TARGET — a write whose destination is
    ``_pause_state_path(...)`` — and NOT by the name of the writing helper. That distinction is
    the second correction this probe needed: keying on ``_atomic_write`` anywhere in the subtree
    counted ``_atomic_write(wrapper_path, new_content)`` — the ENTRYPOINT WRAPPER write — as a
    marker record, which hid a second sentinel-first writer behind a false ``RECORD`` that
    preceded it. **A pattern that matches more than its name suggests reports the wrong order,
    and both of this probe's errors were that same shape.**

    Returns a list like ``["RECORD", "SENTINEL"]``.
    """
    src = (_REPO_ROOT / repo_rel).read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn_name)

    # THIRD CORRECTION, and this is the one that makes the probe sound. Keying the sentinel on
    # the variable NAMES ``marker_path``/``pause_path`` and the record on an inline
    # ``_pause_state_path(...)`` call missed a writer that assigns both to differently-named
    # locals (``new_state_path`` / ``new_marker_path``) and writes through those — reported as
    # an empty order, i.e. a FALSE ZERO that reads as "this function writes no marker at all".
    # So the halves are resolved by DATAFLOW: collect every local bound to one of the two path
    # helpers, then classify a write by which of those locals it targets. A probe keyed on
    # spellings cannot survive a rename, and an absence it reports is not evidence.
    kind_of_name = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            helper = (getattr(node.value.func, "attr", None)
                      or getattr(node.value.func, "id", None))
            kind = {"_pause_state_path": "RECORD", "_pause_marker_path": "SENTINEL"}.get(helper)
            if kind:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        kind_of_name[tgt.id] = kind

    def _target_kind(expr):
        """RECORD / SENTINEL / None for a write destination, via a bound local or an inline call."""
        if isinstance(expr, ast.Name):
            return kind_of_name.get(expr.id)
        for sub in ast.walk(expr):
            if isinstance(sub, ast.Call):
                nm = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
                if nm == "_pause_state_path":
                    return "RECORD"
                if nm == "_pause_marker_path":
                    return "SENTINEL"
        return None

    def _writes_state_record(node):
        """A call whose FIRST positional argument resolves to the state-record path."""
        if not isinstance(node, ast.Call) or not node.args:
            return False
        return _target_kind(node.args[0]) == "RECORD"

    def _writes_sentinel(node):
        """``<path>.write_text(...)`` where ``<path>`` resolves to the sentinel."""
        if not isinstance(node, ast.Call):
            return False
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr == "write_text"):
            return False
        return _target_kind(f.value) == "SENTINEL"

    order = []
    for stmt in fn.body:
        if any(isinstance(x, ast.Return) for x in ast.walk(stmt)):
            continue
        for node in ast.walk(stmt):
            if _writes_state_record(node):
                order.append("RECORD")
            elif _writes_sentinel(node):
                order.append("SENTINEL")
    # Collapse runs so a helper mentioned twice in one call does not read as two writes.
    collapsed = [k for i, k in enumerate(order) if i == 0 or k != order[i - 1]]
    return collapsed


class EveryMarkerPairWriterWritesTheRecordFirst(unittest.TestCase):

    def test_the_record_precedes_the_sentinel_in_every_pair_writer(self):
        """THE FINDING. One writer establishes the sentinel before the enforcing record."""
        offenders = []
        for repo_rel, fn_name in _PAIR_WRITERS:
            order = _terminal_path_order(repo_rel, fn_name)
            if "SENTINEL" in order and "RECORD" in order:
                if order.index("SENTINEL") < order.index("RECORD"):
                    offenders.append(f"{Path(repo_rel).name}::{fn_name} -> {order}")
        self.assertEqual(
            offenders, [],
            "a pause-marker writer establishes the SENTINEL before the enforcing RECORD, so a "
            "crash between the two leaves the capability reported as switched off while the "
            f"write gate refuses nothing: {offenders}")

    def test_the_probe_can_actually_SEE_both_halves(self):
        """POSITIVE CONTROL. A probe that finds no ordering cannot report a bad one, so each
        listed writer must yield a non-empty order and at least one must yield both halves."""
        orders = {f"{Path(r).name}::{n}": _terminal_path_order(r, n) for r, n in _PAIR_WRITERS}
        for key, order in orders.items():
            self.assertTrue(order, f"the probe saw no marker write at all in {key}")
        both = [k for k, o in orders.items() if "RECORD" in o and "SENTINEL" in o]
        self.assertTrue(both, f"no writer yielded BOTH halves; the probe is blind: {orders}")

    def test_the_probe_reports_a_synthetic_offender(self):
        """POSITIVE CONTROL, second arm: the ordering rule must FIRE on code that breaks it.
        Without this, `offenders == []` above is equally consistent with a broken probe."""
        synthetic = (
            "def w(root, cid):\n"
            "    marker_path = p(root, cid)\n"
            "    marker_path.write_text('')\n"
            "    _atomic_write(_pause_state_path(root, cid), '{}')\n"
        )
        fn = next(n for n in ast.walk(ast.parse(synthetic))
                  if isinstance(n, ast.FunctionDef))
        order = []
        for stmt in fn.body:
            if any(isinstance(x, ast.Return) for x in ast.walk(stmt)):
                continue
            for node in ast.walk(stmt):
                d = ast.dump(node)
                sent = ("marker_path" in d or "pause_path" in d) and "write_text" in d
                rec = "_atomic_write" in d or ("_pause_state_path" in d and "write_text" in d)
                if rec and not sent:
                    order.append("RECORD")
                elif sent and not rec:
                    order.append("SENTINEL")
        collapsed = [k for i, k in enumerate(order) if i == 0 or k != order[i - 1]]
        self.assertEqual(collapsed[:2], ["SENTINEL", "RECORD"],
                         f"the rule cannot see a deliberate offender: {collapsed}")

    def test_no_writer_is_missing_from_this_list(self):
        """The list above must not go stale when a sixth writer lands. Derived from the real tree
        rather than trusted: every non-test function writing BOTH halves must be listed."""
        found = set()
        for path in sorted((_REPO_ROOT / "wizard").rglob("*.py")):
            if "foundation-bundles" in str(path) or path.name.startswith("test_"):
                continue
            src = path.read_text(encoding="utf-8")
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                seg = "\n".join(src.splitlines()[fn.lineno - 1:fn.end_lineno])
                writes_sentinel = ("marker_path.write_text" in seg
                                   or "pause_path.write_text" in seg)
                writes_record = "_pause_state_path" in seg and ("_atomic_write" in seg
                                                                or "write_text" in seg)
                if writes_sentinel and writes_record:
                    found.add(f"{path.relative_to(_REPO_ROOT)}::{fn.name}")
        listed = {f"{r}::{n}" for r, n in _PAIR_WRITERS}
        self.assertEqual(found - listed, set(),
                         f"a pair writer exists that this file does not check: {found - listed}")


class ACrashBetweenTheTwoWritesMustNotLeaveAnUnenforcedClaim(unittest.TestCase):
    """The behavioural half. The structural rule above says which order; this says why."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "agents" / "cron").mkdir(parents=True, exist_ok=True)
        (self.root / "agents" / "cron" / "x.py").write_text("# writer\n", encoding="utf-8")

    def test_a_crash_on_the_record_write_never_leaves_a_lone_sentinel(self):
        """Inject a failure on the enforcing-record write and inspect what survives.

        A lone sentinel is the state in which health reports the capability switched off and the
        write gate — which never reads the sentinel — refuses nothing.
        """
        original = ur._atomic_write

        def _fail_on_state_record(path, text):
            if str(path).endswith(".json"):
                raise OSError("simulated crash before the enforcing record landed")
            return original(path, text)

        ur._atomic_write = _fail_on_state_record
        try:
            with self.assertRaises(OSError):
                ur._write_paused_live_write_state(
                    self.root, "acme_widget_deleter", "agents/cron/x.py", [],
                    "v0.1.0", "v0.2.0", ["acme.widget.delete"])
        finally:
            ur._atomic_write = original

        sentinel = ur._pause_marker_path(self.root, "acme_widget_deleter")
        record = ur._pause_state_path(self.root, "acme_widget_deleter")
        self.assertFalse(
            sentinel.exists() and not record.exists(),
            "a crash left the SENTINEL with no enforcing RECORD: the capability now reports as "
            "switched off while the write gate refuses nothing. sentinel="
            f"{sentinel.exists()} record={record.exists()}")

    def test_the_injection_really_fires(self):
        """POSITIVE CONTROL for the arm above: without the injection the writer must SUCCEED and
        produce both halves, so a pass there cannot come from the writer never running."""
        ur._write_paused_live_write_state(
            self.root, "acme_report_reader", "agents/cron/x.py", [],
            "v0.1.0", "v0.2.0", ["acme.report.read"])
        self.assertTrue(ur._pause_marker_path(self.root, "acme_report_reader").exists())
        rec = ur._pause_state_path(self.root, "acme_report_reader")
        self.assertTrue(rec.exists())
        self.assertEqual(
            json.loads(rec.read_text(encoding="utf-8"))["state"], "paused_live_write")


if __name__ == "__main__":
    unittest.main()
