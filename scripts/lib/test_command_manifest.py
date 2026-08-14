"""Tests for the Task C1 (Cut 1.1 Cluster C / F-78) command manifest --
`agents/lib/external_write/command_manifest.py`.

Covers:
  * CommandEntry construction validates command_class and the
    live_write<->writes_external agreement.
  * is_allowlist_eligible is the by-construction predicate: a live_write
    command is NEVER eligible, regardless of what writes_external says on a
    duck-typed entry that bypasses CommandEntry's own guard; a
    writes_external=True command is never eligible regardless of class.
  * The baseline manifest classifies bulk-review / capability_invariants /
    bulk-verify as read_only + allowlist-eligible, and
    "bulk-apply --target live" as live_write + NOT eligible.
  * allowlist_eligible_prefixes / manifest_as_dicts derive from the same
    entries and the same predicate -- never a second, independently
    -maintained eligibility list.
"""

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

_WIZARD = Path(__file__).resolve().parents[2]

from external_write import command_manifest as cm  # noqa: E402
from external_write.command_manifest import (  # noqa: E402
    BASELINE_COMMANDS,
    CommandEntry,
    CommandManifestError,
    LIVE_WRITE,
    PROJECT_LOCAL_WRITE,
    READ_ONLY,
    READ_ONLY_PII,
    RECONCILE_COMMAND,
    RECONCILE_COMMAND_NAME,
    allowlist_eligible_prefixes,
    find_command,
    is_allowlist_eligible,
    manifest_as_dicts,
)


class TestCommandEntryConstruction(unittest.TestCase):
    def test_valid_read_only_entry_constructs(self):
        entry = CommandEntry(
            name="x", command_prefix="python3 x.py", command_class=READ_ONLY,
            writes_external=False,
        )
        self.assertEqual(entry.command_class, READ_ONLY)

    def test_valid_read_only_pii_entry_constructs(self):
        entry = CommandEntry(
            name="x", command_prefix="python3 x.py", command_class=READ_ONLY_PII,
            writes_external=False,
        )
        self.assertEqual(entry.command_class, READ_ONLY_PII)

    def test_valid_live_write_entry_constructs(self):
        entry = CommandEntry(
            name="x", command_prefix="python3 x.py", command_class=LIVE_WRITE,
            writes_external=True,
        )
        self.assertEqual(entry.command_class, LIVE_WRITE)

    def test_valid_project_local_write_entry_constructs(self):
        entry = CommandEntry(
            name="x", command_prefix="python3 x.py", command_class=PROJECT_LOCAL_WRITE,
            writes_external=False,
        )
        self.assertEqual(entry.command_class, PROJECT_LOCAL_WRITE)

    def test_unrecognized_class_raises(self):
        with self.assertRaises(CommandManifestError):
            CommandEntry(
                name="x", command_prefix="python3 x.py", command_class="not_a_real_class",
                writes_external=False,
            )

    def test_live_write_with_writes_external_false_raises(self):
        # The two fields must agree at construction time -- a live_write entry
        # that does not also declare writes_external=True is an authoring bug,
        # caught here rather than shipped silently.
        with self.assertRaises(CommandManifestError):
            CommandEntry(
                name="x", command_prefix="python3 x.py", command_class=LIVE_WRITE,
                writes_external=False,
            )

    def test_read_only_with_writes_external_true_is_not_rejected_at_construction(self):
        # Deliberately NOT guarded at construction (only the live_write<->True
        # direction is) -- is_allowlist_eligible below is what must still deny
        # eligibility for this shape; see TestIsAllowlistEligibleByConstruction.
        entry = CommandEntry(
            name="x", command_prefix="python3 x.py", command_class=READ_ONLY,
            writes_external=True,
        )
        self.assertTrue(entry.writes_external)


