"""Historical render-closure recovery: enumerating candidate sources, and adjudicating them.

WHY THIS EXISTS
    A version-pinned render reads MAINTAINED, UNVERSIONED assets. When one of those assets
    is legitimately edited, every already-emitted project's recorded document hashes stop
    being reproducible and the next upgrade refuses. Repairing an EXISTING project needs the
    assets AS THEY WERE when that project was emitted.

    Those bytes survive on the operator's own disk. The tool refuses to update itself
    without first copying the whole toolkit to a timestamped sibling, and it never prunes
    those copies -- so every toolkit that has ever updated holds at least one preserved
    copy, and no update proceeds without one.

WHAT THESE TESTS PIN
    1. Enumeration is a DECLARED, ORDERED list of source kinds -- never a directory scan
       for anything that happens to look like a registry.
    2. A preserved copy that carries no registry at all is NOT a candidate. A candidate
       naming a path that does not exist is not a weaker candidate, it is not one.
    3. Adjudication accepts the FIRST candidate that verifies, and reports what it tried.
    4. A candidate that does NOT verify is NEVER accepted. Verification is whole-set --
       reproducing some recorded hashes and not others is WRONG, not partial, because it
       would supply a wrong merge base for the entries it missed.
    5. "Could not establish" is NOT "established that nothing works". An undetermined
       verification must surface as undetermined rather than being folded into a refusal,
       for the same reason the preflight ranks its error state above its mismatch list.
    6. This module holds NO comparison of its own. The existing conformance gate already
       requires every entry to reproduce; a second whole-set comparison here would be a
       second copy of one decision, which is the defect shape this codebase has produced
       most often.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _make_registry(root: Path, shape: str = "markdown-CC", high: str = "m") -> None:
    """Give a candidate ROOT every asset the closure declares, so it qualifies.

    A candidate is all-or-nothing: a root carrying some of the assets would produce a
    closure mixing historical and ambient sources, which reproduces a state that never
    existed. The contents here only have to EXIST -- what they say is the adjudicator's
    problem, not the enumerator's."""
    import render_closure_recovery as rcr
    for field, rel in rcr.asset_relpaths().items():
        target = root / rel
        if field == "model_tiers_dir":
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{shape}.json").write_text(json.dumps({"model_tiers": {"high": high}}))
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("{}")


