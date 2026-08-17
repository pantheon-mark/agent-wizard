"""Contract tests for the REAL published registry (`wizard/registry/foundation-bundles.json`).

The registry is hand-maintained. A live operator-channel walk showed an operator system
fetching the public registry and 404-ing on bundle files because the entry `path` carried
the build-repo `wizard/` prefix that the subtree publish strips. The resolver
(`resolve_bundle_dir`) supports a toolkit-relative V2 schema; these tests pin the SHIPPED
registry to V2 so its paths are correct for the public clone, and require a per-entry
`changelog` so an upgrade preview has real "what's new" content.

These guard the data file itself (a future hand-edit re-introducing a V1 / `wizard/`-prefixed
path, or adding a bundle with no changelog, fails here).
"""

import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from upgrade import (  # noqa: E402
    REGISTRY_SCHEMA_V2,
    compute_bundle_manifest_sha256,
    compute_bundle_tree_sha256,
    load_registry,
    resolve_bundle_dir,
    resolve_toolkit_root,
    _registry_schema_version,
)

# wizard/scripts/lib/ -> parents[2] == wizard/ (the toolkit root in the build repo)
_TOOLKIT_ROOT = Path(__file__).resolve().parents[2]
_REGISTRY_PATH = _TOOLKIT_ROOT / "registry" / "foundation-bundles.json"


class PublishedRegistryContractTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(_REGISTRY_PATH.is_file(), f"registry not found at {_REGISTRY_PATH}")
        self.registry = load_registry(_REGISTRY_PATH)
        self.bundles = self.registry.get("bundles") or []
        self.assertTrue(self.bundles, "published registry has no bundles")

    def test_registry_is_schema_v2(self):
        """The shipped registry declares V2 so the resolver treats paths as toolkit-relative."""
        self.assertEqual(_registry_schema_version(self.registry), REGISTRY_SCHEMA_V2)

    def test_every_entry_path_is_toolkit_relative(self):
        """No `wizard/` build-repo prefix (it 404s on the subtree-published public clone),
        not absolute, and rooted at `foundation-bundles/`."""
        for entry in self.bundles:
            version = entry.get("foundation_bundle_version", "<unknown>")
            path = entry.get("path", "")
            with self.subTest(version=version):
                self.assertTrue(path, f"{version}: empty path")
                self.assertFalse(
                    path.startswith("wizard/"),
                    f"{version}: path {path!r} carries the build-repo `wizard/` prefix "
                    f"(404s on the public clone); use toolkit-relative `foundation-bundles/...`",
                )
                self.assertFalse(path.startswith("/"), f"{version}: path {path!r} is absolute")
                self.assertTrue(
                    path.startswith("foundation-bundles/"),
                    f"{version}: path {path!r} must be rooted at `foundation-bundles/`",
                )
                manifest = entry.get("manifest", "")
                self.assertFalse(
                    manifest.startswith("wizard/"),
                    f"{version}: manifest {manifest!r} carries the `wizard/` prefix",
                )

    def test_every_entry_has_changelog(self):
        """An upgrade preview reads `changelog` from the entry; without it 'what's new' is empty."""
        for entry in self.bundles:
            version = entry.get("foundation_bundle_version", "<unknown>")
            with self.subTest(version=version):
                changelog = entry.get("changelog")
                self.assertIsInstance(changelog, str, f"{version}: missing `changelog` string")
                self.assertTrue(changelog.strip(), f"{version}: empty `changelog`")

    def test_every_entry_declares_bundle_hashes_matching_the_real_bundle(self):
        """Upgrade integrity: each entry declares `bundle_tree_sha256` +
        `bundle_manifest_sha256` matching the actual resolved bundle dir, so `check` records
        the EXPECTED hash into the operator's approved resolution and `self-update` verifies the
        FETCHED bundle == approved. Computed LIVE here, so a future bundle edit (or a stale
        hand-typed hash) fails closed. Hash scope = full bundle dir (GATE-0: subtree-published
        byte-identical to the build copy, so reproducible on the operator's public clone)."""
        for entry in self.bundles:
            version = entry.get("foundation_bundle_version", "<unknown>")
            with self.subTest(version=version):
                bundle_dir = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
                declared_tree = entry.get("bundle_tree_sha256")
                declared_manifest = entry.get("bundle_manifest_sha256")
                self.assertIsInstance(
                    declared_tree, str, f"{version}: missing `bundle_tree_sha256`")
                self.assertIsInstance(
                    declared_manifest, str, f"{version}: missing `bundle_manifest_sha256`")
                self.assertEqual(
                    declared_tree, compute_bundle_tree_sha256(bundle_dir),
                    f"{version}: declared bundle_tree_sha256 != computed over the real bundle dir")
                self.assertEqual(
                    declared_manifest, compute_bundle_manifest_sha256(bundle_dir),
                    f"{version}: declared bundle_manifest_sha256 != computed over the real bundle")

    def test_v2_paths_resolve_to_real_bundle_dirs_in_build_repo(self):
        """Sanity: the V2 toolkit-relative paths resolve (build-repo layout) to dirs that exist."""
        toolkit_root = resolve_toolkit_root(_REGISTRY_PATH)
        self.assertEqual(toolkit_root, _TOOLKIT_ROOT)
        for entry in self.bundles:
            version = entry.get("foundation_bundle_version", "<unknown>")
            with self.subTest(version=version):
                resolved = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
                self.assertTrue(
                    resolved.is_dir(),
                    f"{version}: resolved bundle dir {resolved} does not exist",
                )


