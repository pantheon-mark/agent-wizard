"""Tests for the durable structural-compatibility record: the toolkit-side
writer that produces it, and the emitted battery that reads it and projects it.

The two sides are tested as one pair, because the property that matters is not
"each half works" but "the half that writes and the half that reads agree about
the same bytes." Every fixture project is built at the real emitted relative
paths inside a fresh temporary directory and given a real copy of the kernel
module, never a copytree of the dev tree.

WHERE THE INPUTS COME FROM, since it differs by case and the difference is the
point. The cases where the two sides must AGREE are driven producer-entrypoint
to consumer-entrypoint: the real writer records, and the real battery is then
asked about the same project, with nothing hand-built in between. The cases
where the record is damaged, stale or missing are hand-built, because the real
writer cannot be made to emit any of them -- which is why the agreeing cases are
not left to hand-built inputs.

What is under test, as properties:

  1. THE RECORD BINDS THREE THINGS. Each verdict carries the capability's
     identity, the digest of that capability's source, and the digest of the
     kernel module that declares what a capability must provide. A verdict that
     does not carry all three is not honoured.
  2. EVERY DEGENERATE CASE REFUSES, AND SAYS WHICH. Nothing recorded, no entry
     for this capability, a record that cannot be read, a record that is not the
     shape it claims, a record that no longer matches what is on disk, and a
     file this cannot digest each produce a refusal, and each names what to do
     about that case -- never a skip, never a pass. The cases are enumerated in
     the test classes below rather than counted here.
  3. THE BATTERY CLASSIFIES NOTHING. It never names the step the kernel calls,
     and it does not reach the classifier's module at all.
  4. THE TWO SIDES DIGEST THE SAME BYTES. Raw bytes on both sides, so a
     capability whose file uses CRLF line endings is not permanently stale.
"""

import ast
import hashlib
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

_AGENTS_LIB = Path(__file__).resolve().parents[2] / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

import capability_structural_compatibility as csc  # noqa: E402
import capability_compatibility_record as ccr  # noqa: E402
from external_write import capability_invariants  # noqa: E402
from external_write.command_manifest import (  # noqa: E402
    RECONCILE_COMMAND_NAME,
    find_command,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_KERNEL_RUNNER_SOURCE = (
    _REPO_ROOT / "wizard" / "agents" / "lib" / "external_write"
    / csc.KERNEL_RUNNER_BASENAME
)

#: The failure lines this check produces all start with this, exactly as every
#: other check in the battery labels its own lines. Tests assert on WHICH line
#: appeared, never merely that something failed.
#:
#: READ FROM THE MODULE, never re-spelled here. A local copy would keep the
#: negative tests honest -- they assert a line IS present -- while turning every
#: positive one vacuous under a rename: the filter would match nothing, the list
#: would come back empty, and `assertEqual(failures, [])` would pass while
#: establishing nothing.
_LABEL = capability_invariants._COMPATIBILITY_LABEL

_IMPLEMENTED_MODULE = '''"""A capability whose proposal step is written."""

from typing import Any, List

OP_KIND = "set_status"
SURFACE = "acme_crm"


def propose_operations(facade: Any, batch_id: str) -> List[Any]:
    """Work out what should change."""
    rows = facade.list_items()
    return [{"batch_id": batch_id, "rows": rows}] if rows else []
'''

_ABSENT_MODULE = '''"""A capability that never grew a proposal step."""

from typing import Any

OP_KIND = "set_status"
SURFACE = "acme_crm"


def build_facade(read_only_client: Any) -> Any:
    return read_only_client
'''


def _kernel_source_without_the_declaration():
    """The real kernel module with its declaration statement removed -- i.e. a
    project's copy of that file from before the declaration existed, which is the
    state every already-deployed operator project is in until a version carrying
    it is released.

    Built by deleting the module-level assignment from the REAL source rather than
    by writing a small stand-in, so the fixture is a kernel this project actually
    shipped in shape, and so it keeps parsing as Python -- the point of this case is
    a file that reads fine and simply does not state the contract."""
    source = _KERNEL_RUNNER_SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    for node in tree.body:
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == csc.ABI_DECLARATION_NAME
               for t in targets):
            del lines[node.lineno - 1:node.end_lineno]
            return "".join(lines)
    raise AssertionError(
        f"the real kernel no longer declares {csc.ABI_DECLARATION_NAME} at module "
        "scope, so this fixture cannot build the pre-declaration shape")


