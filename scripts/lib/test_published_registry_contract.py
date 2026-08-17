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


# The bundle version from which a migration-manifest `artifact_notes` value MUST be a
# mapping carrying a non-empty `benefit`. Prospective, exactly like
# `BUNDLE_MANIFEST_SCHEMA_ENGINE_COMPAT`'s own "applies prospectively" rule: released
# bundles are frozen byte-copies and cannot be repaired, so a check quantified over all of
# them would fire forever with no legal action that could satisfy it -- the
# check-that-bricks-everything trap.
#
# DERIVED BY MEASUREMENT, not chosen: reading every bundle's own notes map, the contiguous
# all-mapping run at the top of the version order begins at v0.23.0 and held at v0.24.0.
# Before it, v0.6.7..v0.22.0 are all bare strings and v0.6.6 is mixed. (The shape was a
# mapping at v0.6.1..v0.6.5, became a bare string, and was restored at v0.23.0 -- so this
# has already gone wrong twice, which is why it is checked rather than trusted.)
_ARTIFACT_NOTE_MAPPING_FLOOR = "v0.23.0"


def _version_tuple(version):
    """(major, minor, patch) for ordering. A non-numeric part sorts lowest so a malformed
    version can never be silently treated as ABOVE the floor and thereby exempted."""
    parts = []
    for p in str(version).lstrip("v").split("."):
        parts.append(int(p) if p.isdigit() else -1)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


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
        self.in_scope = [
            e for e in self.bundles
            if _version_tuple(e.get("foundation_bundle_version", "")) >= _version_tuple(
                _ARTIFACT_NOTE_MAPPING_FLOOR)
        ]

    def test_the_floor_selects_a_non_empty_set(self):
        """ANTI-VACUITY CONTROL, and it is not decoration. A floor raised above every
        published version would leave the check below quantified over nothing, and
        `assertEqual([], [])` over an empty scan reports success while establishing
        nothing -- the same family as `Ran 0 tests -- OK`. Assert the population first."""
        self.assertGreater(
            len(self.in_scope), 0,
            f"no published bundle is at or above {_ARTIFACT_NOTE_MAPPING_FLOOR}, so the "
            "note-shape check below scans nothing and its pass is vacuous")

    def test_every_in_scope_note_is_a_mapping_carrying_a_benefit(self):
        """The substantive check. Fails by NAMING the offending version and relpaths, so a
        reader knows which notes are inert rather than only that something is wrong."""
        offenders = []
        for entry in self.in_scope:
            version = entry.get("foundation_bundle_version", "<unknown>")
            bundle_dir = resolve_bundle_dir(_REGISTRY_PATH, self.registry, entry)
            manifest_path = bundle_dir / "migration-manifest.json"
            if not manifest_path.is_file():
                continue
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            notes = data.get("artifact_notes")
            if not isinstance(notes, dict):
                continue
            for relpath, note in sorted(notes.items()):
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


if __name__ == "__main__":
    unittest.main()