# Published bundles whose `artifact_notes` predate the mapping shape. EXEMPT BY NAME.
#
# WHY AN EXEMPTION EXISTS AT ALL. A released bundle is a frozen byte-copy whose whole-tree
# hash is pinned in this registry; it is never retro-edited. A check quantified over every
# bundle on disk would fire on these forever with no legal action that could satisfy it --
# the check-that-bricks-everything trap.
#
# WHY IT IS A DECLARED SET AND NOT AN ORDERING, which is the part worth reading. The first
# form of this scope computed exemption from a version ORDERING against a floor, and
# "exempt" meant "sorts below the floor". So the parse's failure direction WAS the exempting
# direction: an unparseable version sorted lowest and was exempted, and -- the case that
# actually reaches this code -- a version that merely READ low was exempted too. Measured
# rather than reasoned: driven at a fixture, `v0.2.5` (a plausible typo for `v0.25.0`)
# carrying a bare-string note passed GREEN, while `v0.26.0` was correctly caught. `v0.2.5`
# parses, so `load_registry`'s semver validation does not stop it. An exemption computed
# from a parse whose failure direction is "exempt" is a default-pass; a NAME is computed
# from nothing and has no failure direction. This also drops an incidental-structure join:
# a version's digits are not the fact being asked about -- "was this bundle already
# published with the old note shape" is -- and only a name answers that.
#
# SILENCE MEANS IN SCOPE. A version absent from this set is CHECKED, never exempted, so a
# new bundle must conform. The set is append-never by design: the correct response to a new
# non-conforming bundle is to fix the bundle, and adding a version here is a visible,
# reviewable edit rather than a silent widening.
#
# ENUMERATED BY MEASUREMENT over the published registry, not transcribed: every entry whose
# notes map is not wholly mapping-with-`benefit`. 22 all-bare-string, plus `v0.6.6`, which
# is mixed. `test_no_declared_exemption_is_dead` fails if any member does not need to be
# here, so a repaired or wrongly-listed version cannot sit in this set unnoticed.
# (The shape was a mapping at v0.6.1..v0.6.5, became a bare string, and was restored at
# v0.23.0 -- it has gone wrong twice, which is why it is checked rather than trusted.)
_ARTIFACT_NOTE_PRE_MAPPING_BUNDLES = frozenset({
    "v0.6.6",  # mixed: one mapping, one bare string
    "v0.6.7", "v0.6.8", "v0.6.9",
    "v0.7.0", "v0.8.0", "v0.9.0",
    "v0.10.0", "v0.10.1", "v0.10.2",
    "v0.11.0", "v0.12.0",
    "v0.13.0", "v0.13.1",
    "v0.14.0", "v0.15.0", "v0.16.0", "v0.17.0", "v0.18.0", "v0.19.0",
    "v0.20.0", "v0.21.0", "v0.22.0",
})