class Enumeration(unittest.TestCase):
    """Which places are looked in, in what order, and what is NOT looked in."""

    def _toolkit(self, td: Path, backups=(), installed=True) -> Path:
        toolkit = td / "agent-wizard"
        if installed:
            _make_registry(toolkit)
        else:
            toolkit.mkdir(parents=True, exist_ok=True)
        for name in backups:
            _make_registry(td / f"agent-wizard.bak-{name}")
        return toolkit

    def test_the_source_kinds_are_a_DECLARED_set(self):
        """A declared set, so a new source cannot join the recovery path silently."""
        import render_closure_recovery as rcr
        self.assertEqual(
            rcr.DECLARED_CLOSURE_SOURCES,
            (rcr.SOURCE_INSTALLED_TOOLKIT, rcr.SOURCE_SELF_UPDATE_BACKUP),
            "the source kinds must be a declared, ordered tuple")

    def test_installed_first_then_backups_NEWEST_FIRST(self):
        """Order is deterministic. Any accepted candidate is equally valid -- acceptance
        means it reproduced EVERY recorded hash -- so order is a cost and reporting
        choice, and it must still be stable rather than filesystem-arbitrary."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            # Deliberately scrambled creation order.
            toolkit = self._toolkit(td, backups=("20260624-094342",
                                                 "20260817-164504",
                                                 "20260712-163958"))
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.source for c in got],
                         [rcr.SOURCE_INSTALLED_TOOLKIT,
                          rcr.SOURCE_SELF_UPDATE_BACKUP,
                          rcr.SOURCE_SELF_UPDATE_BACKUP,
                          rcr.SOURCE_SELF_UPDATE_BACKUP])
        self.assertEqual([c.label for c in got[1:]],
                         ["agent-wizard.bak-20260817-164504",
                          "agent-wizard.bak-20260712-163958",
                          "agent-wizard.bak-20260624-094342"],
                         "preserved copies must be offered newest-first")

    def test_a_preserved_copy_carrying_NO_registry_is_not_a_candidate(self):
        """Not a weaker candidate -- not one. Admitting it would spend a verification on a
        path that cannot produce a base, and report `differs` where the truth is `absent`."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit(td, backups=("20260817-164504",))
            (td / "agent-wizard.bak-20260101-000000").mkdir(parents=True)
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.label for c in got],
                         ["agent-wizard", "agent-wizard.bak-20260817-164504"],
                         "a preserved copy with no assets must be skipped entirely")

    def test_a_root_carrying_only_SOME_assets_is_NOT_a_candidate(self):
        """★ ALL-OR-NOTHING, and this is the fail-closed half of the closure design.

        A root holding three of the four assets would produce a closure mixing HISTORICAL
        and AMBIENT sources -- a render of a state that never existed on anyone's disk. It
        could even reproduce the recorded hashes by luck if the missing asset happens not to
        have moved, and then it would be accepted as a verified historical closure while
        being no such thing. Not a weaker candidate: not one."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit(td, backups=("20260817-164504",))
            partial = td / "agent-wizard.bak-20260101-000000"
            _make_registry(partial)
            # Remove exactly ONE declared asset -- the minimum that makes it partial.
            victim = partial / rcr.asset_relpaths()["corpus_pack_path"]
            self.assertTrue(victim.exists(), "positive control: the asset was created")
            victim.unlink()
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertNotIn("agent-wizard.bak-20260101-000000", [c.label for c in got],
                         "a root missing ONE declared asset was offered as a candidate; a "
                         "partial closure mixes historical and ambient sources")
        self.assertEqual(len(got), 2, "the two COMPLETE roots must still be offered")

    def test_an_installed_toolkit_with_no_registry_yields_no_installed_candidate(self):
        """Symmetric to the case above, and it is the REAL shape after the update that
        breaks conformance: the installed copy has already been replaced."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit(td, backups=("20260817-164504",), installed=False)
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.source for c in got], [rcr.SOURCE_SELF_UPDATE_BACKUP])

    def test_every_candidate_carries_a_closure_naming_its_own_registry(self):
        """The candidate is what gets handed to the render, so its closure must point at
        that candidate's own asset and not at the ambient one."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit(td, backups=("20260817-164504",))
            got = rcr.enumerate_candidate_closures(toolkit)
            for c in got:
                for field in type(c.closure)._fields:
                    value = getattr(c.closure, field)
                    self.assertIsNotNone(
                        value,
                        f"{c.label}: closure field {field} is None. A PARTIAL closure mixes "
                        "historical and ambient assets and reproduces a state that never "
                        "existed -- a candidate is all-or-nothing")
                    self.assertTrue(Path(value).exists())
                    self.assertIn(c.label, str(value),
                                  f"{field} must point INSIDE this candidate, not at the "
                                  "ambient asset")


class AssetRelpathDerivation(unittest.TestCase):
    """Where each asset sits below a toolkit root is DERIVED from the resolver that already
    resolves it, never re-spelled here. Four assets, four resolvers, one derivation."""

    def test_one_relpath_per_DECLARED_closure_field(self):
        """★ THE PIN THAT KEEPS THIS HONEST. If a field is added to the closure and no
        resolver is named for it, enumeration would silently produce candidates missing that
        asset -- a partial closure, which is the one thing a candidate may not be. Adding a
        field fails HERE until someone says where its ambient copy comes from."""
        import render_closure_recovery as rcr
        from bundle_templates import RenderAssetClosure
        self.assertEqual(set(rcr.asset_relpaths()), set(RenderAssetClosure._fields))

    def test_each_relpath_matches_what_its_OWN_resolver_produces(self):
        """Derived, not asserted: each is checked against the function the running code
        actually calls, so a layout change moves both together or fails loudly."""
        import render_closure_recovery as rcr
        from model_tiers import default_registry_dir
        from corpus_loader import default_corpus_pack_path, default_corpus_contract_path
        from manifest_contract import default_contract_path
        expected = {
            "model_tiers_dir": default_registry_dir(),
            "corpus_pack_path": default_corpus_pack_path(),
            "corpus_contract_path": default_corpus_contract_path(),
            "hash_baseline_contract_path": default_contract_path(),
        }
        got = rcr.asset_relpaths()
        self.assertEqual(set(got), set(expected), "resolver set and relpath set disagree")
        for field, ambient in expected.items():
            ambient = Path(ambient).resolve()
            self.assertTrue(str(ambient).endswith(str(got[field])),
                            f"{field}: derived {got[field]} is not the tail of {ambient}")
        # POSITIVE CONTROL: the four relpaths are DISTINCT, so a derivation collapsing them
        # onto one asset could not pass this by accident.
        self.assertEqual(len(set(map(str, got.values()))), 4)

    def test_a_LAYOUT_CHANGE_refuses_rather_than_looking_in_the_wrong_place(self):
        """If a resolver stops landing under a root that contains its own module, the layout
        has moved. Guessing would silently enumerate candidates from the wrong directory and
        report `no candidates` -- fail-closed, but for a reason nobody could see."""
        import model_tiers
        import render_closure_recovery as rcr
        original = model_tiers.default_registry_dir
        elsewhere = Path(tempfile.gettempdir()).resolve() / "not-under-any-toolkit"
        try:
            model_tiers.default_registry_dir = lambda: elsewhere
            with self.assertRaises(rcr.ClosureRecoveryError):
                rcr.asset_relpaths()
        finally:
            model_tiers.default_registry_dir = original
        # And the guard is not a one-way street: the real layout still resolves.
        self.assertEqual(len(rcr.asset_relpaths()), 4)


class Adjudication(unittest.TestCase):
    """The safety argument: the EXISTING record is the oracle, the recovered data is the
    claim. Nothing here rewrites a recorded hash and nothing here compares one."""

    def _candidates(self, n=3):
        import render_closure_recovery as rcr
        from bundle_templates import RenderAssetClosure
        return [rcr.ClosureCandidate(source=rcr.SOURCE_SELF_UPDATE_BACKUP,
                                     label=f"cand{i}",
                                     closure=RenderAssetClosure(model_tiers_dir=Path("/x")))
                for i in range(n)]

    def test_the_FIRST_verifying_candidate_is_accepted_and_later_ones_are_not_tried(self):
        import render_closure_recovery as rcr
        cands = self._candidates(3)
        seen = []

        def verify(candidate):
            seen.append(candidate.label)
            return (rcr.VERDICT_CONFORMS if candidate.label == "cand1"
                    else rcr.VERDICT_DIFFERS)

        out = rcr.adjudicate(cands, verify)
        self.assertIsNotNone(out.accepted)
        self.assertEqual(out.accepted.label, "cand1")
        self.assertEqual(seen, ["cand0", "cand1"],
                         "adjudication must stop at the first candidate that verifies")
        self.assertEqual(out.verdicts, [("cand0", rcr.VERDICT_DIFFERS),
                                        ("cand1", rcr.VERDICT_CONFORMS)])

    def test_a_candidate_that_DIFFERS_is_never_accepted(self):
        """Whole-set: verification already requires every recorded entry to reproduce, so
        a `differs` verdict means WRONG, not close. There is no partial acceptance."""
        import render_closure_recovery as rcr
        out = rcr.adjudicate(self._candidates(2),
                             lambda c: rcr.VERDICT_DIFFERS)
        self.assertIsNone(out.accepted)
        self.assertFalse(out.undetermined)
        self.assertEqual([v for _, v in out.verdicts],
                         [rcr.VERDICT_DIFFERS, rcr.VERDICT_DIFFERS])

    def test_an_UNDETERMINED_verification_is_not_reported_as_a_refusal(self):
        """"Could not establish" and "established that nothing works" are different facts.
        Folding the first into the second would claim we ruled a candidate out when we
        never read it."""
        import render_closure_recovery as rcr
        cands = self._candidates(2)

        def verify(candidate):
            if candidate.label == "cand0":
                return (rcr.VERDICT_UNDETERMINED, "permission denied reading the registry")
            return rcr.VERDICT_DIFFERS

        out = rcr.adjudicate(cands, verify)
        self.assertIsNone(out.accepted)
        self.assertTrue(out.undetermined,
                        "an undetermined verification must surface as undetermined")
        self.assertIn("permission denied", " ".join(out.undetermined))

    def test_a_conforming_candidate_wins_even_after_an_undetermined_one(self):
        """An undetermined earlier candidate must not poison a later conforming one:
        acceptance is a property of the accepted candidate's OWN render and stays
        true whatever happened while reading a different directory. (Acceptance is
        a VERIFIED RECONSTRUCTION over the covered surface -- not byte-identity and
        not provenance; see the module docstring.)"""
        import render_closure_recovery as rcr
        cands = self._candidates(2)

        def verify(candidate):
            if candidate.label == "cand0":
                return (rcr.VERDICT_UNDETERMINED, "unreadable")
            return rcr.VERDICT_CONFORMS

        out = rcr.adjudicate(cands, verify)
        self.assertIsNotNone(out.accepted)
        self.assertEqual(out.accepted.label, "cand1")

    def test_an_EMPTY_candidate_list_refuses_and_says_so(self):
        """No candidates is its own outcome. It must not read as "checked and found none
        that work"."""
        import render_closure_recovery as rcr
        out = rcr.adjudicate([], lambda c: rcr.VERDICT_CONFORMS)
        self.assertIsNone(out.accepted)
        self.assertEqual(out.verdicts, [])
        self.assertTrue(out.no_candidates)

    def test_an_unknown_verdict_string_REFUSES_rather_than_being_treated_as_pass(self):
        """Nothing may pass by default. A verifier returning something unrecognised is a
        programming error, and the safe reading of an unrecognised verdict is not `pass`."""
        import render_closure_recovery as rcr
        with self.assertRaises(ValueError):
            rcr.adjudicate(self._candidates(1), lambda c: "probably fine")