def _make_project(tmp, capabilities, *, with_kernel=True, kernel_source=None):
    """A fixture operator project: real kernel module, real capability sources,
    and a declared inventory naming exactly the capabilities passed in.

    `kernel_source`, when given, replaces the real kernel's text -- used only to
    build the pre-declaration shape above."""
    root = Path(tmp)
    (root / "agents" / "capabilities").mkdir(parents=True, exist_ok=True)
    (root / "agents" / "lib" / "external_write").mkdir(parents=True, exist_ok=True)
    (root / "security").mkdir(parents=True, exist_ok=True)
    if with_kernel:
        dest = root / "agents" / "lib" / "external_write" / csc.KERNEL_RUNNER_BASENAME
        if kernel_source is None:
            shutil.copyfile(_KERNEL_RUNNER_SOURCE, dest)
        else:
            dest.write_text(kernel_source, encoding="utf-8")
    for capability_id, source in capabilities.items():
        if source is None:
            continue
        (root / "agents" / "capabilities"
         / f"{capability_id}_capability.py").write_text(source, encoding="utf-8")
    (root / csc.DESCRIPTOR_SET_REL).write_text(
        json.dumps([{"id": cid} for cid in capabilities]), encoding="utf-8")
    return root


def _compatibility_failures(root, capability_id):
    """The battery's own failure lines for this capability that belong to the
    structural-compatibility check, via the battery's real entrypoint."""
    result = capability_invariants.check_capability_invariants(str(root), capability_id)
    return [f for f in result.failures if f.startswith(_LABEL)]


def _sha256(path):
    """Computed here with the stdlib over RAW BYTES, deliberately not through
    either side's own helper -- a digest checked against a value the code under
    test produced with the same call would be a value checked against itself."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _capability_path(root, capability_id):
    return Path(root) / "agents" / "capabilities" / f"{capability_id}_capability.py"


def _kernel_path(root):
    return (Path(root) / "agents" / "lib" / "external_write"
            / csc.KERNEL_RUNNER_BASENAME)


def _write_record(root, entries, *, schema=None, payload=None):
    """Hand-build the record file. Hand-built ON PURPOSE for the degenerate
    cases: the real writer cannot be made to emit a record that is malformed,
    truncated or stale, and those are exactly the shapes the reader has to
    refuse. The AGREEING case is proven separately against the real writer
    (`TestProducerToConsumer`), so no case rests on a hand-built input alone."""
    path = Path(root) / capability_invariants.COMPATIBILITY_RECORD_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    if payload is None:
        payload = {
            capability_invariants.COMPATIBILITY_SCHEMA_KEY:
                schema if schema is not None
                else capability_invariants.COMPATIBILITY_RECORD_SCHEMA,
            capability_invariants.COMPATIBILITY_VERDICTS_KEY: entries,
        }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _bound_entry(root, capability_id, *, compatible=True, reason="It is written.",
                 source_digest=None, abi_digest=None, recorded_id=None):
    """One verdict entry whose bindings are correct unless a test breaks one."""
    return {
        capability_invariants.COMPATIBILITY_CAPABILITY_ID_KEY:
            capability_id if recorded_id is None else recorded_id,
        capability_invariants.COMPATIBILITY_SOURCE_DIGEST_KEY:
            _sha256(_capability_path(root, capability_id)) if source_digest is None
            else source_digest,
        capability_invariants.COMPATIBILITY_ABI_DIGEST_KEY:
            _sha256(_kernel_path(root)) if abi_digest is None else abi_digest,
        capability_invariants.COMPATIBILITY_COMPATIBLE_KEY: compatible,
        capability_invariants.COMPATIBILITY_REASON_KEY: reason,
    }


class TestABoundRecordIsHonoured(unittest.TestCase):
    def test_a_verdict_bound_to_this_code_and_this_kernel_passes(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")])
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(failures, [])

    def test_a_recorded_refusal_is_projected_word_for_word(self):
        """The battery says what the classifier said. It does not re-word the
        verdict, and it does not work one out for itself."""
        reason = ("`acme_row_sync` has not been finished yet -- the step that "
                  "works out what to change is still a placeholder.")
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(
                root, "acme_row_sync", compatible=False, reason=reason)])
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn(reason, failures[0])


class TestNoRecordRefuses(unittest.TestCase):
    def test_a_project_with_no_record_refuses_this_capability(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("has not been recorded", failures[0])

    def test_a_record_that_covers_another_capability_does_not_cover_this_one(self):
        """The verdict is bound to a capability's IDENTITY. A record holding a
        clean verdict for a different capability says nothing about this one."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE,
                                       "beta_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "beta_row_sync")])
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("has not been recorded", failures[0])

    def test_a_record_that_covers_nothing_does_not_claim_to_cover_others(self):
        """Built by the REAL writer, from the project shape that produces it: an
        inventory whose only entry names no capability. The writer records
        successfully with nothing in it, and the sentence the operator then gets
        must not say the record covers other capabilities -- it covers none."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (Path(root) / csc.DESCRIPTOR_SET_REL).write_text(
                json.dumps([{"name": "nameless"}]), encoding="utf-8")
            outcome = ccr.record_capability_compatibility(root)
            self.assertTrue(outcome.recorded, outcome.operator_message)
            self.assertEqual(outcome.verdicts_written, 0)
            self.assertEqual(
                json.loads((Path(root) / ccr.COMPATIBILITY_RECORD_REL)
                           .read_text(encoding="utf-8"))[ccr.VERDICTS_KEY], [])

            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("has not been recorded", failures[0])
        self.assertNotIn("covers other capabilities", failures[0])
        self.assertIn("names no capability at all", failures[0])

    def test_a_capability_the_project_does_not_declare_is_told_to_declare_it(self):
        """Recording again cannot clear this one, so the repair does not say to
        record again first: the check is recorded for DECLARED capabilities, and
        this capability is not among them."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"beta_row_sync": _IMPLEMENTED_MODULE})
            (Path(root) / "agents" / "capabilities"
             / "acme_row_sync_capability.py").write_text(
                _IMPLEMENTED_MODULE, encoding="utf-8")
            ccr.record_capability_compatibility(root)
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("covers other capabilities", failures[0])
        self.assertIn(csc.DESCRIPTOR_SET_REL, failures[0])
        self.assertIn("listed", failures[0])

    def test_an_entry_recorded_under_another_identity_does_not_answer_for_this_one(self):
        """The digests can both match -- two capabilities can share a source --
        and the entry still does not answer for a capability it does not name."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(
                root, "acme_row_sync", recorded_id="beta_row_sync")])
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("has not been recorded", failures[0])


class TestAnUnreadableRecordRefuses(unittest.TestCase):
    def test_a_record_path_that_is_not_a_regular_file_refuses(self):
        """Distinguished from absent, and by ``os.stat`` rather than an
        existence test -- a path that is there and cannot be read as a file must
        not read as "there is nothing here"."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            record_path = Path(root) / capability_invariants.COMPATIBILITY_RECORD_REL
            record_path.mkdir(parents=True)
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("could not be read", failures[0])

    @unittest.skipIf(os.geteuid() == 0, "a superuser can read a mode-000 file")
    def test_a_record_file_that_cannot_be_opened_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            path = _write_record(root, [_bound_entry(root, "acme_row_sync")])
            os.chmod(str(path), 0o000)
            try:
                failures = _compatibility_failures(root, "acme_row_sync")
            finally:
                os.chmod(str(path), 0o600)
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("could not be read", failures[0])


