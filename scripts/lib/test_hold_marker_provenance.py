"""A HOLD'S CLASS COMES FROM THE MARKER'S OWN TYPED PROVENANCE, never from a queue lookup on
the marker's declared OWNER.

WHY THIS FILE EXISTS
--------------------
``hold_ledger``'s opening rationale says it in its own words: "a marker's ``canonical_id`` says
WHOSE file it is, never WHICH cause it represents. Owner is not cause. Two designs died on that
seam." Its own migration was the third -- both ledger writers took each marker's declared owner,
looked that capability up in the pending-migration queue, and used the resulting class as THE
MARKER'S class.

A queue entry for capability A proves A has a queued cause. It never proves A's MARKER was
written by that cause, and the two genuinely diverge: an upgrade-time writer creates a marker
carrying its own diagnostic fields, the marker merge deliberately PRESERVES those foreign fields,
and a RESOLVED entry is invisible to the classifier. So the live queue can reduce to consent-only
while the marker still carries integrity provenance.

IT MATTERS EXACTLY WHERE IT DOES. ``consent`` is the ONE class a supervised trial may be admitted
through. So a hold migrated as ``consent`` on owner-level coincidence is DISCHARGEABLE -- a real
external write authorized -- when the truth may be that the capability's code is measurably
broken.

WHY NOT A TIMESTAMP JOIN, since that was the first proposal and it is DEAD
--------------------------------------------------------------------------
Matching a marker's ``paused_at`` to a queue entry's ``requested_at`` proves the two records
share a serialized SECOND, not a shared CAUSE. An older marker embodying an unresolved integrity
cause and a later, unrelated consent entry landing inside the same second MATCH -- and a match
would record ``consent``, the one dischargeable class. That is fail-OPEN at an authorization
boundary. The opposite direction fails too: a precision change or a second-boundary straddle
turns every contemporaneous hold into ``unknown`` and locks trials out globally. Both directions
fail and the costs are not comparable. A timestamp coincidence is never an authorization input.

THE DISCRIMINATOR IS TYPED AND PRESENT-OR-ABSENT
-------------------------------------------------
The integrity writers record ``violations`` / ``from_version`` / ``to_version`` /
``paused_content_sha256``; the consent path records NONE of them and declares its own reason. And
``_merge_marker_state`` PRESERVES the integrity fields by design -- its docstring says a full
rewrite "would silently destroy which-upgrade-introduced-the-violation context." So the merge
that made a timestamp join look attractive is the very thing that keeps this evidence intact.

Every arm below is a POSITIVE declaration and silence REFUSES, per the standing rule that nothing
may pass by default.

AND THE SEQUENCE IS THE TEST, NOT THE UNIT
-------------------------------------------
The obvious repair -- have the migration record ``unknown`` -- was WRITTEN, APPLIED and MEASURED
INERT once already. ``derive_hold_id`` hashes the hold CLASS, so a class the migration changes
yields a NEW id that the recorder reads as "the cause MOVED", resolves, and replaces with an
owner-derived ``consent``. A test driving the migration alone went green while end-to-end
behaviour was unchanged.

So the classifier tests here are necessary and NOT sufficient. ``TheRealThreeStatementSequence``
below drives the reconcile branch's own three statements in its own order --
``_ensure_paused_marker`` then ``bootstrap_hold_ledger`` then ``_record_hold_in_ledger`` -- which
is the only arrangement that can catch that inertness.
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

from external_write import hold_classification as hc  # noqa: E402
from external_write import hold_ledger as hl  # noqa: E402
from external_write import lifecycle_state as ls  # noqa: E402
from external_write import write_gate as wg  # noqa: E402


# --------------------------------------------------------------------------------------
# Marker builders. Deliberately built from the PRODUCING WRITERS' own field sets rather
# than from a shape convenient to the assertions -- a fixture consistent with the code is
# wrong together with it. The consent shape is `_fresh_marker_state`'s; the integrity
# shape is `upgrade_reconcile._write_paused_live_write_state`'s. Both re-read at source.
# --------------------------------------------------------------------------------------
def _consent_marker(capability="alpha", op_kinds=("k1",)):
    return {
        "mechanism_id": capability,
        "canonical_id": capability,
        "writer_relpath": f"agents/capabilities/{capability}_capability.py",
        "entrypoint_relpath": None,
        "state": "paused_live_write",
        "paused_op_kinds": list(op_kinds),
        "paused_at": "2026-07-25T00:23:03Z",
        "reason": ls.CONSENT_PAUSE_REASON,
        "credentials_preserved": True,
        "migration_status": "pending",
    }


def _integrity_marker(capability="alpha", op_kinds=("k1",)):
    marker = _consent_marker(capability, op_kinds)
    # The integrity writer's own reason, and its four provenance fields. It never carries
    # the consent reason, because `_merge_marker_state` only ever `setdefault`s that one.
    marker["reason"] = "external-write gate violation detected on upgrade"
    marker["from_version"] = "v0.21.0"
    marker["to_version"] = "v0.22.0"
    marker["violations"] = [
        {"path": marker["writer_relpath"], "line": 17, "kind": "sealed_kernel_import"}]
    marker["paused_content_sha256"] = "f" * 64
    return marker


def _write_markers(root: Path, *markers):
    paused = root / ".wizard" / "paused-mechanisms"
    paused.mkdir(parents=True, exist_ok=True)
    for m in markers:
        cap = m["canonical_id"]
        # The sanctioned writer names every marker `<canonical_id>.json`; the loader REFUSES a
        # marker whose declared id disagrees with its filename, so the fixture must not diverge
        # here by accident.
        (paused / f"{cap}.pause").write_text("", encoding="utf-8")
        (paused / f"{cap}.json").write_text(
            json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return paused


def _consent_queue(capability="alpha"):
    """A KINDLESS re-trial entry -- the shape the real operator estate actually carries, read
    from `agents/handoffs/pending_migrations.json` on a copy of the sanctioned backup. It
    classifies CONSENT, which is precisely why it is the dangerous input here."""
    return [{
        "mechanism_id": capability,
        "reason": ("this capability's implementation changed since it was approved for live "
                   "use; acceptance was automatically switched off pending a fresh trial"),
        "requested_at": "2026-07-25T00:23:03Z",
        "status": "pending",
        "suggested_next_step": "Re-run this capability's copy-run trial and approve it again.",
    }]


class TheClassifierArmsArePositiveDeclarations(unittest.TestCase):
    """Three arms. Two are positive signatures; the third is what silence gets."""

    def test_the_integrity_field_set_is_DECLARED_and_non_empty(self):
        """A frozenset, not a list, and not empty -- an empty declared set would make the
        integrity arm unreachable and every marker would read as consent-or-unknown, which is
        the fail-open direction. Asserted rather than assumed because this set IS the
        discriminator."""
        fields = hc.MARKER_INTEGRITY_PROVENANCE_FIELDS
        self.assertIsInstance(fields, frozenset)
        self.assertTrue(fields, "the integrity arm has no signature to match on")

    def test_every_declared_integrity_field_ALONE_classifies_INTEGRITY(self):
        """Quantified over the DECLARED set, never over a hand-listed copy of it. If a field is
        added to the declaration and this loop is the only consumer, the new field is covered
        without editing this test."""
        for field in sorted(hc.MARKER_INTEGRITY_PROVENANCE_FIELDS):
            with self.subTest(field=field):
                marker = _consent_marker()
                marker[field] = "anything"
                self.assertEqual(
                    hc.classify_marker_provenance(marker), hl.HOLD_INTEGRITY,
                    f"{field!r} is declared integrity provenance and did not classify integrity")

    def test_an_integrity_field_present_but_EMPTY_still_classifies_INTEGRITY(self):
        """KEY PRESENCE is the signature, never truthiness. An empty `violations` list still
        means an integrity writer wrote this marker, and reading it as consent because the list
        is empty would be the fail-open direction on a malformed record."""
        for empty in ([], None, "", 0, {}):
            with self.subTest(value=empty):
                marker = _consent_marker()
                marker["violations"] = empty
                self.assertEqual(hc.classify_marker_provenance(marker), hl.HOLD_INTEGRITY)

    def test_integrity_provenance_OUTRANKS_the_consent_reason(self):
        """The sanctioned writers cannot produce this (the merge only `setdefault`s a reason), so
        a marker carrying both signatures is malformed -- and integrity is the fail-closed
        reading of it. Matches the queue reducer's own precedence: unknown > integrity >
        consent."""
        marker = _integrity_marker()
        marker["reason"] = ls.CONSENT_PAUSE_REASON
        self.assertEqual(hc.classify_marker_provenance(marker), hl.HOLD_INTEGRITY)

    def test_the_consent_reason_with_NO_integrity_field_classifies_CONSENT(self):
        self.assertEqual(hc.classify_marker_provenance(_consent_marker()), hl.HOLD_CONSENT)

    def test_the_consent_arm_matches_the_WRITERS_constant_not_a_re_spelled_string(self):
        """The reason is now an authorization input, so a second spelling of it is the
        'two paths that must agree' shape at an authorization surface. This asserts the
        classifier keys on `lifecycle_state`'s own constant: change the constant and the
        classifier follows, with no edit here."""
        marker = _consent_marker()
        marker["reason"] = ls.CONSENT_PAUSE_REASON + " (mutated)"
        self.assertEqual(
            hc.classify_marker_provenance(marker), hl.HOLD_UNKNOWN,
            "a reason that is not the declared consent reason must not classify consent")

    def test_a_marker_with_NEITHER_signature_is_UNKNOWN(self):
        marker = _consent_marker()
        del marker["reason"]
        self.assertEqual(hc.classify_marker_provenance(marker), hl.HOLD_UNKNOWN)

    def test_a_NON_MAPPING_is_UNKNOWN_and_never_raises(self):
        """Silence refuses, and so does malformation. This classifier sits in front of a
        write-authorizing decision; raising here would let a corrupt marker abort a reconcile
        that has always worked."""
        for bad in (None, [], "", 0, ("violations",), True):
            with self.subTest(value=bad):
                self.assertEqual(hc.classify_marker_provenance(bad), hl.HOLD_UNKNOWN)

    def test_it_NEVER_returns_a_class_outside_the_ledgers_own_vocabulary(self):
        """The ledger validates every event's `hold_class` against its own three names, so a
        fourth value here would be written and then refused by the reducer."""
        vocabulary = {hl.HOLD_CONSENT, hl.HOLD_INTEGRITY, hl.HOLD_UNKNOWN}
        for marker in (_consent_marker(), _integrity_marker(), {}, None, {"reason": "x"}):
            self.assertIn(hc.classify_marker_provenance(marker), vocabulary)


class AMarkerIsNeverTheSoleAuthorityForTheDischargeableClass(unittest.TestCase):
    """★ THESE TESTS EXIST BECAUSE A MUTATION SURVIVED, and the survival was cause (a): the guard
    was written and nothing bound to it.

    `resolve_hold_class`'s corroboration rule -- `consent` requires the marker's declared consent
    reason AND queue evidence about this capability -- is the NO-WIDENING property. Before this
    repair, a capability whose queue said nothing produced `unknown`. If the class came from the
    marker alone, a consent-reason marker with no queue entry would newly resolve to `consent`,
    which is the one class a supervised trial may discharge: a previously-refusing hold would
    have become releasable, on a change whose whole purpose is the opposite.

    Replacing the rule's condition with `if False:` left the entire suite green, and the mutation
    was behaviourally real -- measured directly, `consent` mutated against `unknown` pristine, so
    neither (b) "the mutation never landed" nor (c) "a second guard covers it" applies. The guard
    simply had no test. That is the fail-OPEN direction going unwitnessed, which is the one a
    battery must never leave uncovered.
    """

    def test_a_CONSENT_marker_with_NO_queue_evidence_resolves_UNKNOWN(self):
        """The unit. A marker carrying this path's declared consent reason, with a facts object
        holding no evidence, must NOT be dischargeable."""
        class _NoEvidence:
            evidence = ()
        self.assertEqual(
            hc.resolve_hold_class(_consent_marker(), _NoEvidence()), hl.HOLD_UNKNOWN,
            "a marker alone made the hold `consent`, which a supervised trial can discharge")

    def test_the_MIGRATION_refuses_consent_for_a_consent_marker_with_an_EMPTY_queue(self):
        """The reachable path, end to end. This is the one the recorder cannot reach (it returns
        early when the queue says nothing), so the migration is where the widening would have
        shipped."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha"))
            report = ls.bootstrap_hold_ledger(root, [])
            self.assertTrue(report["created"], f"the bootstrap did not run: {report['reason']}")
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(
                holds[0].hold_class, hl.HOLD_UNKNOWN,
                "a consent-reason marker with NOTHING queued behind it was recorded as the "
                "dischargeable class -- that is strictly weaker than what shipped before")

    def test_the_SAME_marker_WITH_queue_evidence_does_resolve_CONSENT__POSITIVE_CONTROL(self):
        """Without this the rule could be "never consent", which would lock every trial out
        globally -- the failure direction the regret probe found, and the one that reads as
        'safely fixed'."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha"))
            report = ls.bootstrap_hold_ledger(root, _consent_queue("alpha"))
            self.assertTrue(report["created"], f"the bootstrap did not run: {report['reason']}")
            self.assertEqual(
                [h.hold_class for h in hl.active_holds(str(root)).holds], [hl.HOLD_CONSENT])

    def test_corroboration_does_NOT_weaken_integrity_or_unknown(self):
        """The rule is asymmetric on purpose. `integrity` and `unknown` both REFUSE, so requiring
        corroboration before recording them would be requiring evidence in order to be careful --
        backwards. Only the releasable class owes a second condition."""
        class _NoEvidence:
            evidence = ()
        self.assertEqual(
            hc.resolve_hold_class(_integrity_marker(), _NoEvidence()), hl.HOLD_INTEGRITY)
        self.assertEqual(
            hc.resolve_hold_class({"reason": "unrecognised"}, _NoEvidence()), hl.HOLD_UNKNOWN)

    def test_a_facts_object_with_NO_evidence_ATTRIBUTE_contributes_nothing(self):
        """Fail-closed on a shape it does not recognise, rather than raising into a best-effort
        recorder. `None`, a bare object and a plain dict all supply no corroboration."""
        for bad in (None, object(), {}, "evidence", 0):
            with self.subTest(value=type(bad).__name__):
                self.assertEqual(
                    hc.resolve_hold_class(_consent_marker(), bad), hl.HOLD_UNKNOWN)


class TheOneLoaderSurfacesEachMarkersOwnState(unittest.TestCase):
    """The provenance comes through the ONE marker loader -- no second parser.

    `write_gate._load_capability_holds` already carries the corroborated-only rule (a declared id
    disagreeing with its filename is CORRUPT, not an attribution) and the fail-closed shape (one
    unreadable marker refuses the whole directory). A recorder that read one marker directly with
    `_read_existing_marker_state` would bypass both, and a mis-stamped marker could then supply
    provenance for the wrong capability.
    """

    def test_the_loader_surfaces_each_markers_parsed_state_keyed_by_capability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = _write_markers(
                root, _integrity_marker("alpha"), _consent_marker("beta", ("k2",)))
            holds = wg._load_capability_holds(str(paused))
            self.assertIsNotNone(holds, "the loader refused a well-formed marker directory")
            self.assertEqual(set(holds.marker_state), {"alpha", "beta"})
            self.assertEqual(holds.marker_state["alpha"]["from_version"], "v0.21.0")
            self.assertNotIn("from_version", holds.marker_state["beta"])

    def test_the_surfaced_state_is_enough_to_classify_BOTH_ways(self):
        """The loader's output is the classifier's input, asserted as a pair rather than
        separately -- a surfaced field nothing can classify from would pass a shape test and be
        useless."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = _write_markers(
                root, _integrity_marker("alpha"), _consent_marker("beta", ("k2",)))
            holds = wg._load_capability_holds(str(paused))
            self.assertEqual(
                hc.classify_marker_provenance(holds.marker_state["alpha"]), hl.HOLD_INTEGRITY)
            self.assertEqual(
                hc.classify_marker_provenance(holds.marker_state["beta"]), hl.HOLD_CONSENT)

    def test_an_ABSENT_directory_still_returns_an_EMPTY_holds_with_empty_marker_state(self):
        """The genuinely-absent branch is the ONLY one safe to permit through, and it must keep
        the new field populated -- this exact branch was missed the last time this accumulator
        changed shape, and the absent case returned an object the caller then read a missing
        attribute off."""
        with tempfile.TemporaryDirectory() as tmp:
            holds = wg._load_capability_holds(str(Path(tmp) / "does-not-exist"))
            self.assertIsNotNone(holds)
            self.assertEqual(holds.marker_state, {})
            self.assertEqual(holds.scoped, {})
            self.assertEqual(holds.unattributed, frozenset())

    def test_an_EMPTY_directory_also_returns_an_EMPTY_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            paused = Path(tmp) / ".wizard" / "paused-mechanisms"
            paused.mkdir(parents=True)
            holds = wg._load_capability_holds(str(paused))
            self.assertIsNotNone(holds)
            self.assertEqual(holds.marker_state, {})

    def test_EVERY_FAIL_CLOSED_PROPERTY_IS_UNCHANGED(self):
        """The only change to this loader is that the accumulated value now also keeps each
        marker's own state. Asserted, not asserted-about: an unreadable marker, a non-object
        marker, and a marker whose declared id disagrees with its filename all still refuse the
        WHOLE directory."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = _write_markers(root, _consent_marker("alpha"))
            # POSITIVE CONTROL FIRST: this directory reads cleanly before it is damaged, so a
            # `None` below is the damage and not a broken fixture.
            self.assertIsNotNone(wg._load_capability_holds(str(paused)))

            (paused / "broken.json").write_text("{not json", encoding="utf-8")
            self.assertIsNone(wg._load_capability_holds(str(paused)),
                              "an unreadable marker no longer refuses the directory")
            (paused / "broken.json").unlink()

            (paused / "listy.json").write_text("[]", encoding="utf-8")
            self.assertIsNone(wg._load_capability_holds(str(paused)),
                              "a non-object marker no longer refuses the directory")
            (paused / "listy.json").unlink()

            mis = _consent_marker("alpha")
            (paused / "gamma.json").write_text(json.dumps(mis), encoding="utf-8")
            self.assertIsNone(
                wg._load_capability_holds(str(paused)),
                "a marker whose declared id disagrees with its filename is corrupt and must "
                "refuse -- trusting the declaration there lets a mis-stamped marker supply "
                "provenance for a capability it was not written about")

    def test_an_UNATTRIBUTED_markers_state_is_NOT_surfaced_under_a_guessed_key(self):
        """A marker declaring no usable `canonical_id` holds everything and belongs to nobody.
        Keying its state by its FILENAME would be identity inferred from incidental structure --
        the exact family this repair is an instance of."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = root / ".wizard" / "paused-mechanisms"
            paused.mkdir(parents=True)
            nameless = {"state": "paused_live_write", "paused_op_kinds": ["k9"],
                        "from_version": "v0.21.0"}
            (paused / "orphan.json").write_text(json.dumps(nameless), encoding="utf-8")
            holds = wg._load_capability_holds(str(paused))
            self.assertIsNotNone(holds)
            self.assertEqual(holds.marker_state, {},
                             "an unattributed marker's state was keyed under a guess")
            self.assertEqual(holds.unattributed, frozenset({"k9"}))