class TestIsAllowlistEligibleByConstruction(unittest.TestCase):
    """The eligibility predicate itself must deny a live-write command no
    matter how the entry got constructed -- proves "you cannot mark a
    live-write command allowlist-eligible" is a property of the PREDICATE,
    not merely of well-behaved manifest authoring."""

    def test_read_only_not_writing_external_is_eligible(self):
        entry = CommandEntry(
            name="x", command_prefix="p", command_class=READ_ONLY, writes_external=False,
        )
        self.assertTrue(is_allowlist_eligible(entry))

    def test_read_only_pii_not_writing_external_is_eligible(self):
        entry = CommandEntry(
            name="x", command_prefix="p", command_class=READ_ONLY_PII, writes_external=False,
        )
        self.assertTrue(is_allowlist_eligible(entry))

    def test_live_write_is_never_eligible(self):
        entry = CommandEntry(
            name="x", command_prefix="p", command_class=LIVE_WRITE, writes_external=True,
        )
        self.assertFalse(is_allowlist_eligible(entry))

    def test_duck_typed_live_write_with_false_writes_external_is_still_ineligible(self):
        # This exact combination cannot be constructed as a real CommandEntry
        # (see test_live_write_with_writes_external_false_raises above) -- but
        # the predicate must independently deny it too, for any object that
        # merely LOOKS like an entry (e.g. one built by a future consumer that
        # does not route through CommandEntry at all). class alone is enough
        # to deny eligibility here, regardless of writes_external's value.
        fake_entry = SimpleNamespace(command_class=LIVE_WRITE, writes_external=False)
        self.assertFalse(is_allowlist_eligible(fake_entry))

    def test_duck_typed_mislabeled_read_only_that_writes_external_is_ineligible(self):
        # The reverse mislabeling: command_class says read_only but
        # writes_external is honestly True. writes_external alone is enough to
        # deny eligibility here, regardless of the (wrong) class.
        fake_entry = SimpleNamespace(command_class=READ_ONLY, writes_external=True)
        self.assertFalse(is_allowlist_eligible(fake_entry))

    def test_duck_typed_unknown_class_is_ineligible(self):
        fake_entry = SimpleNamespace(command_class="something_else", writes_external=False)
        self.assertFalse(is_allowlist_eligible(fake_entry))

    def test_project_local_write_is_ineligible_by_omission_not_by_a_second_rule(self):
        """The fourth class is denied because the predicate allows only the classes
        it was told to allow -- the same reason an unrecognized class is denied
        above. Nothing was added to `is_allowlist_eligible` for it, which is the
        point: a new class is ineligible until someone deliberately says otherwise,
        so forgetting is the safe direction.

        Asserted with writes_external=False, deliberately: with True the entry would
        be ineligible on the other conjunct too, and this test would pass without
        establishing anything about the class."""
        entry = CommandEntry(
            name="x", command_prefix="p", command_class=PROJECT_LOCAL_WRITE,
            writes_external=False,
        )
        self.assertFalse(is_allowlist_eligible(entry))
        self.assertNotIn(PROJECT_LOCAL_WRITE, cm._ELIGIBLE_CLASSES)
        self.assertIn(PROJECT_LOCAL_WRITE, cm._VALID_CLASSES)


class TestBaselineManifestClassification(unittest.TestCase):
    """The plan's own test intent: bulk-review / capability_invariants /
    bulk-verify classify read-only + allowlist-eligible; bulk-apply --target
    live classifies live_write + NOT eligible."""

    def test_capability_invariants_is_read_only_and_eligible(self):
        entry = find_command("capability_invariants")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.command_class, READ_ONLY)
        self.assertFalse(entry.writes_external)
        self.assertTrue(is_allowlist_eligible(entry))

    def test_bulk_review_is_read_only_and_eligible(self):
        entry = find_command("bulk-review")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.command_class, READ_ONLY)
        self.assertFalse(entry.writes_external)
        self.assertTrue(is_allowlist_eligible(entry))

    def test_bulk_verify_is_read_only_and_eligible(self):
        entry = find_command("bulk-verify")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.command_class, READ_ONLY)
        self.assertFalse(entry.writes_external)
        self.assertTrue(is_allowlist_eligible(entry))

    def test_bulk_apply_target_live_is_live_write_and_not_eligible(self):
        entry = find_command("bulk-apply --target live")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.command_class, LIVE_WRITE)
        self.assertTrue(entry.writes_external)
        self.assertFalse(is_allowlist_eligible(entry))

    def test_capability_health_is_read_only_and_eligible(self):
        entry = find_command("capability_health")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.command_class, READ_ONLY)
        self.assertTrue(is_allowlist_eligible(entry))

    def test_unknown_command_name_returns_none(self):
        self.assertIsNone(find_command("this-command-does-not-exist"))

    def test_operator_acceptance_is_live_write_and_never_eligible(self):
        entry = next(e for e in BASELINE_COMMANDS
                     if "operator_acceptance.py" in e.command_prefix)
        self.assertEqual(entry.command_class, LIVE_WRITE)
        self.assertFalse(is_allowlist_eligible(entry))

    def test_no_duplicate_names_in_baseline(self):
        names = [entry.name for entry in BASELINE_COMMANDS]
        self.assertEqual(len(names), len(set(names)), f"duplicate names in {names!r}")

    def test_every_baseline_entry_constructs_without_error(self):
        # BASELINE_COMMANDS is built at import time -- if any entry violated
        # CommandEntry.__post_init__'s guard, importing this module would
        # already have raised. This test just pins that the module DID import
        # and the tuple is non-empty and fully typed.
        self.assertTrue(len(BASELINE_COMMANDS) >= 5)
        for entry in BASELINE_COMMANDS:
            self.assertIsInstance(entry, CommandEntry)