class TestAMalformedRecordRefuses(unittest.TestCase):
    def _assert_malformed(self, root):
        failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("is damaged", failures[0])

    def test_a_record_that_is_not_json_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            path = Path(root) / capability_invariants.COMPATIBILITY_RECORD_REL
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{not json", encoding="utf-8")
            self._assert_malformed(root)

    def test_a_record_claiming_an_unknown_shape_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")],
                          schema="something-else-v9")
            self._assert_malformed(root)

    def test_a_record_whose_verdicts_are_not_a_list_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, None, payload={
                capability_invariants.COMPATIBILITY_SCHEMA_KEY:
                    capability_invariants.COMPATIBILITY_RECORD_SCHEMA,
                capability_invariants.COMPATIBILITY_VERDICTS_KEY: {"acme_row_sync": True},
            })
            self._assert_malformed(root)

    def test_an_entry_whose_verdict_is_not_a_plain_yes_or_no_refuses(self):
        """`"true"` is a string, not an answer. Anything that is not exactly a
        boolean is a damaged entry, never a pass."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            entry = _bound_entry(root, "acme_row_sync")
            entry[capability_invariants.COMPATIBILITY_COMPATIBLE_KEY] = "true"
            _write_record(root, [entry])
            self._assert_malformed(root)

    def test_an_entry_carrying_no_reason_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            entry = _bound_entry(root, "acme_row_sync", compatible=False)
            entry[capability_invariants.COMPATIBILITY_REASON_KEY] = ""
            _write_record(root, [entry])
            self._assert_malformed(root)

    def test_an_entry_whose_digests_are_not_digests_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(
                root, "acme_row_sync", source_digest=17)])
            self._assert_malformed(root)

    def test_an_entry_missing_a_field_refuses_rather_than_reading_as_stale(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            entry = _bound_entry(root, "acme_row_sync")
            del entry[capability_invariants.COMPATIBILITY_ABI_DIGEST_KEY]
            _write_record(root, [entry])
            self._assert_malformed(root)

    def test_two_answers_about_one_capability_is_not_an_answer(self):
        """And the refusal is one the operator can leave: recording again
        replaces the file, so the state cannot be entered and then be stuck."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [
                _bound_entry(root, "acme_row_sync"),
                _bound_entry(root, "acme_row_sync", compatible=False,
                             reason="a second, different answer"),
            ])
            self._assert_malformed(root)

            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

    def test_the_writer_never_produces_two_answers_about_one_capability(self):
        """A project that declares the same capability twice is the way this
        could happen by accident, so it is the way it is tested."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (Path(root) / csc.DESCRIPTOR_SET_REL).write_text(
                json.dumps([{"id": "acme_row_sync"}, {"id": "acme_row_sync"}]),
                encoding="utf-8")
            outcome = ccr.record_capability_compatibility(root)
            payload = json.loads(
                (Path(root) / ccr.COMPATIBILITY_RECORD_REL).read_text(encoding="utf-8"))
            self.assertEqual(outcome.verdicts_written, 1)
            self.assertEqual(len(payload[ccr.VERDICTS_KEY]), 1)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])


class TestAStaleRecordRefuses(unittest.TestCase):
    def test_editing_the_capability_after_a_clean_verdict_refuses(self):
        """The battery goes red on the DIGEST, not on a second opinion about
        the code: it never re-reads what the capability declares."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")])
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

            path = _capability_path(root, "acme_row_sync")
            path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n",
                            encoding="utf-8")
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("does not match", failures[0])

    def test_a_verdict_with_no_recorded_source_digest_never_matches(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(
                root, "acme_row_sync", source_digest=None)])
            entry = _bound_entry(root, "acme_row_sync")
            entry[capability_invariants.COMPATIBILITY_SOURCE_DIGEST_KEY] = None
            _write_record(root, [entry])
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("does not match", failures[0])

    def test_changing_the_kernel_after_a_clean_verdict_refuses(self):
        """The verdict is bound to the machinery that stated the contract, so a
        project that has moved to a different one is not still answered by it."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")])
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

            kernel = _kernel_path(root)
            kernel.write_text(kernel.read_text(encoding="utf-8") + "\n# newer\n",
                              encoding="utf-8")
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("does not match", failures[0])


class TestARefusalNamesARepairThatExists(unittest.TestCase):
    """A blocking condition has to name a repair that can actually be performed,
    and the two conditions this check produces need DIFFERENT repairs.

    STALE VERDICT -- the operator edited their capability, which is the ordinary
    case because editing it is the point. Cleared by re-running the check, so the
    refusal names the command that re-runs it, and that command is one the manifest
    enrolls. Bound to the manifest by the SAME STRING rather than by a second
    spelling: a re-spelled command is how a named repair comes to name something
    that no longer exists.

    NO CONTRACT STATED -- the project's copy of the file that runs capabilities
    predates the declaration, which is where every already-deployed project sits
    until a version carrying it is released. Re-running the check CANNOT clear
    this, so the refusal must not send the operator to the re-run: a repair that
    runs cleanly and changes nothing is worse than one that refuses, because it
    teaches the operator the instruction was followed.
    """

    def _manifest_prefix(self):
        entry = find_command(RECONCILE_COMMAND_NAME)
        self.assertIsNotNone(
            entry, "the re-run command must be enrolled in the manifest of "
                   "commands this project ships")
        self.assertTrue(entry.command_prefix.strip(),
                        "an empty prefix would make every assertion below vacuous")
        return entry.command_prefix

    def test_a_stale_verdict_names_the_command_the_manifest_enrolls(self):
        prefix = self._manifest_prefix()
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [],
                             "the fixture must start from a clean, bound verdict")

            path = _capability_path(root, "acme_row_sync")
            path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n",
                            encoding="utf-8")
            failures = _compatibility_failures(root, "acme_row_sync")

        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("does not match", failures[0],
                      "this must be the stale-verdict line, not another refusal")
        self.assertIn(prefix, failures[0])

    def test_the_re_run_command_clears_a_stale_verdict(self):
        """The property the naming rests on: performed exactly as named, it works.

        Driven through the real recorder, so this asserts the loop closes rather
        than that a string is present.

        WHAT THIS TEST DOES NOT ESTABLISH, named so the pair is not maintained
        apart: that the re-run command actually REACHES this recorder. That
        binding is real and guarded, but by a different test in a different file
        -- ``test_the_entry_point_invokes_the_recorder`` in
        ``test_migration_set_antidrift.py``, which reads the called names off the
        parsed entry point. Break that one and this one still passes, so a change
        to how the re-run is wired has to be checked against both."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            ccr.record_capability_compatibility(root)
            path = _capability_path(root, "acme_row_sync")
            path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n",
                            encoding="utf-8")
            self.assertNotEqual(_compatibility_failures(root, "acme_row_sync"), [],
                                "the block must be real before it can be cleared")

            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

    def test_a_kernel_that_states_no_contract_is_not_sent_to_the_re_run(self):
        """Recorded and read through both real entrypoints, so the sentence under
        test is the one an operator in this state actually sees."""
        prefix = self._manifest_prefix()
        with TemporaryDirectory() as tmp:
            root = _make_project(
                tmp, {"acme_row_sync": _IMPLEMENTED_MODULE},
                kernel_source=_kernel_source_without_the_declaration())
            outcome = ccr.record_capability_compatibility(root)
            self.assertTrue(outcome.recorded,
                            "this state records a refusing verdict; it does not "
                            "stop the pass recording anything")
            failures = _compatibility_failures(root, "acme_row_sync")

        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("cannot be checked yet", failures[0])
        self.assertNotIn(
            prefix, failures[0],
            "re-running the check cannot clear this, so naming the re-run would "
            "name a repair that leaves the operator exactly where they were")

    def test_a_kernel_that_states_no_contract_discloses_that_it_may_not_be_clearable(self):
        """The honest half. The operator is owed the condition that clears this AND
        the fact that they may be unable to reach it right now -- an update carrying
        the contract has to exist before it can be applied. Silence here reads as
        'do the update', which the engine then refuses."""
        with TemporaryDirectory() as tmp:
            root = _make_project(
                tmp, {"acme_row_sync": _IMPLEMENTED_MODULE},
                kernel_source=_kernel_source_without_the_declaration())
            ccr.record_capability_compatibility(root)
            failures = _compatibility_failures(root, "acme_row_sync")

        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        line = failures[0]
        self.assertIn("update this project with the wizard", line,
                      "the repair for this cause is a newer version, not a re-run")
        self.assertIn("no newer version", line,
                      "the operator must be told what it means when the wizard "
                      "says there is nothing to apply")
        self.assertIn("nothing further you can do", line,
                      "and told plainly that this state can be one they cannot "
                      "currently leave, rather than being left to infer it")