class BothWritersClassifyFromTheMarker(unittest.TestCase):
    """ONE classification, consumed by BOTH writers. A second copy of a classification is the
    shape of this family's worst defects, and the two writers disagreeing about a hold's class is
    what makes the id move."""

    def test_the_MIGRATION_takes_INTEGRITY_from_the_marker_over_a_CONSENT_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _integrity_marker("alpha"))
            report = ls.bootstrap_hold_ledger(root, _consent_queue("alpha"))
            self.assertTrue(report["created"], f"the bootstrap did not run: {report['reason']}")
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(
                holds[0].hold_class, hl.HOLD_INTEGRITY,
                "the migration took its class from a queue lookup on the marker's owner")

    def test_the_RECORDER_takes_INTEGRITY_from_the_marker_over_a_CONSENT_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _integrity_marker("alpha"))
            hl.establish_ledger(str(root), initial_holds=[])
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(
                holds[0].hold_class, hl.HOLD_INTEGRITY,
                "the recorder took its class from a queue lookup on the marker's owner")

    def test_a_capability_with_NO_MARKER_records_UNKNOWN_never_an_owner_derived_CONSENT(self):
        """No marker means no cause evidence at all. `unknown` is what "the pause is real and its
        cause cannot be established" means here, and it is the class no trial can release.
        Guessing `consent` would invent a releasable state out of missing evidence."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".wizard" / "paused-mechanisms").mkdir(parents=True)
            hl.establish_ledger(str(root), initial_holds=[])
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(holds[0].hold_class, hl.HOLD_UNKNOWN)

    def test_an_UNREADABLE_marker_directory_records_UNKNOWN_never_CONSENT(self):
        """One unreadable marker already refuses every write at the gate, so this is not a new
        brick -- it is the same fail-closed answer expressed in the log. What it must never be is
        an owner-derived `consent`, which would be dischargeable."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = _write_markers(root, _consent_marker("alpha"))
            (paused / "broken.json").write_text("{not json", encoding="utf-8")
            hl.establish_ledger(str(root), initial_holds=[])
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(holds[0].hold_class, hl.HOLD_UNKNOWN)

    def test_a_CONSENT_marker_still_records_CONSENT__POSITIVE_CONTROL(self):
        """Without this, every assertion above passes if the classifier simply always answered
        `unknown` -- which reads as 'safely fixed' and would lock every trial out globally,
        the failure direction the regret probe found."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha"))
            report = ls.bootstrap_hold_ledger(root, _consent_queue("alpha"))
            self.assertTrue(report["created"], f"the bootstrap did not run: {report['reason']}")
            holds = hl.active_holds(str(root)).holds
            self.assertEqual(len(holds), 1)
            self.assertEqual(holds[0].hold_class, hl.HOLD_CONSENT)


class TheRecorderNeverDowngradesAProtectedHold(unittest.TestCase):
    """The belt-and-braces half. Even where the two classes DID diverge and the ids moved, an
    active `unknown` or `integrity` hold must never be resolved in favour of a `consent` one.

    Without this the classifier is inert by construction: `derive_hold_id` hashes the class, so a
    changed class yields a new id, and the recorder's own "the cause MOVED" path then resolves the
    protected hold and opens the dischargeable one in its place.
    """

    def _ledger_with(self, root: Path, hold_class, capability="alpha", op_kinds=("k1",)):
        evidence = [{"derived_from": "test", "capability_id": capability}]
        cycle_id = hl.derive_cycle_id(evidence)
        hl.establish_ledger(str(root), initial_holds=[{
            "kind": hl.EVENT_HOLD_OPENED,
            "hold_id": hl.derive_hold_id(capability, cycle_id, hold_class, list(op_kinds)),
            "capability_id": capability, "hold_class": hold_class,
            "op_kinds": list(op_kinds), "cycle_id": cycle_id, "cause_evidence": evidence}])

    def test_an_active_INTEGRITY_hold_is_not_replaced_by_a_CONSENT_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha"))
            self._ledger_with(root, hl.HOLD_INTEGRITY)
            before = hl.active_holds(str(root)).holds
            self.assertEqual([h.hold_class for h in before], [hl.HOLD_INTEGRITY])

            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])

            after = hl.active_holds(str(root)).holds
            self.assertEqual(
                [h.hold_class for h in after], [hl.HOLD_INTEGRITY],
                "an integrity hold was superseded by a consent hold -- that is the exact "
                "transition that makes an unresolved integrity cause dischargeable")
            self.assertEqual([h.hold_id for h in after], [h.hold_id for h in before])

    def test_an_active_UNKNOWN_hold_is_not_replaced_by_a_CONSENT_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha"))
            self._ledger_with(root, hl.HOLD_UNKNOWN)
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])
            after = hl.active_holds(str(root)).holds
            self.assertEqual([h.hold_class for h in after], [hl.HOLD_UNKNOWN])

    def test_a_protected_hold_can_still_be_SUPERSEDED_BY_A_STRONGER_ONE(self):
        """The guard blocks a DOWNGRADE, not every transition. An `unknown` hold meeting a marker
        that now carries integrity provenance must still move to `integrity` -- refusing that
        would freeze a capability's class at whatever it was first recorded as."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _integrity_marker("alpha"))
            self._ledger_with(root, hl.HOLD_UNKNOWN)
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1"])
            after = hl.active_holds(str(root)).holds
            self.assertEqual([h.hold_class for h in after], [hl.HOLD_INTEGRITY])

    def test_an_active_CONSENT_hold_IS_still_replaceable__POSITIVE_CONTROL(self):
        """Without this the guard could simply be "never resolve anything", which would break the
        recorder's own moved-cause path and freeze every hold forever."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha", ("k1",)))
            self._ledger_with(root, hl.HOLD_CONSENT, op_kinds=("k1",))
            before = hl.active_holds(str(root)).holds
            self.assertEqual(len(before), 1)
            # The PAYLOAD moves, which is a genuine cause move: the marker now holds a second
            # op_kind, and a hold asserting the stale kinds is a failure to refuse the kind
            # actually held.
            _write_markers(root, _consent_marker("alpha", ("k1", "k2")))
            ls._record_hold_in_ledger(root, "alpha", _consent_queue("alpha"), ["k1", "k2"])
            after = hl.active_holds(str(root)).holds
            self.assertEqual(len(after), 1, "the moved-cause path stopped working")
            self.assertNotEqual(after[0].hold_id, before[0].hold_id)
            self.assertEqual(set(after[0].op_kinds), {"k1", "k2"})


class TheRealThreeStatementSequence(unittest.TestCase):
    """★ THE TEST THAT WOULD HAVE CAUGHT THE INERT REPAIR.

    The reconcile branch runs three statements in this order and nothing else between them:

        _ensure_paused_marker(root, canonical_id, paused_op_kinds)
        bootstrap_hold_ledger(root, migration_queue)          # wrapped in try/except pass
        _record_hold_in_ledger(root, canonical_id, migration_queue, paused_op_kinds)

    Read from the call site, not from memory. A test driving only the first two is exactly what
    let the previous attempt be reported as working while the third undid it.
    """

    def _run_the_sequence(self, root: Path, capability, queue, op_kinds):
        ls._ensure_paused_marker(root, capability, list(op_kinds))
        try:
            ls.bootstrap_hold_ledger(root, queue)
        except Exception:
            pass
        ls._record_hold_in_ledger(root, capability, queue, list(op_kinds))
        return hl.active_holds(str(root))

    def test_an_INTEGRITY_marker_SURVIVES_the_whole_sequence(self):
        """The migration writes integrity; the marker-ensure step MERGES (preserving the
        provenance); the recorder then classifies the same marker the same way, so the id does
        not move and the protected hold stands."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _integrity_marker("alpha", ("k1",)))
            view = self._run_the_sequence(root, "alpha", _consent_queue("alpha"), ("k1",))
            self.assertEqual(view.status, hl.STATUS_OK)
            classes = [h.hold_class for h in view.holds]
            self.assertEqual(
                classes, [hl.HOLD_INTEGRITY],
                "the recorder undid the migration's class -- this is the inertness the previous "
                f"repair shipped with; got {classes!r}")

    def test_the_merge_step_does_not_DESTROY_the_integrity_provenance(self):
        """`_merge_marker_state` preserving the foreign fields is what makes the whole design
        work, and it is asserted here rather than trusted: if the ensure step rewrote the marker
        wholesale, the recorder would classify consent and the sequence above would pass only
        because the migration ran first."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paused = _write_markers(root, _integrity_marker("alpha", ("k1",)))
            ls._ensure_paused_marker(root, "alpha", ["k1"])
            after = json.loads((paused / "alpha.json").read_text(encoding="utf-8"))
            for field in sorted(hc.MARKER_INTEGRITY_PROVENANCE_FIELDS):
                self.assertIn(field, after, f"the merge destroyed {field!r}")
            self.assertEqual(
                hc.classify_marker_provenance(after), hl.HOLD_INTEGRITY)

    def test_a_CONSENT_marker_stays_CONSENT_through_the_sequence__POSITIVE_CONTROL(self):
        """The real operator estate's own shape: a consent-reason marker with no integrity field
        and a kindless re-trial queue entry. It must still reduce to a single CONSENT hold --
        the same outcome as before this repair, reached from the marker's own evidence."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _consent_marker("alpha", ("k1",)))
            view = self._run_the_sequence(root, "alpha", _consent_queue("alpha"), ("k1",))
            self.assertEqual(view.status, hl.STATUS_OK)
            self.assertEqual([h.hold_class for h in view.holds], [hl.HOLD_CONSENT])

    def test_the_sequence_is_IDEMPOTENT_across_repeated_reconciles(self):
        """Reconcile runs on every status read. A second pass must recognise the same hold rather
        than resolve-and-reopen it, or the log accumulates a transition per read."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_markers(root, _integrity_marker("alpha", ("k1",)))
            first = self._run_the_sequence(root, "alpha", _consent_queue("alpha"), ("k1",))
            second = self._run_the_sequence(root, "alpha", _consent_queue("alpha"), ("k1",))
            self.assertEqual([h.hold_id for h in second.holds],
                             [h.hold_id for h in first.holds])
            self.assertEqual([h.hold_class for h in second.holds], [hl.HOLD_INTEGRITY])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