class ArtifactNoteShapeIsConsumableTest(unittest.TestCase):
    """A migration-manifest `artifact_notes` value must actually DELIVER its text.

    `upgrade.compute_upgrade_analysis` reads a note only as
    ``isinstance(note, dict) and note.get("benefit")``; anything else silently falls back
    to a generated ``"Improvement to your system's <filename>."``. So a note written as a
    bare string is not a note the operator ever sees -- the field is present, non-empty,
    and inert.

    Nothing anywhere checked this. It regressed at the v0.25.0 cut, where a carried-forward
    map of mappings was updated with bare strings: the two halves of one file disagreed in
    shape and every consistency check in the cut passed, because a json-vs-yaml agreement
    pin cannot see a shape error common to both sides.
    """

    def setUp(self):
        self.assertTrue(_REGISTRY_PATH.is_file(), f"registry not found at {_REGISTRY_PATH}")
        self.registry = load_registry(_REGISTRY_PATH)
        self.bundles = self.registry.get("bundles") or []
        self.assertTrue(self.bundles, "published registry has no bundles")
        # SILENCE MEANS IN SCOPE: the scanned set is every entry NOT named in the declared
        # exemption. No parse, no ordering, and therefore no failure direction that exempts.
        self.in_scope = [
            e for e in self.bundles
            if e.get("foundation_bundle_version", "") not in _ARTIFACT_NOTE_PRE_MAPPING_BUNDLES
        ]

    def _notes_in_scope(self):
        """Every (version, relpath, note) the scanned set actually presents. One reader, so
        the anti-vacuity control below and the substantive check cannot come to disagree
        about what was examined."""
        out = []
        for entry in self.in_scope:
            version = entry.get("foundation_bundle_version", "<unknown>")
            bundle_dir = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
            manifest_path = bundle_dir / "migration-manifest.json"
            if not manifest_path.is_file():
                continue
            notes = json.loads(manifest_path.read_text(encoding="utf-8")).get("artifact_notes")
            if not isinstance(notes, dict):
                continue
            for relpath, note in sorted(notes.items()):
                out.append((version, relpath, note))
        return out

    def test_the_scope_examines_a_non_empty_set_of_NOTES(self):
        """ANTI-VACUITY CONTROL, and it is not decoration.

        It asserts the population of NOTES, not of bundles, and the difference is the whole
        point: bundles in scope can carry no notes at all (four published versions have an
        empty notes map), so a non-empty BUNDLE count is compatible with zero notes examined
        and `assertEqual([], [])` reporting success over nothing -- the `Ran 0 tests -- OK`
        family. Assert what was actually looked at."""
        examined = self._notes_in_scope()
        self.assertGreater(
            len(examined), 0,
            "the scanned set presented NO notes at all, so the note-shape check below "
            "examined nothing and its pass would be vacuous")

    def test_no_declared_exemption_is_dead(self):
        """Every named exemption must still be EARNED, so the set cannot rot.

        Two ways it would otherwise rot silently: a version listed that never needed it
        (which would exempt a conforming bundle for no reason, and would hide a later
        regression in it), and a version whose notes were somehow brought into shape while
        its exemption stayed behind. Either way the correct edit is to remove the name, and
        this is what forces it. Also pins every member to a REAL registry entry, so a typo
        in the set cannot sit there exempting nothing."""
        registry_versions = {e.get("foundation_bundle_version") for e in self.bundles}
        unknown = sorted(_ARTIFACT_NOTE_PRE_MAPPING_BUNDLES - registry_versions)
        self.assertEqual(
            unknown, [],
            f"declared exemptions naming no registry entry (typo, or a removed bundle): {unknown}")
        dead = []
        for version in sorted(_ARTIFACT_NOTE_PRE_MAPPING_BUNDLES):
            entry = next(e for e in self.bundles
                         if e.get("foundation_bundle_version") == version)
            bundle_dir = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
            manifest_path = bundle_dir / "migration-manifest.json"
            if not manifest_path.is_file():
                continue
            notes = json.loads(manifest_path.read_text(encoding="utf-8")).get("artifact_notes")
            if not isinstance(notes, dict) or not notes:
                dead.append(f"{version} (no notes to exempt)")
                continue
            if all(isinstance(n, dict) and isinstance(n.get("benefit"), str)
                   and n["benefit"].strip() for n in notes.values()):
                dead.append(f"{version} (its notes already conform)")
        self.assertEqual(
            dead, [],
            "these exemptions are not needed and must be removed from "
            f"_ARTIFACT_NOTE_PRE_MAPPING_BUNDLES: {dead}")

    def test_every_in_scope_note_is_a_mapping_carrying_a_benefit(self):
        """The substantive check. Fails by NAMING the offending version and relpaths, so a
        reader knows which notes are inert rather than only that something is wrong."""
        offenders = []
        # ONE reader of the population, shared with the anti-vacuity control above, so the
        # two cannot come to disagree about what was examined.
        for version, relpath, note in self._notes_in_scope():
            if isinstance(note, dict) and isinstance(note.get("benefit"), str) \
                    and note["benefit"].strip():
                continue
            offenders.append(f"{version}:{relpath} ({type(note).__name__})")
        self.assertEqual(
            offenders, [],
            "these artifact_notes cannot reach an operator -- compute_upgrade_analysis "
            "uses a note only when it is a mapping with a non-empty `benefit`, so each of "
            f"these is replaced by a generated sentence: {offenders}")

    def test_the_yaml_sidecar_agrees_with_the_json_on_note_shape(self):
        """The json and yaml sidecars are required to stay in sync, and the cut that broke
        the shape asserted exactly that and passed. This asserts the pair agree on the
        SHAPE too, so a future edit cannot make both wrong together and read as consistent."""
        try:
            import yaml  # noqa: PLC0415 - optional at runtime; skip rather than fail
        except ImportError:  # pragma: no cover
            self.skipTest("PyYAML not available")
        for entry in self.in_scope:
            version = entry.get("foundation_bundle_version", "<unknown>")
            bundle_dir = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
            j = bundle_dir / "migration-manifest.json"
            y = bundle_dir / "migration-manifest.yaml"
            if not (j.is_file() and y.is_file()):
                continue
            with self.subTest(version=version):
                jn = json.loads(j.read_text(encoding="utf-8")).get("artifact_notes") or {}
                yn = yaml.safe_load(y.read_text(encoding="utf-8")).get("artifact_notes") or {}
                self.assertEqual(
                    {k: type(v).__name__ for k, v in sorted(jn.items())},
                    {k: type(v).__name__ for k, v in sorted(yn.items())},
                    f"{version}: json and yaml artifact_notes disagree on value shape")