class TestWhatCannotBeCheckedRefuses(unittest.TestCase):
    def test_a_project_with_no_kernel_module_refuses(self):
        """Nothing to bind a verdict to means the verdict cannot be confirmed
        current -- which refuses, in its own words, rather than passing."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")])
            _kernel_path(root).unlink()
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("could not be checked", failures[0])

    def test_a_capability_whose_code_is_gone_refuses(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _write_record(root, [_bound_entry(root, "acme_row_sync")])
            _capability_path(root, "acme_row_sync").unlink()
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn("could not be checked", failures[0])


class TestTheBatteryStillNeverRaises(unittest.TestCase):
    def test_an_unanticipated_failure_becomes_a_refusal_not_a_traceback(self):
        """The battery's standing promise is that it never raises and never puts
        a traceback in front of an operator. Driven by making the reader itself
        blow up, which is the one thing the named refusals cannot cover."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])
            with mock.patch.object(capability_invariants,
                                   "_structural_compatibility_failure",
                                   side_effect=RuntimeError("boom")):
                result = capability_invariants.check_capability_invariants(
                    str(root), "acme_row_sync")
        self.assertFalse(result.ok)
        lines = [f for f in result.failures if f.startswith(_LABEL)]
        self.assertEqual(len(lines), 1, f"expected one line, got {result.failures!r}")
        self.assertNotIn("boom", lines[0])
        self.assertNotIn("Traceback", result.operator_message)