class GateVerdict(unittest.TestCase):
    """The tri-state comes from RUNNING the existing gate and reading WHICH failure it
    was -- by exception TYPE, never by matching its message text. The message is already
    spelled by the engine and by the build-side preflight; a third spelling here would be
    a re-spelled shared string, and it would break the moment the wording changed."""

    def _candidate(self):
        import render_closure_recovery as rcr
        from bundle_templates import RenderAssetClosure
        return rcr.ClosureCandidate(source=rcr.SOURCE_SELF_UPDATE_BACKUP, label="c",
                                    closure=RenderAssetClosure(model_tiers_dir=Path("/x")))

    def test_a_clean_return_is_CONFORMS(self):
        import render_closure_recovery as rcr
        verdict, _ = rcr.gate_verdict(self._candidate(), check=lambda closure: None)
        self.assertEqual(verdict, rcr.VERDICT_CONFORMS)

    def test_the_engines_own_refusal_type_is_DIFFERS(self):
        """The gate reached a verdict and the verdict was "does not reproduce"."""
        import render_closure_recovery as rcr
        from upgrade_apply import UpgradeApplyError

        def check(closure):
            raise UpgradeApplyError("gate refused: base_hash != re-rendered hash")

        verdict, reason = rcr.gate_verdict(self._candidate(), check=check)
        self.assertEqual(verdict, rcr.VERDICT_DIFFERS)
        self.assertIn("re-rendered", reason)

    def test_any_OTHER_exception_is_UNDETERMINED_and_names_its_type(self):
        """An unreadable registry is not evidence that the closure is wrong. Reporting it
        as DIFFERS would rule out a candidate nobody ever read."""
        import render_closure_recovery as rcr

        def check(closure):
            raise PermissionError("registry unreadable")

        verdict, reason = rcr.gate_verdict(self._candidate(), check=check)
        self.assertEqual(verdict, rcr.VERDICT_UNDETERMINED)
        self.assertIn("PermissionError", reason)


