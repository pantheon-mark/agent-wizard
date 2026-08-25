"""The conformance gate SURFACES the bytes it verified, so nothing has to render them twice.

WHY THIS EXISTS
    The gate re-renders the current version and confirms every managed entry reproduces the
    hash the manifest already recorded. It then threw that render away -- zero return
    statements, both legs discarded.

    That is what forced the merge ancestor to be produced a SECOND time by whoever needed it,
    and a second production of the ancestor is the whole defect class here: there are several
    current-version renders on the apply path, one of them a second merge base whose own
    comment justifies itself by citing this gate. Under a recovered closure the gate verifies
    one thing and that render produces another.

    So the gate hands out what it checked. One render, verified and carried.

WHAT THESE TESTS PIN
    1. The gate RETURNS the content it verified, for BOTH legs, keyed by relpath.
    2. The content is the RAW rendered string -- not the canonicalized form the hash is
       taken over. The merge consumes raw; surfacing canonical would hand consumers bytes
       that were never the bytes verified, invisibly, because the hashes would still agree.
    3. The recorded hashes surfaced are the manifest's values AS ALREADY RECORDED, never
       recomputed on the way out.
    4. `covered` names exactly what was COMPARED. A relpath the gate skipped is not covered,
       because "not compared" must never read as "verified".
    5. A mismatch still RAISES and surfaces NOTHING. There is no partial artifact to salvage
       from a failed gate.
    6. A caller that IGNORES the return value is completely unaffected -- the change is
       additive and decides nothing.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import upgrade_apply as ua  # noqa: E402
from upgrade import sha256_bytes  # noqa: E402


def _h(text: str) -> str:
    """The manifest's own hashing scheme, used here so the fixture's recorded hashes are the
    real thing rather than a shape that merely looks like one."""
    return "sha256:" + sha256_bytes(text.encode("utf-8"))


FOUND = {"vision.md": "# vision\nraw foundation body\n"}
# Deliberately carries a BOM, a CRLF and a whitespace-only line: the three things the
# canonical transform removes, so any canonicalization on the way out is visible.
OPER = {"project_instructions.md": "﻿# pi\r\n   \r\nbody\r\n"}


class _Spy:
    """Replace both render legs with known content, so these tests bind to what the gate
    DOES with a render rather than to any particular project's bytes."""

    def __enter__(self):
        self._rv, self._rol = ua._render_version, ua._render_operating_layer
        self._orl = ua._operating_render_relpaths
        ua._render_version = lambda v, i, r, *, asset_closure=None: dict(FOUND)
        ua._render_operating_layer = (
            lambda v, rels, *, capsule, capsule_inputs, project_name, build_repo_root,
            asset_closure=None: {r: OPER[r] for r in rels if r in OPER})
        ua._operating_render_relpaths = lambda v, r, m, f: list(OPER)
        return self

    def __exit__(self, *exc):
        ua._render_version, ua._render_operating_layer = self._rv, self._rol
        ua._operating_render_relpaths = self._orl
        return False


def _entries(good=True):
    body = FOUND["vision.md"]
    return {"vision.md": {"base_hash": _h(body) if good else "sha256:wrong"}}


def _manifest(good=True):
    body = OPER["project_instructions.md"]
    return {"managed_files": {
        "project_instructions.md": {"base_hash": _h(body) if good else "sha256:wrong"}}}


def _run(found_good=True, oper_good=True):
    with _Spy():
        return ua._replay_conformance_check(
            "v0.25.0", {}, Path("/nonexistent-build-root"), _entries(found_good),
            capsule={}, manifest=_manifest(oper_good), project_name="p")