class TestCrlfSourcesRoundTrip(unittest.TestCase):
    def test_a_capability_written_with_windows_line_endings_is_not_stale(self):
        """Both sides digest RAW BYTES. Read through a text API instead and one
        side sees CRLF where the other sees LF, so a capability whose file uses
        Windows line endings would be permanently stale and could never be
        cleared by anything the operator did."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            path = _capability_path(root, "acme_row_sync")
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
            self.assertIn(b"\r\n", path.read_bytes())

            # Both sides for real: the writer records, and what it recorded is
            # the digest of the bytes on disk rather than of a normalised
            # reading of them.
            ccr.record_capability_compatibility(root)
            payload = json.loads(
                (Path(root) / ccr.COMPATIBILITY_RECORD_REL).read_text(encoding="utf-8"))
            entry = payload[ccr.VERDICTS_KEY][0]
            self.assertEqual(entry[ccr.CAPABILITY_SOURCE_DIGEST_KEY], _sha256(path))

            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(failures, [])


class TestTheRecordBindsThreeThings(unittest.TestCase):
    """Written by the REAL writer, read back as plain data."""

    def _record(self, root):
        outcome = ccr.record_capability_compatibility(root)
        self.assertTrue(outcome.recorded, outcome.operator_message)
        payload = json.loads(
            (Path(root) / ccr.COMPATIBILITY_RECORD_REL).read_text(encoding="utf-8"))
        return outcome, {e[ccr.CAPABILITY_ID_KEY]: e for e in payload[ccr.VERDICTS_KEY]}

    def test_each_verdict_carries_identity_source_digest_and_abi_digest(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE,
                                       "beta_row_sync": _ABSENT_MODULE})
            outcome, entries = self._record(root)

            self.assertEqual(outcome.verdicts_written, 2)
            self.assertEqual(set(entries), {"acme_row_sync", "beta_row_sync"})
            for capability_id, entry in entries.items():
                self.assertEqual(entry[ccr.CAPABILITY_SOURCE_DIGEST_KEY],
                                 _sha256(_capability_path(root, capability_id)))
                self.assertEqual(entry[ccr.ABI_DIGEST_KEY], _sha256(_kernel_path(root)))
                self.assertTrue(entry[ccr.REASON_KEY].strip())
            # The two capabilities differ only in whether the step is written,
            # so the verdicts must differ -- otherwise the record would be
            # carrying one answer for both and nothing here would notice.
            self.assertIs(entries["acme_row_sync"][ccr.COMPATIBLE_KEY], True)
            self.assertIs(entries["beta_row_sync"][ccr.COMPATIBLE_KEY], False)

    def test_the_reason_recorded_is_the_classifiers_own_words(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"beta_row_sync": _ABSENT_MODULE})
            _, entries = self._record(root)
            spoken = csc.classify_capability(root, "beta_row_sync").reason
        self.assertEqual(entries["beta_row_sync"][ccr.REASON_KEY], spoken)

    def test_two_capabilities_with_identical_code_still_get_their_own_entries(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE,
                                       "beta_row_sync": _IMPLEMENTED_MODULE})
            _, entries = self._record(root)
        self.assertEqual(set(entries), {"acme_row_sync", "beta_row_sync"})


class TestTheWriterRefusesRatherThanHalfBind(unittest.TestCase):
    def test_no_record_is_written_when_there_is_no_kernel_to_bind_to(self):
        """A record whose entries are bound to nothing would be a set of
        verdicts that can never be confirmed current. None is written."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE},
                                 with_kernel=False)
            outcome = ccr.record_capability_compatibility(root)
            self.assertFalse(outcome.recorded)
            self.assertFalse((Path(root) / ccr.COMPATIBILITY_RECORD_REL).exists())
        self.assertIn("could not be read", outcome.operator_message)

    def test_an_unreadable_inventory_leaves_the_existing_record_untouched(self):
        """The classifier RAISES when it cannot read which capabilities the
        project declares, and this catches it. It does not write an empty
        record: that would drop every verdict already bound and refuse every
        capability in the project over one unreadable file."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            self.assertTrue(ccr.record_capability_compatibility(root).recorded)
            record_path = Path(root) / ccr.COMPATIBILITY_RECORD_REL
            before = record_path.read_bytes()

            (Path(root) / csc.DESCRIPTOR_SET_REL).write_text("{oops", encoding="utf-8")
            outcome = ccr.record_capability_compatibility(root)
            after = record_path.read_bytes()

            self.assertFalse(outcome.recorded)
            self.assertEqual(before, after)
            # And the capability it already covers is still answered, so one
            # unreadable file has not blocked the project.
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

    def test_a_verdict_whose_code_cannot_be_digested_is_written_as_not_compatible(self):
        """The one case where the writer overrides what it was handed, and it
        only ever overrides towards refusal: a clean verdict about code this
        cannot digest could never be confirmed current, so it is recorded as not
        compatible rather than as a yes bound to nothing."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            _capability_path(root, "acme_row_sync").unlink()
            forged = [csc.CapabilityCompatibility(
                capability_id="acme_row_sync", state=csc.IMPLEMENTED,
                structurally_compatible=True, reason="it is fine, honestly")]
            with mock.patch.object(ccr, "classify_declared_capabilities",
                                   return_value=forged):
                outcome = ccr.record_capability_compatibility(root)
            self.assertTrue(outcome.recorded, outcome.operator_message)
            payload = json.loads(
                (Path(root) / ccr.COMPATIBILITY_RECORD_REL).read_text(encoding="utf-8"))
        entry = payload[ccr.VERDICTS_KEY][0]
        self.assertIs(entry[ccr.COMPATIBLE_KEY], False)
        self.assertIsNone(entry[ccr.CAPABILITY_SOURCE_DIGEST_KEY])
        self.assertNotIn("honestly", entry[ccr.REASON_KEY])

    def test_an_inventory_entry_with_no_identity_is_not_written(self):
        """A verdict with no capability to be about cannot be joined to
        anything, so it is left out -- and the count says so rather than
        quietly reading as a project with one capability."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            (Path(root) / csc.DESCRIPTOR_SET_REL).write_text(
                json.dumps([{"id": "acme_row_sync"}, {"name": "nameless"}]),
                encoding="utf-8")
            outcome = ccr.record_capability_compatibility(root)
            payload = json.loads(
                (Path(root) / ccr.COMPATIBILITY_RECORD_REL).read_text(encoding="utf-8"))
        self.assertEqual(outcome.verdicts_written, 1)
        self.assertEqual(len(payload[ccr.VERDICTS_KEY]), 1)


class TestProducerToConsumer(unittest.TestCase):
    """The writer's real entrypoint to the battery's real entrypoint, with
    nothing hand-built in between."""

    def test_a_written_step_is_recorded_then_read_back_clean(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            ccr.record_capability_compatibility(root)
            failures = _compatibility_failures(root, "acme_row_sync")
        self.assertEqual(failures, [])

    def test_a_missing_step_is_recorded_then_projected_word_for_word(self):
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"beta_row_sync": _ABSENT_MODULE})
            ccr.record_capability_compatibility(root)
            spoken = csc.classify_capability(root, "beta_row_sync").reason
            failures = _compatibility_failures(root, "beta_row_sync")
        self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
        self.assertIn(spoken, failures[0])

    def test_editing_the_capability_after_recording_turns_the_battery_red(self):
        """The battery goes red because the digest no longer matches, and it
        reaches no classifier to find that out -- the whole point of binding the
        verdict to the bytes it was made about."""
        with TemporaryDirectory() as tmp:
            root = _make_project(tmp, {"acme_row_sync": _IMPLEMENTED_MODULE})
            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])

            path = _capability_path(root, "acme_row_sync")
            path.write_text(path.read_text(encoding="utf-8").replace(
                "rows = facade.list_items()", "rows = facade.list_items()[:5]"),
                encoding="utf-8")
            failures = _compatibility_failures(root, "acme_row_sync")

            self.assertEqual(len(failures), 1, f"expected one line, got {failures!r}")
            self.assertIn("does not match", failures[0])
            # And the named repair actually clears it.
            ccr.record_capability_compatibility(root)
            self.assertEqual(_compatibility_failures(root, "acme_row_sync"), [])


class TestTheTwoSidesAgreeOnNames(unittest.TestCase):
    """Both sides declare their own copy of every name in the record, per this
    package's own each-module-declares-its-own convention. These are the pins
    that stop the two copies drifting apart into a record nothing reads."""

    def test_every_name_in_the_record_is_spelled_the_same_on_both_sides(self):
        pairs = {
            "COMPATIBILITY_RECORD_REL": (ccr.COMPATIBILITY_RECORD_REL,
                                         capability_invariants.COMPATIBILITY_RECORD_REL),
            "RECORD_SCHEMA": (ccr.RECORD_SCHEMA,
                              capability_invariants.COMPATIBILITY_RECORD_SCHEMA),
            "SCHEMA_KEY": (ccr.SCHEMA_KEY, capability_invariants.COMPATIBILITY_SCHEMA_KEY),
            "VERDICTS_KEY": (ccr.VERDICTS_KEY,
                             capability_invariants.COMPATIBILITY_VERDICTS_KEY),
            "CAPABILITY_ID_KEY": (ccr.CAPABILITY_ID_KEY,
                                  capability_invariants.COMPATIBILITY_CAPABILITY_ID_KEY),
            "CAPABILITY_SOURCE_DIGEST_KEY":
                (ccr.CAPABILITY_SOURCE_DIGEST_KEY,
                 capability_invariants.COMPATIBILITY_SOURCE_DIGEST_KEY),
            "ABI_DIGEST_KEY": (ccr.ABI_DIGEST_KEY,
                               capability_invariants.COMPATIBILITY_ABI_DIGEST_KEY),
            "COMPATIBLE_KEY": (ccr.COMPATIBLE_KEY,
                               capability_invariants.COMPATIBILITY_COMPATIBLE_KEY),
            "REASON_KEY": (ccr.REASON_KEY, capability_invariants.COMPATIBILITY_REASON_KEY),
        }
        self.assertEqual(len(pairs), 9)
        for name, (writer_side, reader_side) in pairs.items():
            self.assertEqual(writer_side, reader_side, name)

    def test_both_sides_look_for_the_kernel_module_in_the_same_place(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                csc.kernel_runner_path(root),
                root / capability_invariants.KERNEL_RUNNER_REL)

    def test_both_sides_derive_the_same_file_from_a_capability_id(self):
        """The writer digests the file the emitter authored for an id; the
        battery digests the file it resolves from the same id. Two derivations,
        and a project where they disagree is one where every verdict reads
        stale and nothing the operator does clears it.

        Asserted on the WHOLE PATH, not on the filename alone: the join has two
        legs and the directory is the other one. Each side names its own
        directory constant, and those two constants are pinned nowhere else --
        so a change to either, with the filenames still agreeing perfectly,
        produces exactly that unclearable staleness."""
        from capability_code_scaffold import (
            DEFAULT_CAPABILITIES_REL, module_stem_from_canonical_id,
        )
        from external_write.capability_identity import (
            CAPABILITIES_DIR_REL, CAPABILITY_FILE_SUFFIX,
        )
        root = Path("/somewhere/a-project")
        for capability_id in ("acme_row_sync", "beta", "x_y_z_capability_ish"):
            # The battery's own construction, spelled as check 8's caller spells
            # it, against the writer's own helper -- not against a third
            # rebuilding of the path written for this test.
            self.assertEqual(
                ccr._capability_source_path(root, capability_id),
                root / CAPABILITIES_DIR_REL / f"{capability_id}{CAPABILITY_FILE_SUFFIX}")
            self.assertEqual(f"{module_stem_from_canonical_id(capability_id)}.py",
                             f"{capability_id}{CAPABILITY_FILE_SUFFIX}")
        self.assertEqual(str(DEFAULT_CAPABILITIES_REL), CAPABILITIES_DIR_REL)


class TestTheBatteryClassifiesNothing(unittest.TestCase):
    """Counted over one file: the emitted battery's own source."""

    def setUp(self):
        self.battery_source = Path(
            capability_invariants.__file__).read_text(encoding="utf-8")
        self.kernel_source = _KERNEL_RUNNER_SOURCE.read_text(encoding="utf-8")
        self.entrypoint = csc.read_capability_module_abi(
            self.kernel_source)[csc.ENTRYPOINT_SYMBOL_KEY]

    def test_the_battery_never_names_the_step_the_kernel_calls(self):
        """The name is not spelled here -- it is read off the kernel's own
        declaration, so this cannot go stale against a renamed step. Positive
        control: the same needle in the kernel's own source, where it must
        appear."""
        self.assertGreater(self.kernel_source.count(self.entrypoint), 0)
        self.assertEqual(self.battery_source.count(self.entrypoint), 0)

    def test_the_battery_imports_nothing_from_the_classifier(self):
        """Gutting the classifier cannot change this file, because this file
        never reaches it. Asked of the IMPORT STATEMENTS through `ast`, not of
        the text: the record's own name happens to contain the classifier
        module's name, and a text search cannot tell a schema string from a
        dependency. Positive control: the enumeration finds the imports this
        file is already known to have, so an empty answer cannot pass."""
        imported = set()
        for node in ast.walk(ast.parse(self.battery_source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(f"{node.module}.{a.name}" for a in node.names)
        self.assertIn("external_write.scan", imported)
        self.assertIn("hashlib", imported)
        self.assertNotIn("capability_structural_compatibility", imported)
        self.assertFalse([m for m in imported if "structural_compatibility" in m],
                         f"the battery reaches the classifier: {sorted(imported)!r}")
        self.assertEqual(self.battery_source.count("classify_capability"), 0)