class CandidateHardening(unittest.TestCase):
    """A candidate root is an ORDINARY DIRECTORY on the operator's disk. Nothing establishes
    that the backup writer created it, so every property the recovery path relies on has to
    be checked rather than assumed. Raised by a cross-vendor round against my own code.

    What is checked here: the asset is the KIND the loader expects, it is not a SYMLINK, and
    it RESOLVES INSIDE the candidate root. What is NOT claimed: provenance. A directory that
    reproduces the record is evidence about rendered output, never proof it is historical."""

    def _toolkit_with(self, td: Path, backups=("20260817-164504",)) -> Path:
        toolkit = td / "agent-wizard"
        _make_registry(toolkit)
        for b in backups:
            _make_registry(td / f"agent-wizard.bak-{b}")
        return toolkit

    def test_a_SYMLINKED_asset_disqualifies_its_candidate(self):
        """A symlink escapes the candidate root: the closure would name a path inside the
        backup while the bytes come from somewhere else entirely -- including, in the case
        that matters, the AMBIENT tree the recovery exists to avoid reading."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            bak = td / "agent-wizard.bak-20260817-164504"
            victim = bak / rcr.asset_relpaths()["corpus_pack_path"]
            self.assertTrue(victim.is_file(), "positive control: the asset was created")
            elsewhere = td / "outside-the-candidate.json"
            elsewhere.write_text("{}")
            victim.unlink()
            victim.symlink_to(elsewhere)
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.label for c in got], ["agent-wizard"],
                         "a candidate whose asset is a SYMLINK was still offered")

    def test_a_symlink_pointing_INSIDE_the_candidate_still_disqualifies_it(self):
        """★ THE CASE ONLY THE SYMLINK CHECK CATCHES, and it exists because a mutation
        SURVIVED. Removing the symlink check left the suite green -- not because the guard
        was inert, but because the other test's symlink pointed OUTSIDE and the containment
        check caught it instead. Two guards, mutually redundant, neither independently
        pinned. Cause (c), disproved in both directions rather than assumed.

        Here the link stays INSIDE the root, so containment passes and only the symlink
        check can refuse. It must: a link is a second name for bytes this candidate does not
        own, and an asset that is a pointer is not the asset."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            bak = td / "agent-wizard.bak-20260817-164504"
            victim = bak / rcr.asset_relpaths()["corpus_pack_path"]
            sibling = victim.parent / "some-other-file.json"
            sibling.write_text("{}")
            victim.unlink()
            victim.symlink_to(sibling)          # INSIDE the candidate root
            self.assertTrue(victim.resolve().is_relative_to(bak.resolve()),
                            "positive control: this link really does stay inside the root, "
                            "so the containment check cannot be what refuses it")
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.label for c in got], ["agent-wizard"],
                         "an INSIDE-pointing symlink was accepted; only the symlink check "
                         "can catch this one and it did not")

    def test_an_asset_reached_through_a_SYMLINKED_PARENT_disqualifies_its_candidate(self):
        """★ THE CASE ONLY THE CONTAINMENT CHECK CATCHES -- the mirror of the test above.

        The asset file itself is a perfectly ordinary regular file and `is_symlink()` on it
        is False, so the symlink check sees nothing. Its PARENT DIRECTORY is the link, and
        the bytes live outside the candidate entirely. Only resolving the full path and
        requiring containment refuses this."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            bak = td / "agent-wizard.bak-20260817-164504"
            rel = rcr.asset_relpaths()["corpus_pack_path"]
            real_dir = td / "outside-corpus"
            real_dir.mkdir()
            (real_dir / Path(rel).name).write_text("{}")
            victim_parent = bak / Path(rel).parent
            import shutil
            shutil.rmtree(victim_parent)
            victim_parent.symlink_to(real_dir)          # the PARENT is the link
            asset = bak / rel
            self.assertTrue(asset.is_file(), "positive control: the asset reads as a file")
            self.assertFalse(asset.is_symlink(),
                             "positive control: the ASSET is not a symlink, so the symlink "
                             "check cannot be what refuses it")
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.label for c in got], ["agent-wizard"],
                         "an asset reached through a SYMLINKED PARENT was accepted; only "
                         "the containment check can catch this one and it did not")

    def test_a_WRONG_KIND_disqualifies_its_candidate(self):
        """The registry field names a DIRECTORY and the other three name FILES. A path of the
        wrong kind is not a weaker candidate -- the loader cannot read it at all."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            bak = td / "agent-wizard.bak-20260817-164504"
            registry = bak / rcr.asset_relpaths()["model_tiers_dir"]
            self.assertTrue(registry.is_dir(), "positive control: it is a directory")
            import shutil
            shutil.rmtree(registry)
            registry.write_text("not a directory")     # a FILE where a DIRECTORY is required
            got = rcr.enumerate_candidate_closures(toolkit)
        self.assertEqual([c.label for c in got], ["agent-wizard"],
                         "a candidate whose registry is a FILE was still offered")

    def test_an_INCOMPLETE_candidate_is_REPORTED_not_silently_skipped(self):
        """★ SILENCE IS THE WRONG ANSWER HERE, and the reason is forward-looking.

        All-or-nothing is keyed on TODAY's declared field set. The day a FIFTH asset joins
        the closure, every legitimate older preserved copy becomes 'incomplete' -- and if
        incompleteness is silent, the operator gets 'no recovery source was found' with no
        way to tell a missing backup from a schema that moved underneath it.

        So an incomplete root must be NAMED, with the field it lacks. This does not make it
        a candidate; it makes the reason legible."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            partial = td / "agent-wizard.bak-20260101-000000"
            _make_registry(partial)
            (partial / rcr.asset_relpaths()["corpus_contract_path"]).unlink()
            got = rcr.enumerate_candidate_closures(toolkit)
            rejected = rcr.rejected_candidates(toolkit)
        self.assertNotIn("agent-wizard.bak-20260101-000000", [c.label for c in got])
        joined = " ".join(f"{label}: {why}" for label, why in rejected)
        self.assertIn("agent-wizard.bak-20260101-000000", joined,
                      "an incomplete root was skipped with no reason recorded")
        self.assertIn("corpus_contract_path", joined,
                      "the reason must name the FIELD that was missing, so a closure-schema "
                      f"change is distinguishable from an absent backup. got: {joined}")

    def test_rejected_candidates_is_EMPTY_when_every_root_is_complete(self):
        """The positive control for the test above: the reject list must not fire on healthy
        roots, or its presence in a refusal would mean nothing."""
        import render_closure_recovery as rcr
        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = self._toolkit_with(td)
            self.assertEqual(rcr.rejected_candidates(toolkit), [])


class WritesNothing(unittest.TestCase):
    """Cannot-ship condition: NO WRITE ON ANY PATH -- asserted, not intended.

    CONTENT HASHING IS THE WRONG INSTRUMENT for this claim on its own: a write producing
    identical bytes is still a write and hashing cannot see it. So this audits the
    interpreter with `sys.addaudithook`, which fires on the event regardless of the bytes.

    Its blind spot is the mirror image -- an fd-relative operation carries no path this hook
    can attribute -- which is why the real-data half of this condition was discharged with a
    CONTENT FINGERPRINT over the whole project tree as well. Each instrument covers what the
    other cannot see, and neither is claimed to be sufficient alone."""

    def test_enumeration_and_adjudication_perform_ZERO_writes(self):
        import sys as _sys
        import render_closure_recovery as rcr

        seen = []
        armed = {"on": False}
        write_modes = set("wxa+")

        def hook(event, args):
            if not armed["on"]:
                return
            try:
                if event == "open" and args[1] and set(str(args[1])) & write_modes:
                    seen.append((event, str(args[0])))
                elif event in ("os.rename", "os.remove", "os.mkdir", "os.rmdir",
                               "os.truncate", "shutil.copyfile", "shutil.move",
                               "shutil.rmtree"):
                    seen.append((event, str(args[0]) if args else ""))
            except Exception:
                seen.append(("HOOK-ERROR", event))

        _sys.addaudithook(hook)

        with tempfile.TemporaryDirectory() as _td:
            td = Path(_td)
            toolkit = td / "agent-wizard"
            _make_registry(toolkit)
            _make_registry(td / "agent-wizard.bak-20260817-164504")

            # POSITIVE CONTROL FIRST. A hook that failed to install would report zero for
            # every subject, and zero is exactly what this test exists to produce.
            armed["on"] = True
            (td / "control.tmp").write_text("x")
            armed["on"] = False
            self.assertTrue([s for s in seen if "control.tmp" in s[1]],
                            "the audit hook does not fire; every zero below is meaningless")
            seen.clear()

            armed["on"] = True
            try:
                candidates = rcr.enumerate_candidate_closures(toolkit)
                rcr.adjudicate(candidates, lambda c: rcr.VERDICT_DIFFERS)
            finally:
                armed["on"] = False

        self.assertTrue(candidates, "positive control: the run had candidates to process")
        self.assertEqual(seen, [],
                         f"enumeration/adjudication performed write events: {seen[:5]}")


class NoSecondComparison(unittest.TestCase):
    """Structural. The conformance gate is the ONE whole-set comparison in this codebase;
    this module must delegate to it rather than grow a second one."""

    def test_this_module_hashes_nothing_and_reads_no_recorded_hash(self):
        """★ ASKED OF THE AST, NOT OF THE TEXT -- and the earlier version's failure is why.

        This test first searched the raw source for `sha256` / `base_hash` / `hashlib`. That
        is a text tool answering a question about code structure, which this codebase treats
        as a defect in its own right, and it went red the moment the module's docstring was
        corrected to EXPLAIN what the recorded hash normalizes. The claim was still true --
        the module hashes nothing -- but the proxy could not tell prose from behaviour.

        The property is: no EXECUTABLE reference to hashing or to a recorded hash. Asked of
        identifiers, calls, attributes and imports, docstrings and comments are irrelevant by
        construction, and the module stays free to describe the boundary it observes."""
        import ast
        import render_closure_recovery as rcr

        tree = ast.parse(Path(rcr.__file__).read_text())
        identifiers = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                identifiers.add(node.id)
            elif isinstance(node, ast.Attribute):
                identifiers.add(node.attr)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # DEFINITIONS COUNT. The first version of this query collected only Name /
                # Attribute / Import and could not see a `def` at all -- so a hand-rolled
                # `def sha256_of(...)` here would have passed it. The positive control below
                # is what caught that, by failing on this module's own function name.
                identifiers.add(node.name)
            elif isinstance(node, ast.arg):
                identifiers.add(node.arg)
            elif isinstance(node, ast.Import):
                identifiers.update(a.asname or a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                identifiers.add(node.module or "")
                identifiers.update(a.asname or a.name for a in node.names)

        # POSITIVE CONTROL: the query must SEE this module's real identifiers, or every
        # absence below would be the query failing rather than the property holding.
        self.assertIn("adjudicate", identifiers,
                      "the AST query found none of this module's own names; every zero "
                      "below would be meaningless")

        for forbidden in ("sha256", "sha256_bytes", "base_hash", "hashlib",
                          "canonicalize_bytes"):
            self.assertNotIn(
                forbidden, identifiers,
                f"{forbidden!r} is EXECUTED in this module: the whole-set comparison "
                "belongs to the conformance gate, and a second copy of it here is the "
                "defect shape this design exists to avoid")


if __name__ == "__main__":
    unittest.main()