class ArtifactNoteScopeAdmitsAnUnknownVersionTest(unittest.TestCase):
    """REGRESSION TEST FOR THE SCOPING DECISION ITSELF, not for today's registry contents.

    The scope must not EXEMPT a version merely because of how its version string sorts. The
    first form of this scope computed exemption from an ordering against a floor, where
    "exempt" meant "sorts below the floor" -- so any version that sorted low was silently
    exempted, whether because it failed to parse or because it simply read low. ``v0.2.5``
    is the dangerous case rather than ``vNEXT``: it parses cleanly, it is a plausible typo
    for ``v0.25.0``, and it therefore survives ``load_registry``'s semver validation and
    reaches this check, where the ordering exempted it.

    Written as a fixture drive rather than a unit call on a helper, deliberately: a test
    naming a symbol that only the FIXED code defines would fail with ``NameError`` against
    the old code, and a red for an import reason establishes nothing about the guard.
    Driving the real check at a registry this test controls makes the red the guard's own.

    The fixture patches the module's ``_REGISTRY_PATH`` -- the resolution point the checks
    read -- and restores it via ``addCleanup`` so a failure cannot leak a patched path into
    a sibling test.
    """

    #: A version that PARSES, sorts low, and is not a released bundle. Nothing upstream
    #: rejects it: `load_registry` validates semver and this satisfies it.
    UNKNOWN_LOW_VERSION = "v0.2.5"
    #: The control: a version that sorts high. Any scope catches this one, so it proves the
    #: fixture and the assertion work before the low-version case is believed.
    CONTROL_HIGH_VERSION = "v0.26.0"

    def _fixture_registry(self, version):
        """A toolkit-shaped registry: `version` carries a BARE-STRING note (inert), plus a
        conforming companion so a pass can never come from an empty scan."""
        import tempfile
        root = Path(tempfile.mkdtemp(prefix="artifact_note_scope_"))
        (root / "registry").mkdir()
        entries = []
        for v, note in ((version, "a bare string, therefore inert"),
                        ("v0.24.0", {"benefit": "a proper mapping"})):
            bundle_dir = root / "foundation-bundles" / v
            bundle_dir.mkdir(parents=True)
            (bundle_dir / "migration-manifest.json").write_text(
                json.dumps({"artifact_notes": {"some/file.py": note}}), encoding="utf-8")
            entries.append({
                "foundation_bundle_version": v, "path": f"foundation-bundles/{v}/",
                "manifest": f"foundation-bundles/{v}/manifest.yaml", "changelog": "x",
                "bundle_tree_sha256": "sha256:0", "bundle_manifest_sha256": "sha256:0",
                "source_commit": "deadbeef", "status": "prerelease",
            })
        path = root / "registry" / "foundation-bundles.json"
        path.write_text(json.dumps(
            {"schema_version": REGISTRY_SCHEMA_V2, "registry_schema_version": "v2",
             "bundles": entries}), encoding="utf-8")
        return path

    def _run_substantive_check_against(self, version):
        """Run the real substantive check against a fixture registry; return its failure
        message, or None if it passed. Asserts the patch LANDED before reading a result."""
        global _REGISTRY_PATH
        original = _REGISTRY_PATH
        self.addCleanup(lambda: globals().__setitem__("_REGISTRY_PATH", original))
        _REGISTRY_PATH = self._fixture_registry(version)
        self.assertNotEqual(_REGISTRY_PATH, original, "the fixture patch did not land")

        case = ArtifactNoteShapeIsConsumableTest(
            "test_every_in_scope_note_is_a_mapping_carrying_a_benefit")
        result = unittest.TestResult()
        case.run(result)
        # A red must be the GUARD's assertion, never an error. Surface an error loudly.
        self.assertEqual(
            [], [f"{t.id()}: {tb.strip().splitlines()[-1]}" for t, tb in result.errors],
            "the fixture errored instead of exercising the guard")
        self.assertEqual(result.testsRun, 1, "expected exactly one test to run")
        return result.failures[0][1] if result.failures else None

    def test_the_control_high_version_is_caught(self):
        """POSITIVE CONTROL, RUN FIRST. If a high-sorting unknown version were NOT caught,
        the low-version result below would say nothing about the scope's polarity -- it
        would just mean the fixture or the assertion is broken."""
        message = self._run_substantive_check_against(self.CONTROL_HIGH_VERSION)
        self.assertIsNotNone(
            message, f"{self.CONTROL_HIGH_VERSION} with a bare-string note was NOT caught; "
                     "the fixture does not exercise the guard")
        self.assertIn(self.CONTROL_HIGH_VERSION, message)

    def test_a_low_sorting_unknown_version_is_in_scope_not_exempt(self):
        """THE REGRESSION. A version this project has never published is IN SCOPE whatever
        its digits say. Exemption belongs to named, already-published bundles only."""
        message = self._run_substantive_check_against(self.UNKNOWN_LOW_VERSION)
        self.assertIsNotNone(
            message,
            f"{self.UNKNOWN_LOW_VERSION} carries a bare-string note and was EXEMPTED. "
            "Exemption must be by declared name, never computed from how a version string "
            "sorts: a version that sorts low is exempted whether it sorts low because it "
            "failed to parse or because it simply reads low, and both are default-passes.")
        self.assertIn(self.UNKNOWN_LOW_VERSION, message)


if __name__ == "__main__":
    unittest.main()