class TestAllowlistEligiblePrefixes(unittest.TestCase):
    def test_contains_every_known_read_only_prefix(self):
        prefixes = allowlist_eligible_prefixes()
        for name in ("capability_invariants", "capability_health", "bulk-review", "bulk-verify"):
            entry = find_command(name)
            self.assertIn(entry.command_prefix, prefixes)

    def test_never_contains_the_live_write_prefix(self):
        prefixes = allowlist_eligible_prefixes()
        live_entry = find_command("bulk-apply --target live")
        self.assertNotIn(live_entry.command_prefix, prefixes)

    def test_prefix_count_matches_read_only_entry_count(self):
        eligible_count = sum(1 for e in BASELINE_COMMANDS if is_allowlist_eligible(e))
        self.assertEqual(len(allowlist_eligible_prefixes()), eligible_count)


class TestManifestAsDicts(unittest.TestCase):
    def test_round_trips_through_json(self):
        dicts = manifest_as_dicts()
        # Must be plain-JSON-serializable (Task C2's .sh hook shells to
        # python3 and expects a json.dumps()-able result).
        raw = json.dumps(dicts)
        reloaded = json.loads(raw)
        self.assertEqual(reloaded, dicts)

    def test_dict_keys_match_locked_design_field_names(self):
        dicts = manifest_as_dicts()
        self.assertTrue(dicts)
        for d in dicts:
            self.assertIn("class", d)
            self.assertIn("writes_external", d)
            self.assertIn("allowed_outputs", d)
            self.assertIsInstance(d["allowed_outputs"], list)

    def test_live_write_entry_reports_allowlist_eligible_false(self):
        dicts = manifest_as_dicts()
        live = next(d for d in dicts if d["name"] == "bulk-apply --target live")
        self.assertEqual(live["class"], LIVE_WRITE)
        self.assertTrue(live["writes_external"])
        self.assertFalse(live["allowlist_eligible"])

    def test_read_only_entries_report_allowlist_eligible_true(self):
        dicts = manifest_as_dicts()
        for name in ("capability_invariants", "capability_health", "bulk-review", "bulk-verify"):
            entry_dict = next(d for d in dicts if d["name"] == name)
            self.assertTrue(entry_dict["allowlist_eligible"], f"{name} should be eligible")