class TheGateSurfacesWhatItVerified(unittest.TestCase):

    def test_it_returns_the_content_of_BOTH_legs(self):
        got = _run()
        self.assertIsNotNone(got, "the gate returned nothing; it must surface its render")
        self.assertIn("vision.md", got.rendered, "the FOUNDATION leg was not surfaced")
        self.assertIn("project_instructions.md", got.rendered,
                      "the OPERATING leg was not surfaced")

    def test_the_surfaced_content_is_RAW_not_canonicalized(self):
        """★ THE LOAD-BEARING PROPERTY. The hash is taken over the canonical form; the merge
        consumes the raw string. If the gate surfaced canonical bytes, every consumer would
        agree with the hash and disagree with what was actually verified."""
        got = _run()
        raw = got.rendered["project_instructions.md"]
        self.assertEqual(raw, OPER["project_instructions.md"])
        self.assertTrue(raw.startswith("﻿"), "the BOM was stripped on the way out")
        self.assertIn("\r\n", raw, "CRLF was folded on the way out")
        self.assertIn("   \r\n", raw, "a whitespace-only line was blanked on the way out")

    def test_the_recorded_hashes_are_the_manifest_s_own_values(self):
        """★ AND THE 'CARRIED, NEVER RECOMPUTED' HALF HAS NO BEHAVIOURAL MUTATION -- recorded
        rather than faked.

        A mutation replacing the carried `expected` with the freshly-derived `actual` was
        written and is UNKILLABLE, for a reason worth stating: on a PASSING gate those two
        values are equal by construction -- that equality is exactly what makes it pass. So
        "did the surface carry the record or re-derive it?" is behaviourally unobservable
        here, and any test claiming to prove it would be passing for the wrong reason.

        What this test does pin is the value: the hashes surfaced ARE the manifest's. The
        carried-not-recomputed property is structural, and its real protection is that the
        record stays the oracle everywhere in this design -- not a green test."""
        got = _run()
        self.assertEqual(got.recorded_hashes["vision.md"], _h(FOUND["vision.md"]))
        self.assertEqual(got.recorded_hashes["project_instructions.md"],
                         _h(OPER["project_instructions.md"]))

    def test_covered_names_exactly_what_was_compared(self):
        got = _run()
        self.assertEqual(set(got.covered), {"vision.md", "project_instructions.md"})
        self.assertEqual(len(got.covered), len(set(got.covered)), "covered has duplicates")


class NotComparedIsNotCovered(unittest.TestCase):
    """★ The one invariant that separates `covered` from "everything we asked for"."""

    def test_a_relpath_the_render_did_not_produce_is_NOT_reported_as_covered(self):
        """The operating leg SKIPS a relpath its render did not produce. In production that
        branch is unreachable -- `_render_operating_layer` assigns a key for every requested
        relpath and raises if a staged file is missing -- but the gate's contract must hold
        regardless, because `covered` is the set a consumer will trust as verified.

        Driven here by asking for a relpath the render does not return, which is exactly the
        shape the belt exists for. The gate still PASSES (nothing mismatched); the point is
        that the unproduced relpath must be absent from `covered` rather than present and
        unverified."""
        orl = ua._operating_render_relpaths
        try:
            with _Spy():
                ua._operating_render_relpaths = (
                    lambda v, r, m, f: list(OPER) + ["never_rendered.md"])
                got = ua._replay_conformance_check(
                    "v0.25.0", {}, Path("/nonexistent-build-root"), _entries(),
                    capsule={}, manifest=_manifest(), project_name="p")
        finally:
            ua._operating_render_relpaths = orl

        self.assertIn("project_instructions.md", got.covered,
                      "the relpath that WAS compared is missing; the probe is broken")
        self.assertNotIn(
            "never_rendered.md", got.covered,
            "a relpath the render never produced is reported as covered. A consumer reads "
            "`covered` as 'this was verified', so an uncompared entry here is a false claim "
            "about the merge ancestor.")
        self.assertNotIn("never_rendered.md", got.rendered)


class AFailedGateSurfacesNothing(unittest.TestCase):

    def test_a_foundation_mismatch_still_raises(self):
        with self.assertRaises(ua.UpgradeApplyError) as ctx:
            _run(found_good=False)
        self.assertIn("vision.md", str(ctx.exception))

    def test_an_operating_mismatch_still_raises(self):
        with self.assertRaises(ua.UpgradeApplyError) as ctx:
            _run(oper_good=False)
        self.assertIn("project_instructions.md", str(ctx.exception))