class TestEveryOperatorInvocableEntrypointIsAccountedFor(unittest.TestCase):
    """The manifest claims to classify **every** operator-invocable command this
    project ships. Until now nothing checked that against the entrypoints that
    actually exist: `test_allowlist_gate` and `test_operator_runnable_isolation`
    both iterate `BASELINE_COMMANDS`, so a module that grew a `__main__` without
    being enrolled left the claim quietly false and nothing red.

    This test closes that by pinning the INVENTORY rather than by judging modules.
    It discovers every non-test lib module with a `__main__` block (by AST, not by
    text), derives the enrolled set from the manifest's own prefixes, and requires
    the remainder to equal a declared list exactly. A module that grows a
    `__main__` is then in neither set and fails here, and a module that later gets
    enrolled has to be removed from the list — so either change is a visible,
    deliberate diff instead of a silent drift.

    `_NOT_MANIFEST_CLASSIFIED` is a factual record of what the manifest does not
    classify today, **not an endorsement that none of them should be**. It is the
    current state made visible; see this file's own history for why that is worth
    more than an invisible gap.
    """

    _EXTERNAL_WRITE_DIR = _AGENTS_LIB / "external_write"

    # Lib modules that ship a `__main__` and are NOT in the manifest today.
    # Adding to this list is a decision a reviewer sees in the diff.
    _NOT_MANIFEST_CLASSIFIED = frozenset({
        "acceptance_ceremony.py",
        "adapters.py",
        # capability_registration.py was here until its trial-declaration mode became
        # operator-invocable: the write gate now renders that command to the operator in a
        # refusal, so it is a way IN that a person is told to type. It is enrolled as
        # `record-trial-declaration` (LIVE_WRITE) and removed from this list, which is the
        # visible, deliberate diff this class exists to force.
        "capability_runner.py",
        "coverage_gate.py",
        "dependency_enrollment.py",
        "lifecycle_state.py",
        # suppressed_invocation.py is MACHINE-invoked and deliberately not
        # classified: the only caller is the pause guard inside an entrypoint
        # wrapper, which runs it as a subprocess when it fires. Enrolling it would
        # advertise -- and allowlist -- a command no operator should ever run, on a
        # manifest whose consumers are the allowlist build and the PreToolUse hook.
        # It writes nothing outside the project's own record of stopped runs.
        "suppressed_invocation.py",
    })

    def _modules_with_a_main_block(self):
        import ast
        found = set()
        for path in sorted(self._EXTERNAL_WRITE_DIR.glob("*.py")):
            if path.name.startswith("test_"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if (isinstance(node, ast.If)
                        and isinstance(node.test, ast.Compare)
                        and isinstance(node.test.left, ast.Name)
                        and node.test.left.id == "__name__"):
                    found.add(path.name)
                    break
        return found

    def _modules_the_manifest_enrolls(self, discovered):
        return {name for name in discovered
                if any(entry.command_prefix.endswith(f"/{name}")
                       for entry in BASELINE_COMMANDS)}

    def test_every_lib_entrypoint_is_either_enrolled_or_declared_unclassified(self):
        discovered = self._modules_with_a_main_block()
        self.assertTrue(discovered, "the AST sweep must find something")
        enrolled = self._modules_the_manifest_enrolls(discovered)
        self.assertEqual(
            discovered - enrolled, self._NOT_MANIFEST_CLASSIFIED,
            "a lib module that ships an operator-invocable `__main__` must be "
            "classified in command_manifest.BASELINE_COMMANDS, or listed here "
            "explicitly. Neither is not an option: the manifest's own claim is "
            "that it covers every operator-invocable command, and its consumers "
            "are the allowlist build and the PreToolUse hook.")

    def test_the_trial_recovery_entrypoint_is_enrolled(self):
        """The operator's only exit from an interrupted trial issues `undo_one`
        against their real surface — the same class as the acceptance CLI, which is
        enrolled as a live write for exactly that reason."""
        entry = find_command("trial-recovery")
        self.assertIsNotNone(
            entry, "the recovery command is operator-invocable and performs a "
                   "live external write; it must be classified")
        self.assertEqual(entry.command_class, LIVE_WRITE)
        self.assertTrue(entry.writes_external)
        self.assertFalse(is_allowlist_eligible(entry),
                         "a live write must never be auto-approved")

    def test_the_acknowledgement_entrypoint_is_enrolled_and_never_auto_approved(self):
        """The operator's only sanctioned exit from a needs-a-person writer is now a
        real command. It records the operator's OWN WORDS as their consent, so it is
        the one command that must never be auto-approved: an allowlisted entry would
        let an agent record an operator's decision without asking them, which is the
        forged-consent class, not a convenience.

        The manifest has no class for "writes a local consent record and must never
        be auto-approved", so LIVE_WRITE is the conservative fit -- and it is the
        same reasoning `operator-acceptance` is already enrolled under: that command
        performs no vendor mutation either, and is a live write because of what it
        authorizes."""
        entry = find_command("acknowledge-writer")
        self.assertIsNotNone(
            entry, "the acknowledgement command is operator-invocable and must be "
                   "classified")
        self.assertEqual(entry.command_class, LIVE_WRITE)
        self.assertTrue(entry.writes_external)
        self.assertFalse(is_allowlist_eligible(entry),
                         "an agent must never be able to record an operator's "
                         "accepted-risk decision without asking them")

    def test_the_acknowledgement_prefix_agrees_with_the_modules_own_constant(self):
        from external_write.writer_acknowledgement import (
            ACKNOWLEDGEMENT_ENTRYPOINT_REL,
        )
        entry = find_command("acknowledge-writer")
        self.assertEqual(entry.command_prefix,
                         f"python3 {ACKNOWLEDGEMENT_ENTRYPOINT_REL}")

    def test_the_bulk_review_prefix_agrees_with_the_scanners_own_constant(self):
        """The scanner's prefix is the command the state->action registry renders to
        CONFIRM a rebuilt writer, so the manifest entry and the registry's renderer
        must name the same file."""
        from external_write.scan import SCAN_ENTRYPOINT_REL
        entry = find_command("bulk-review")
        self.assertEqual(entry.command_prefix, f"python3 {SCAN_ENTRYPOINT_REL}")

    def test_the_trial_run_entrypoint_is_enrolled(self):
        """The operator's way IN to the trial protocol issues the registered
        adapter's own `apply_one` and `undo_one` against their real record. It
        always reverts, and that is NOT an argument for a softer class: the net
        effect is nothing, the behaviour is two real external writes per unit with
        a window between them in which the record IS changed. Classifying by
        intended net effect is the by-intent reasoning this manifest replaces."""
        entry = find_command("trial-run")
        self.assertIsNotNone(
            entry, "the trial command is operator-invocable and performs a live "
                   "external write; it must be classified")
        self.assertEqual(entry.command_class, LIVE_WRITE)
        self.assertTrue(entry.writes_external)
        self.assertFalse(is_allowlist_eligible(entry),
                         "a live write must never be auto-approved")

    def test_the_trial_run_prefix_agrees_with_the_modules_own_constant(self):
        from external_write.trial_executor import TRIAL_ENTRYPOINT_REL
        entry = find_command("trial-run")
        self.assertEqual(entry.command_prefix,
                         f"python3 {TRIAL_ENTRYPOINT_REL}")

    def test_the_two_trial_entrypoints_are_BOTH_inside_the_pinned_inventory(self):
        """POSITIVELY, not by subtraction. The inventory test above passes as long
        as `discovered - enrolled` equals the declared list -- which it does both
        when a module is enrolled and when the AST sweep stops finding its
        `__main__` at all. A trial entrypoint that lost its `__main__` (or was
        renamed) would leave that test green and the protocol unreachable, which
        is the failure this cut exists to end, so the membership is asserted."""
        discovered = self._modules_with_a_main_block()
        enrolled = self._modules_the_manifest_enrolls(discovered)
        for name in ("trial_executor.py", "trial_recovery.py"):
            with self.subTest(module=name):
                self.assertIn(name, discovered,
                              "this module ships no command-line entrypoint")
                self.assertIn(name, enrolled,
                              "this module ships an operator-invocable "
                              "entrypoint the manifest does not classify")

    def test_the_reconcile_entrypoint_is_enrolled(self):
        """The operator's own re-run of the upgrade safety check. It is the named
        repair for a structural-compatibility verdict that has gone stale, so it has
        to be a command that exists -- and the manifest is where this project records
        which commands exist and what each one may do."""
        entry = find_command(RECONCILE_COMMAND_NAME)
        self.assertIsNotNone(
            entry, "the re-check command is operator-invocable and is named as a "
                   "repair in an operator-facing refusal; it must be classified")
        self.assertEqual(entry.command_prefix, RECONCILE_COMMAND)

    def test_the_reconcile_prefix_names_a_subcommand_the_cli_actually_has(self):
        """ENROLMENT IS NOT EXISTENCE, and until this test the diff only proved the
        first. The manifest entry and `RECONCILE_COMMAND` agree by construction --
        they are the same object -- so every other assertion about them would stay
        green if the CLI's own subcommand were renamed, leaving an operator-facing
        refusal naming a command that does not exist. That is the failure this whole
        area is about, so it is pinned against the CLI rather than argued.

        Driven through the REAL parser, not a text search for the name: the parser
        is built by the shipped factory and asked to parse the command, so this
        fails if the subcommand is renamed, removed, or made to require arguments
        the refusal does not tell the operator to pass.

        The prefix's first token is the shim on the operator's PATH; the rest is
        the argument vector the shim hands the engine."""
        spec = importlib.util.spec_from_file_location(
            "wizard_upgrade_under_test", _WIZARD / "scripts" / "wizard_upgrade.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)

        shim, *argv = RECONCILE_COMMAND.split()
        self.assertEqual(shim, "wizard",
                         "the prefix's first token must be the shim the operator "
                         "runs; if that changed, the rest of this test is about "
                         "the wrong thing")
        self.assertTrue(argv, "the prefix names no subcommand at all")

        # argparse exits the process on an unknown subcommand, so the failure is
        # turned into a NAMED one here: an unadorned parse would surface a missing
        # command as `SystemExit: 2`, which reads like a broken test rather than
        # like the defect it is.
        try:
            args = cli.build_parser().parse_args(argv)
        except SystemExit:
            self.fail(
                f"the upgrade CLI has no `{' '.join(argv)}` subcommand, so "
                f"`{RECONCILE_COMMAND}` -- the command this project's refusals tell "
                "the operator to run -- does not exist")
        self.assertEqual(
            args.func, cli.cmd_reconcile,
            "the command the refusal prints must dispatch to the re-run, not to "
            "some other subcommand that happens to parse")

    def test_the_reconcile_entrypoint_is_neither_read_only_nor_a_live_write(self):
        """Measured, not argued, and it is why the fourth class exists.

        It is NOT read-only: run against a copy of a real operator project it added
        or changed four files (this project's record of that check, the impact
        notice, the withdrawn-claim correction, and the pending-migration queue),
        while every entry this manifest calls read-only writes nothing into the
        project at all.

        It is NOT a live write either: it cannot reach an external system, it
        records no operator decision, and it authorizes nothing -- so declaring
        writes_external=True to force it into that class would be a false statement
        in the one field `is_allowlist_eligible` is built to keep honest."""
        entry = find_command(RECONCILE_COMMAND_NAME)
        self.assertIsNotNone(entry, "the entry must exist before its class can be "
                                    "asserted; without this a disenrolment reports "
                                    "as an AttributeError instead of a named failure")
        self.assertEqual(entry.command_class, PROJECT_LOCAL_WRITE)
        self.assertFalse(entry.writes_external)
        self.assertNotEqual(entry.command_class, READ_ONLY)
        self.assertNotEqual(entry.command_class, LIVE_WRITE)

    def test_the_reconcile_entrypoint_is_never_auto_approved(self):
        """Ineligible BY OMISSION from the eligible set, not by a second rule: the
        predicate already denies every class it was not told to allow, so a command
        that writes inside the operator's project never becomes auto-approvable by
        anyone forgetting to add a guard for it."""
        entry = find_command(RECONCILE_COMMAND_NAME)
        self.assertIsNotNone(entry, "the entry must exist before its eligibility "
                                    "can be asserted; a disenrolled entry must "
                                    "fail here by name, not by AttributeError")
        self.assertFalse(is_allowlist_eligible(entry))
        self.assertNotIn(RECONCILE_COMMAND, allowlist_eligible_prefixes())

    def test_the_enrolled_prefix_agrees_with_the_modules_own_constant(self):
        """The manifest hand-spells its prefixes (five entries already do, and
        importing the recovery stack into a module the PreToolUse hook loads would
        be the wrong trade). So the agreement is pinned at build time instead: if
        the emitted lib's location or this module's filename ever moves, the
        prescribed repair command and the manifest entry move together or this
        fails."""
        from external_write.trial_recovery import RECOVERY_ENTRYPOINT_REL
        entry = find_command("trial-recovery")
        self.assertEqual(entry.command_prefix,
                         f"python3 {RECOVERY_ENTRYPOINT_REL}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