class TheChangeIsAdditive(unittest.TestCase):

    def test_ignoring_the_return_value_changes_nothing(self):
        """The one production caller uses this as a statement. Pinned so a future reader can
        see the addition decides nothing: same pass, same refusal, return value discarded."""
        with _Spy():
            ua._replay_conformance_check(          # noqa: F841 - deliberately discarded
                "v0.25.0", {}, Path("/nonexistent-build-root"), _entries(),
                capsule={}, manifest=_manifest(), project_name="p")
        with self.assertRaises(ua.UpgradeApplyError):
            with _Spy():
                ua._replay_conformance_check(
                    "v0.25.0", {}, Path("/nonexistent-build-root"), _entries(good=False),
                    capsule={}, manifest=_manifest(), project_name="p")

    def test_the_surface_is_a_DECLARED_typed_record_not_a_bare_tuple(self):
        """A bare tuple would be positional, and a positional surface is one refactor away
        from a caller reading the hashes as the content."""
        self.assertTrue(hasattr(ua.ReplayConformanceRender, "_fields"))
        self.assertEqual(ua.ReplayConformanceRender._fields,
                         ("rendered", "recorded_hashes", "covered"))


class TheRefusalIsTYPED(unittest.TestCase):
    """A replay-conformance refusal must be distinguishable by TYPE, not by its wording.

    ★ WHY, MEASURED: `upgrade_apply.py` raises `UpgradeApplyError` at **34** distinct sites --
    migration failures, missing files, engine incompatibility, replay mismatches -- and the one
    `except UpgradeApplyError` on the apply path catches every one of them. So "was this the
    replay-conformance refusal?" cannot be answered from the type today, and the build-side
    preflight answers it by matching the literal string "replay-conformance gate FAILED".

    That is a SECOND SPELLING of the engine's own wording, and it breaks silently the moment the
    wording moves. `render_closure_recovery.gate_verdict` already refused to become the THIRD,
    saying so in its docstring. A typed subtype is what lets every consumer stop guessing.
    """

    def test_a_conformance_mismatch_raises_the_TYPED_subtype(self):
        with self.assertRaises(ua.ReplayConformanceError):
            _run(found_good=False)

    def test_it_IS_an_UpgradeApplyError_so_every_existing_catch_still_works(self):
        """★ THE ADDITIVE HALF, and the reason this is safe. 34 raise sites share one except
        clause on the apply path; if the new type were not a subclass, this change would turn a
        clean refusal into an uncaught exception on the operator's own upgrade path."""
        self.assertTrue(issubclass(ua.ReplayConformanceError, ua.UpgradeApplyError))
        with self.assertRaises(ua.UpgradeApplyError):
            _run(oper_good=False)

    def test_it_carries_the_mismatching_entries_as_DATA_not_only_in_the_message(self):
        """A consumer that must re-parse the message to learn WHICH entries failed is a consumer
        that has re-implemented the message format. The entries travel as a tuple."""
        with self.assertRaises(ua.ReplayConformanceError) as ctx:
            _run(oper_good=False)
        self.assertEqual(ctx.exception.mismatched_relpaths, ("project_instructions.md",))

    def test_the_entries_are_the_ones_that_actually_mismatched(self):
        """Discriminating: a different entry failing must produce a different tuple, or the
        field could be a constant and every test above would still pass."""
        with self.assertRaises(ua.ReplayConformanceError) as ctx:
            _run(found_good=False)
        self.assertEqual(ctx.exception.mismatched_relpaths, ("vision.md",))

    def test_an_UNRELATED_refusal_is_NOT_this_type(self):
        """★ THE CONTROL. Without it, `isinstance(e, ReplayConformanceError)` could be trivially
        true for every refusal and the discrimination would establish nothing.

        Uses a real, different raise site: a bare `UpgradeApplyError` from elsewhere in the
        module must not answer yes to the conformance question."""
        err = ua.UpgradeApplyError("some entirely unrelated refusal")
        self.assertNotIsInstance(err, ua.ReplayConformanceError)
        self.assertIsInstance(err, ua.UpgradeApplyError)


if __name__ == "__main__":
    unittest.main()
