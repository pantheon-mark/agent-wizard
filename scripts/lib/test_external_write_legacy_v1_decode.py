"""The EARLIER-FORMAT blast-radius record: decoded for history, never for spending.

WHY THIS FILE EXISTS, AND WHY IT IS THE DANGEROUS ONE. Every other change in this
line of work TIGHTENED a check that was refusing too little. This one LOOSENS a
refusal: the one decoder used to answer every earlier-format record with a single
blanket "no", and it now reads the record, validates it, and reports what it says
happened -- while still refusing to let it stand behind a write. Everything pinned
below sits on the path where already-spent budget could read as headroom, which is
the exact fail-open this whole line of work exists to close.

THE ONE PROPERTY THAT MAY NEVER BREAK, and it is pinned structurally rather than
by a status allowlist: an earlier-format record NEVER produces a decoded ledger
state. `decoded` is False on every arm, so there is no count on the reserve path
to spend, no status to add to an allowlist and no allowlist entry to forget. The
history rides on the REFUSAL.

WHAT THE EARLIER FORMAT ACTUALLY IS, measured on 15 real operator records rather
than assumed: top-level keys exactly ``schema`` / ``ledger_window_id`` / ``counts``
on 15 of 15; ``counts`` holding the run's whole-run total alone on 2 of them and
the total plus ONE per-action entry on the other 13; the per-action numbers summing
to exactly the total on all 13 that have any. So it DOES carry a stored run
identifier -- the shipped refusal sentence saying it does not was false, and is
corrected. What it lacks is the description of the run, which is what a record
needs to check its own identity for itself.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

import external_write.run_envelope as run_envelope  # noqa: E402
import external_write.write_gate as wg  # noqa: E402
from external_write.consent_narration import (  # noqa: E402
    FORBIDDEN_INTERNAL_TERMS,
)
from external_write.operations import Operation  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    PersistentInvocationLedger,
    evaluate_write_gate,
)
# THE CURRENT FORMAT'S CONDITION MATRIX, IMPORTED RATHER THAN RE-LISTED. The
# operator paragraph these two families' refusals are composed into is ONE
# shared paragraph, so proving it coherent means driving BOTH matrices through
# it. A second copy here could drift out of agreement with the set it claims to
# enumerate -- which is exactly what the four fixtures this task retargeted had
# silently done. The two files build their ledgers from identical fixture
# constants, so the imported documents are filed under the same window.
from test_external_write_ledger_scope import (  # noqa: E402
    _one_document_per_condition as _current_format_matrix,
)

CAP_ID = "sheet_row_deleter"
OP_KIND = "delete_record"
SURFACE = "google_sheets"
CAP = 25

_SIX = {
    "run_id": "run-2026-08-07-0001",
    "capability_id": CAP_ID,
    "op_kind": OP_KIND,
    "contract_hash": "c" * 64,
    "implementation_hash": "i" * 64,
    "reviewed_set_digest": "r" * 64,
}

# THE REAL OPERATOR SHAPE, taken from a read census of 15 real records rather than
# invented: one surface component, one action component, joined by the separator
# the earlier format used. Kept as data so a fixture cannot quietly diverge from
# the population it claims to represent.
REAL_SURFACE = "inbox-labels"
REAL_OP_KIND = "inbox.labels.modify"
REAL_KEY = REAL_SURFACE + "::" + REAL_OP_KIND
REAL_AGGREGATE = 25


def _op(op_kind=OP_KIND, surface=SURFACE):
    return Operation(surface=surface, object_id="o1", field="__record__",
                     new_value="<x>", op_kind=op_kind, batch_id="b1")


def _ds():
    return [{"id": CAP_ID, "name": CAP_ID, "action_class": "mutate",
             "risk_class": "irreversible_external",
             "declared_test_target": "native_undo",
             "blast_radius_cap": CAP, "recovery_profile_ref": "recovery/x.md",
             "accepted": True}]


def _scope(**overrides):
    fields = dict(_SIX)
    fields.update(overrides)
    return wg.LedgerScope(**fields)


def _led(ledger_dir, **overrides):
    return PersistentInvocationLedger(_scope(**overrides), ledger_dir=ledger_dir)


def _seed(led, document):
    """Write `document` verbatim as this ledger's file; return its bytes."""
    os.makedirs(os.path.dirname(led.path), exist_ok=True)
    with open(led.path, "w", encoding="utf-8") as f:
        f.write(json.dumps(document, indent=2) + "\n")
    return Path(led.path).read_bytes()


def _gate(led, n_units=1):
    op = _op()
    return evaluate_write_gate(op, target="live", descriptor_set=_ds(),
                               cap_ledger=led, n_units=n_units,
                               capability_id=CAP_ID, bound_surface=op.surface)


def _v1(window_id, counts):
    """An earlier-format document in the shape the 15 real records are in."""
    return {"schema": wg.LEDGER_SCHEMA_V1,
            "ledger_window_id": window_id,
            "counts": counts}


def _real_shaped(led, aggregate=REAL_AGGREGATE, per_op=None):
    """The measured real shape, filed under THIS ledger's window."""
    counts = {wg.AGGREGATE_LEDGER_KEY: aggregate}
    if per_op is not None:
        counts[SURFACE + "::" + OP_KIND] = per_op
    return _v1(led.ledger_scope.window_id, counts)


# ===========================================================================
# THE PROPERTY THE WHOLE LOOSENING RESTS ON
# ===========================================================================

class TestAnEarlierFormatRecordNeverBecomesASpendableCount(unittest.TestCase):
    """The fail-open this line of work exists to close, stated as a property and
    checked over EVERY earlier-format shape this file can build: a record in the
    earlier format never yields a decoded ledger state, so there is no count on
    the reserve path that could stand behind a write."""

    def _every_legacy_document(self, led):
        """One document per earlier-format outcome, sound ones included."""
        other = _scope(run_id="run-2026-08-07-9999")
        agg = wg.AGGREGATE_LEDGER_KEY
        wid = led.ledger_scope.window_id
        return {
            "sound_aggregate_only": _v1(wid, {agg: 3}),
            "sound_with_one_entry": _real_shaped(led, 25, 25),
            "sound_entry_below_total": _real_shaped(led, 25, 4),
            "window_id_absent": {"schema": wg.LEDGER_SCHEMA_V1,
                                 "counts": {agg: 1}},
            "window_id_blank": _v1("   ", {agg: 1}),
            "window_id_of_another_run": _v1(other.window_id, {agg: 1}),
            "counts_absent": {"schema": wg.LEDGER_SCHEMA_V1,
                              "ledger_window_id": wid},
            "counts_not_a_mapping": _v1(wid, ["not", "a", "mapping"]),
            "aggregate_absent": _v1(wid, {SURFACE + "::" + OP_KIND: 1}),
            "aggregate_not_an_int": _v1(wid, {agg: 3.5}),
            "aggregate_is_a_bool": _v1(wid, {agg: True}),
            "aggregate_negative": _v1(wid, {agg: -1000}),
            "entry_for_another_action": _v1(wid, {agg: 5,
                                                  SURFACE + "::something_else": 5}),
            "entry_value_not_an_int": _v1(wid, {agg: 5,
                                                SURFACE + "::" + OP_KIND: 2.5}),
            "entry_value_negative": _v1(wid, {agg: 5,
                                              SURFACE + "::" + OP_KIND: -5}),
            "entries_exceed_the_total": _v1(wid, {agg: 5,
                                                  SURFACE + "::" + OP_KIND: 6}),
        }

    def test_no_earlier_format_document_ever_decodes_to_a_state(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            documents = self._every_legacy_document(led)
            # The selection is asserted non-empty before anything is read from it:
            # a loop over nothing would satisfy every assertion below.
            self.assertGreaterEqual(len(documents), 16)
            for name, document in documents.items():
                for expected in (led.ledger_scope, None):
                    decode = wg.decode_ledger_document(
                        document, expected_scope=expected, path="/p")
                    self.assertFalse(decode.decoded, name)
                    self.assertIsNone(decode.state, name)

    def test_the_write_authorizing_allowlist_gained_nothing(self):
        # Answering the design question explicitly rather than by omission: no
        # status was added, because the earlier format never produces one.
        self.assertEqual(wg._WRITE_AUTHORIZING_LEDGER_STATUSES,
                         frozenset({wg.LEDGER_STATUS_ABSENT_FILE,
                                    wg.LEDGER_STATUS_ENVELOPE_CORROBORATED}))
        for token in (wg.LEDGER_LEGACY_IDENTITY_RECOMPUTED,
                      wg.LEDGER_LEGACY_IDENTITY_UNESTABLISHED):
            self.assertNotIn(token, wg._WRITE_AUTHORIZING_LEDGER_STATUSES)

    def test_a_sound_earlier_format_record_spends_nothing_through_the_gate(self):
        """WELL UNDER THE LIMIT ON PURPOSE. Seeding a total AT the limit makes the
        limit itself the thing that refuses, so the test would pass even if the
        earlier-format record were being read as a spendable count -- the exact
        masking that made three earlier probes in this family look sound. At a
        total of 1 against a limit of 25 the ONLY thing that can refuse is the
        earlier-format arm, and if it stopped refusing the record would not merely
        be permitted: the reserve is a read-modify-write, so the operator's own
        audit evidence would be rewritten in the current format."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _real_shaped(led, 1, 1))
            self.assertLess(1, CAP, "the seeded total must be under the limit")
            dec = _gate(led)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            # Bytes, not text: a byte-identity claim read through a normalising
            # reader is not a byte check.
            self.assertEqual(Path(led.path).read_bytes(), before)

    def test_the_same_record_at_the_limit_would_refuse_for_a_different_reason(self):
        # The control for the test above: at the limit the refusal is the LIMIT's,
        # which is why a fixture seeded there cannot see the earlier-format arm.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _real_shaped(led, CAP, CAP))
            dec = _gate(led)
            self.assertFalse(dec.permitted)
            # Still the earlier-format condition today -- because the record is
            # refused BEFORE any limit is consulted. The point is that a reader
            # which did consult a limit would also refuse here, so this input
            # cannot tell the two apart and the one above can.
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)

    def test_the_mutators_refuse_an_earlier_format_record_rather_than_rewriting_it(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _real_shaped(led, 25, 25))
            with self.assertRaises(wg.LedgerUndecodable) as caught:
                led.reserved_units
            self.assertEqual(caught.exception.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            with self.assertRaises(wg.LedgerUndecodable):
                led.record(1)
            self.assertEqual(Path(led.path).read_bytes(), before)


# ===========================================================================
# WHAT THE RECORD IS ALLOWED TO SAY -- the history, and its bounds
# ===========================================================================

class TestTheHistoryTheRefusalCarries(unittest.TestCase):

    def test_a_sound_record_reports_the_whole_run_total_not_the_entry_sum(self):
        # The whole-run total is the conservative source: it is set aside FIRST on
        # every sanctioned operation, so it is never smaller than what the
        # per-action entries can account for.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _real_shaped(led, 25, 4), expected_scope=led.ledger_scope)
            self.assertFalse(decode.decoded)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertEqual(decode.refusal.legacy_history.reserved_units, 25)

    def test_the_entry_sum_is_never_the_reported_total_even_when_it_could_be(self):
        # The plan's ambiguous shape: one total and two entries that add to it.
        # Two histories fit it and the record carries nothing to tell them apart,
        # so the sum is not used. Both entries are RECOGNISED here -- they end with
        # the expected action -- which is exactly why this case has to be pinned:
        # it is the one where summing would look correct.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 20,
                            "a::" + OP_KIND: 10,
                            "b::" + OP_KIND: 10})
            decode = wg.decode_ledger_document(
                document, expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertEqual(decode.refusal.legacy_history.reserved_units, 20)

    def test_a_boolean_total_is_refused_rather_than_read_as_one(self):
        # `True` IS an integer in this language, so a bool total would pass an
        # int check, pass a non-negative check, and be reported as a set-aside
        # count of one. Pinned separately from the fractional case because that
        # case is caught by the int check and this one is not -- a matrix entry
        # using only a float leaves this arm untested.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            for value, expected in ((True, wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT),
                                    (False, wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT),
                                    (1, wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)):
                decode = wg.decode_ledger_document(
                    _v1(led.ledger_scope.window_id,
                        {wg.AGGREGATE_LEDGER_KEY: value}),
                    expected_scope=led.ledger_scope)
                self.assertEqual(decode.refusal.condition, expected, repr(value))

    def test_a_boolean_per_action_number_is_refused_rather_than_read_as_one(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _v1(led.ledger_scope.window_id,
                    {wg.AGGREGATE_LEDGER_KEY: 5, SURFACE + "::" + OP_KIND: True}),
                expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_LEGACY_ENTRY_NOT_AN_INT)

    def test_an_aggregate_only_record_is_the_normal_shape_not_an_anomaly(self):
        # A record with no per-action entry is what an ungated action always
        # produces, and what a real first run on a fresh project produced. It is
        # indistinguishable between at least three histories, so the shape is not
        # diagnostic: it decodes exactly like the keyed shape and nothing branches
        # on it.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            aggregate_only = wg.decode_ledger_document(
                _v1(led.ledger_scope.window_id, {wg.AGGREGATE_LEDGER_KEY: 3}),
                expected_scope=led.ledger_scope)
            keyed = wg.decode_ledger_document(
                _real_shaped(led, 3, 3), expected_scope=led.ledger_scope)
            self.assertEqual(aggregate_only.refusal.condition,
                             keyed.refusal.condition)
            self.assertEqual(aggregate_only.refusal.legacy_history,
                             keyed.refusal.legacy_history)

    def test_the_history_carries_no_action_and_no_outside_system_name(self):
        """AN ORPHAN CANNOT BE PAUSED BY ITS ACTION, enforced by having nothing to
        pause by. The record's key is not trusted enough to select one -- so the
        decode hands out no action name and no outside-system name at all, and a
        consumer that wants to block on this record can only block the project."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _real_shaped(led, 25, 25), expected_scope=led.ledger_scope)
            history = decode.refusal.legacy_history
            names = {f.name for f in dataclasses.fields(history)}
            self.assertEqual(names, {"reserved_units", "identity_status"})
            # ...and no VALUE carries one either, which is the half a field-name
            # check alone would miss.
            values = " ".join(str(getattr(history, n)) for n in sorted(names))
            for leaked in (OP_KIND, SURFACE, SURFACE + "::" + OP_KIND,
                           wg.AGGREGATE_LEDGER_KEY):
                self.assertNotIn(leaked, values)

    def test_a_refused_record_carries_no_history_at_all(self):
        # The distinction has to be readable: "this record says N" and "this
        # record says nothing anyone can use" are different findings, and a
        # consumer must not be able to read a stale or default number off the
        # second.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _v1(led.ledger_scope.window_id,
                    {wg.AGGREGATE_LEDGER_KEY: 5, SURFACE + "::other": 1}),
                expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED)
            self.assertIsNone(decode.refusal.legacy_history)

    def test_every_other_refusal_in_the_module_carries_no_history_either(self):
        # A positive control on the field itself: it is None everywhere except the
        # one arm that fills it, so a test reading it cannot be satisfied by a
        # default that happens to be there.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            for document in ({"schema": wg.LEDGER_SCHEMA_V2},
                             {"schema": "invocation_ledger-v9"},
                             ["not", "a", "mapping"]):
                decode = wg.decode_ledger_document(
                    document, expected_scope=led.ledger_scope)
                self.assertFalse(decode.decoded)
                self.assertIsNone(decode.refusal.legacy_history)


# ===========================================================================
# EXACT EXPECTED-SUFFIX MATCHING -- and the two records a splitter gets wrong
# ===========================================================================

class TestTheEntryMatchIsAnExactExpectedSuffix(unittest.TestCase):
    """The action component has NO character validation anywhere -- the contract
    registry documents itself as a plain, unvalidated registration -- so an
    outside-system name containing the separator and an ACTION containing the
    separator produce the SAME stored key. Each splitter rejects one of them."""

    # The one key, and the two different (outside system, action) pairs that
    # serialize to it.
    AMBIGUOUS_KEY = "team::mail::modify"
    SPLIT_ACTION = "mail::modify"   # outside system "team"
    RSPLIT_ACTION = "modify"        # outside system "team::mail"

    def _decode_under(self, action):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d, op_kind=action)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 4, self.AMBIGUOUS_KEY: 4})
            return wg.decode_ledger_document(document,
                                             expected_scope=led.ledger_scope)

    def test_the_same_stored_key_is_recognised_under_both_readings(self):
        for action in (self.SPLIT_ACTION, self.RSPLIT_ACTION):
            decode = self._decode_under(action)
            self.assertEqual(
                decode.refusal.condition, wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1,
                f"the stored key was rejected when the action is {action!r}")
            self.assertEqual(decode.refusal.legacy_history.reserved_units, 4)

    def test_each_splitter_would_reject_exactly_one_of_the_two(self):
        """THE IMPOSTORS, RUN AGAINST THE PIN. A pin that only says "both are
        accepted" could be satisfied by a decoder that accepts everything, so the
        two rejected-by-a-splitter readings are computed here and shown to be
        different -- which is what makes the pin above discriminate."""
        key = self.AMBIGUOUS_KEY
        self.assertEqual(key.split("::", 1)[1], self.SPLIT_ACTION)
        self.assertEqual(key.rsplit("::", 1)[1], self.RSPLIT_ACTION)
        self.assertNotEqual(self.SPLIT_ACTION, self.RSPLIT_ACTION)
        # A leading-split reader accepts only the first reading, a trailing-split
        # reader only the second, and the exact-suffix reader accepts both.
        for action in (self.SPLIT_ACTION, self.RSPLIT_ACTION):
            self.assertTrue(key.endswith("::" + action))
        self.assertNotEqual(key.split("::", 1)[1], self.RSPLIT_ACTION)
        self.assertNotEqual(key.rsplit("::", 1)[1], self.SPLIT_ACTION)

    def test_a_key_for_a_different_action_is_still_rejected(self):
        # Exact-suffix matching is not "accept anything": a key whose action
        # component is a different action refuses the whole record.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d, op_kind="modify")
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 4, "team::delete": 4})
            decode = wg.decode_ledger_document(document,
                                               expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED)

    def test_a_key_that_merely_ends_with_the_action_letters_is_rejected(self):
        # The separator is part of the expected suffix, so a key ending in the
        # action's letters without it does not match -- the substring trap that
        # made an unrelated pin accept 8 of 16 refusals.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d, op_kind="modify")
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 4, "team_modify": 4})
            decode = wg.decode_ledger_document(document,
                                               expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED)

    def test_the_real_operator_key_is_recognised_against_the_real_action(self):
        # The measured shape, not an invented one: an outside-system component
        # that resembles neither the capability's id nor the action.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d, op_kind=REAL_OP_KIND)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: REAL_AGGREGATE,
                            REAL_KEY: REAL_AGGREGATE})
            decode = wg.decode_ledger_document(document,
                                               expected_scope=led.ledger_scope)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertEqual(decode.refusal.legacy_history.reserved_units,
                             REAL_AGGREGATE)


# ===========================================================================
# NO VERIFIED RUN TO CHECK AGAINST -- the population the design question is about
# ===========================================================================

class TestARecordWhoseRunIsGone(unittest.TestCase):
    """The run records are not durable -- their folder is excluded from version
    control and nothing in it is tracked -- so an earlier-format record with no
    surviving run to check it against is a real and probably common population."""

    def test_an_aggregate_only_record_still_reports_its_total_with_no_run(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _v1(led.ledger_scope.window_id, {wg.AGGREGATE_LEDGER_KEY: 7}),
                expected_scope=None)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertEqual(decode.refusal.legacy_history.reserved_units, 7)
            self.assertEqual(decode.refusal.legacy_history.identity_status,
                             wg.LEDGER_LEGACY_IDENTITY_UNESTABLISHED)

    def test_a_keyed_record_with_no_run_refuses_with_its_own_condition(self):
        # Nothing supplies the expected action, so no entry can be recognised --
        # and an unrecognised entry makes the WHOLE record undecodable. This is
        # the fail-closed direction and it is deliberate: guessing which action an
        # entry covers is inferring identity from the corrupted artifact.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _real_shaped(led, 25, 25), expected_scope=None)
            self.assertEqual(
                decode.refusal.condition,
                wg.LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN)
            self.assertIsNone(decode.refusal.legacy_history)

    def test_identity_is_established_only_when_a_run_was_supplied(self):
        # Differing in EXACTLY one respect: whether a verified run's identity was
        # supplied to check against. Same file, two reads.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 7})
            with_run = wg.decode_ledger_document(
                document, expected_scope=led.ledger_scope)
            without = wg.decode_ledger_document(document, expected_scope=None)
            self.assertEqual(with_run.refusal.legacy_history.identity_status,
                             wg.LEDGER_LEGACY_IDENTITY_RECOMPUTED)
            self.assertEqual(without.refusal.legacy_history.identity_status,
                             wg.LEDGER_LEGACY_IDENTITY_UNESTABLISHED)
            self.assertNotEqual(wg.LEDGER_LEGACY_IDENTITY_RECOMPUTED,
                                wg.LEDGER_LEGACY_IDENTITY_UNESTABLISHED)

    def test_an_unestablished_identity_only_ever_comes_from_a_bare_total(self):
        """The invariant that makes the weaker status safe: a record can only
        reach it by having NO per-action entry at all, because an entry with
        nothing to check it against refuses the record outright."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            reported = 0
            for counts in ({wg.AGGREGATE_LEDGER_KEY: 1},
                           {wg.AGGREGATE_LEDGER_KEY: 1,
                            SURFACE + "::" + OP_KIND: 1},
                           {wg.AGGREGATE_LEDGER_KEY: 1, "anything": 1}):
                decode = wg.decode_ledger_document(
                    _v1(led.ledger_scope.window_id, counts), expected_scope=None)
                history = decode.refusal.legacy_history
                if history is not None:
                    self.assertEqual(set(counts), {wg.AGGREGATE_LEDGER_KEY})
                    self.assertEqual(history.identity_status,
                                     wg.LEDGER_LEGACY_IDENTITY_UNESTABLISHED)
                    reported += 1
            # NOT VACUOUS, and it would have been: two of the three inputs
            # produce no history at all, so an implementation that ALWAYS
            # returned None would satisfy every assertion in the loop above
            # while the invariant this test is named for went unchecked.
            # Exactly one of the three must report a history.
            self.assertEqual(reported, 1)

    def test_a_record_filed_under_another_run_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            other = _scope(run_id="run-2026-08-07-9999")
            decode = wg.decode_ledger_document(
                _v1(other.window_id, {wg.AGGREGATE_LEDGER_KEY: 1}),
                expected_scope=led.ledger_scope)
            self.assertEqual(
                decode.refusal.condition,
                wg.LEDGER_REFUSAL_LEGACY_WINDOW_ID_DISAGREES_WITH_EXPECTED)
            self.assertIsNone(decode.refusal.legacy_history)


# ===========================================================================
# ONE TOKEN PER CONDITION, AND EACH ONE RUN AGAINST ITS SIBLINGS
# ===========================================================================

def _one_legacy_document_per_condition(led):
    """One input per earlier-format condition, each derived from the SAME sound
    record by changing exactly ONE thing.

    Each value is ``(document, uses_a_verified_run)``. The second half is part of
    the input, not a convenience: ONE condition exists only when there is no
    verified run to check entries against, so a matrix built under a single fixed
    reader state could not produce it and would silently under-cover the
    population it claims to enumerate."""
    agg = wg.AGGREGATE_LEDGER_KEY
    wid = led.ledger_scope.window_id
    key = SURFACE + "::" + OP_KIND
    other = _scope(run_id="run-2026-08-07-9999")
    return {
        wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1:
            (_v1(wid, {agg: 5, key: 5}), True),
        wg.LEDGER_REFUSAL_LEGACY_WINDOW_ID_ABSENT:
            ({"schema": wg.LEDGER_SCHEMA_V1, "counts": {agg: 5, key: 5}}, True),
        wg.LEDGER_REFUSAL_LEGACY_WINDOW_ID_DISAGREES_WITH_EXPECTED:
            (_v1(other.window_id, {agg: 5, key: 5}), True),
        wg.LEDGER_REFUSAL_LEGACY_COUNTS_ABSENT:
            ({"schema": wg.LEDGER_SCHEMA_V1, "ledger_window_id": wid}, True),
        wg.LEDGER_REFUSAL_LEGACY_COUNTS_NOT_A_MAPPING:
            (_v1(wid, ["not", "a", "mapping"]), True),
        wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_ABSENT:
            (_v1(wid, {key: 5}), True),
        wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_NOT_AN_INT:
            (_v1(wid, {agg: 5.0, key: 5}), True),
        wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_NEGATIVE:
            (_v1(wid, {agg: -1000, key: 0}), True),
        wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED:
            (_v1(wid, {agg: 5, SURFACE + "::a_different_action": 5}), True),
        wg.LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN:
            (_v1(wid, {agg: 5, key: 5}), False),
        wg.LEDGER_REFUSAL_LEGACY_ENTRY_NOT_AN_INT:
            (_v1(wid, {agg: 5, key: 5.0}), True),
        wg.LEDGER_REFUSAL_LEGACY_ENTRY_NEGATIVE:
            (_v1(wid, {agg: 5, key: -5}), True),
        wg.LEDGER_REFUSAL_LEGACY_ENTRIES_EXCEED_AGGREGATE:
            (_v1(wid, {agg: 5, key: 6}), True),
    }


class TestEveryLegacyPinDiscriminates(unittest.TestCase):

    def test_each_condition_is_produced_by_its_own_input_and_no_other(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            cases = _one_legacy_document_per_condition(led)
            self.assertEqual(len(cases), 13)
            produced = {}
            for expected, (document, with_run) in cases.items():
                decode = wg.decode_ledger_document(
                    document,
                    expected_scope=led.ledger_scope if with_run else None)
                self.assertFalse(decode.decoded, expected)
                produced[expected] = decode.refusal.condition
            for expected, actual in produced.items():
                self.assertEqual(actual, expected)
            self.assertEqual(len(set(produced.values())), len(cases))
            for expected in cases:
                accepting = [name for name, actual in produced.items()
                             if actual == expected]
                self.assertEqual(
                    accepting, [expected],
                    f"the pin for {expected} is satisfied by {len(accepting)} of "
                    f"{len(cases)} sibling inputs, not 1")

    def test_the_sound_and_no_run_inputs_differ_in_exactly_one_respect(self):
        # Two of the thirteen carry the SAME document and differ only in whether a
        # verified run was supplied, which is what makes the pair a control rather
        # than two unrelated inputs.
        cases = _one_legacy_document_per_condition(_led("/nonexistent"))
        sound, sound_run = cases[wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1]
        no_run, no_run_run = cases[
            wg.LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN]
        self.assertEqual(sound, no_run)
        self.assertNotEqual(sound_run, no_run_run)

    def test_the_conditions_this_file_names_are_the_modules_own(self):
        declared = {v for k, v in vars(wg).items()
                    if k.startswith("LEDGER_REFUSAL_LEGACY_")
                    and isinstance(v, str)}
        self.assertEqual(len(declared), 12)
        cases = set(_one_legacy_document_per_condition(_led("/nonexistent")))
        # The sound record's condition is the pre-existing earlier-format token,
        # so the matrix covers the twelve legacy ones plus it -- and a thirteenth
        # legacy token added later with no input fails here.
        self.assertEqual(cases - {wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1}, declared)


# ===========================================================================
# THE SENTENCES THE OPERATOR IS HANDED
# ===========================================================================

class TestNoLegacySentenceLeaksAnInternalName(unittest.TestCase):
    """The leak scan bans the aggregate key's SYMBOL NAME and not the string it
    holds, and it bans neither the outside-system component nor the raw action
    VALUE -- so the natural thing to write in one of these refusals, naming the
    key that could not be recognised, would emit an operator's own outside-system
    name and pass every existing scan. Driven from the real list plus the three
    values that list cannot see."""

    def _terms(self):
        terms = list(FORBIDDEN_INTERNAL_TERMS)
        self.assertEqual(len(terms), 34)
        # POSITIVE CONTROL on the list: it does catch the class it exists for.
        self.assertEqual([t for t in terms if t in "LedgerScope.contract_hash x"],
                         ["contract_hash"])
        # ...and NEGATIVE CONTROLS proving the additions are needed, because a
        # scan that already covered them would make them decorative. The loop
        # covered four of the five while the report claimed five: the joined
        # fixture key was added without one, so the control set and the addition
        # set are now built from ONE list rather than two that can disagree.
        additions = [wg.AGGREGATE_LEDGER_KEY, SURFACE, OP_KIND, REAL_KEY,
                     SURFACE + "::" + OP_KIND]
        self.assertEqual(len(additions), 5)
        for uncovered in additions:
            self.assertEqual([t for t in terms if t in uncovered], [],
                             f"{uncovered!r} is already covered by the list, so "
                             f"adding it below proves nothing")
        return terms + additions

    def test_no_legacy_refusal_reason_names_an_internal_name_or_value(self):
        terms = self._terms()
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            checked = 0
            for name, (document, with_run) in (
                    _one_legacy_document_per_condition(led).items()):
                decode = wg.decode_ledger_document(
                    document,
                    expected_scope=led.ledger_scope if with_run else None)
                self.assertFalse(decode.decoded, name)
                leaked = [t for t in terms if t in decode.refusal.reason]
                self.assertEqual(leaked, [], f"{name}: {decode.refusal.reason}")
                checked += 1
            self.assertEqual(checked, 13)

    def test_no_legacy_repair_sentence_names_an_internal_name_or_value(self):
        terms = self._terms()
        for condition in _one_legacy_document_per_condition(_led("/nonexistent")):
            sentence = wg.ledger_repair_instruction(condition)
            self.assertEqual([t for t in terms if t in sentence], [], condition)

    def test_no_gate_sentence_for_a_legacy_record_leaks(self):
        # Through the REAL gate, which builds its sentence from the decoder's, so
        # a leak in either half shows up here. The gate always holds the run it is
        # checking, so the one condition that needs no verified run is not
        # reachable from here -- stated as a count rather than skipped silently.
        terms = self._terms()
        checked = 0
        for condition, (_, with_run) in (
                _one_legacy_document_per_condition(_led("/nonexistent")).items()):
            if not with_run:
                continue
            with tempfile.TemporaryDirectory() as d:
                led = _led(d)
                _seed(led, _one_legacy_document_per_condition(led)[condition][0])
                dec = _gate(led)
                self.assertFalse(dec.permitted, condition)
                self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                                 wg.CONDITION_LEDGER_UNDECODABLE, condition)
                reason = dec.refusal.detail["reason"]
                self.assertEqual([t for t in terms if t in reason], [],
                                 f"{condition}: {reason}")
                checked += 1
        self.assertEqual(checked, 12)


class TestTheCorrectedSentenceIsTrue(unittest.TestCase):
    """The shipped sentence said the earlier format "does not carry the identity
    of the run it belongs to". Measured on 15 real records: every one of them
    carries a stored run identifier. The sentence was false, and it is the arm
    this work rewrites."""

    def _reason(self, expected_scope):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_document(
                _real_shaped(led, 25, 25),
                expected_scope=led.ledger_scope if expected_scope else None)
            return decode.refusal.reason

    def test_the_false_clause_is_gone(self):
        reason = self._reason(True)
        self.assertNotIn("does not carry the identity of the run", reason)

    def test_the_sentence_says_what_is_actually_missing(self):
        # What the earlier format lacks is the DESCRIPTION the record would need
        # to check its own identity -- not the identity itself.
        reason = self._reason(True)
        self.assertIn("earlier format", reason)
        self.assertIn("for itself", reason)

    def test_the_sentence_reports_the_total_the_record_does_hold(self):
        reason = self._reason(True)
        self.assertIn("25", reason)
        # ...and it says SET ASIDE, never applied: the earlier format's total
        # counts what was reserved, and a later refusal leaves the reservation
        # standing, so "applied" would be a false claim about an outside system.
        self.assertIn("set aside", reason)
        self.assertNotIn("already applied", reason)


class TestTheNamedRepairClearsTheLegacyConditions(unittest.TestCase):

    def test_every_legacy_condition_gets_the_earlier_format_repair_family(self):
        generic = wg.ledger_repair_instruction("some_unclassified_condition")
        permissions = wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_INACCESSIBLE)
        for condition in _one_legacy_document_per_condition(_led("/nonexistent")):
            sentence = wg.ledger_repair_instruction(condition)
            self.assertNotEqual(sentence, generic, condition)
            self.assertNotEqual(sentence, permissions, condition)
            self.assertIn("fresh approval", sentence)
            # A restored copy of an earlier-format record is still in the earlier
            # format, so the backup repair does not clear any of these.
            self.assertNotIn("restore that file from a backup", sentence)

    def test_a_damaged_record_is_not_told_it_is_the_record_of_what_happened(self):
        # The sound arm says the file is the record of what happened. For a record
        # whose own numbers could not be read that is false, so the two arms do
        # not share a sentence.
        sound = wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
        damaged = wg.ledger_repair_instruction(
            wg.LEDGER_REFUSAL_LEGACY_ENTRIES_EXCEED_AGGREGATE)
        self.assertNotEqual(sound, damaged)
        self.assertIn("it is the record of what happened", sound)
        self.assertNotIn("it is the record of what happened", damaged)

    def test_the_named_repair_is_performed_and_actually_clears_the_block(self):
        """A blocking condition whose named repair does not clear it is a state
        the operator cannot leave. The repair is "get a fresh approval", so it is
        performed here: a new approval derives a NEW window, whose file does not
        exist yet, and the write proceeds."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 5, "x::other_action": 5}))
            blocked = _gate(led)
            self.assertFalse(blocked.permitted)
            self.assertEqual(blocked.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED)
            self.assertIn(wg.ledger_repair_instruction(
                wg.LEDGER_REFUSAL_LEGACY_ENTRY_UNRECOGNISED),
                blocked.refusal.detail["reason"])
            # PERFORM IT: a fresh approval is a new run, hence a new window.
            fresh = _led(d, run_id="run-2026-08-07-0002")
            self.assertNotEqual(fresh.path, led.path)
            self.assertTrue(_gate(fresh).permitted)

    def test_the_gate_emits_the_sentence_chosen_for_the_legacy_condition(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _real_shaped(led, 25, 25))
            dec = _gate(led)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertIn(wg.ledger_repair_instruction(
                wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1),
                dec.refusal.detail["reason"])


# ===========================================================================
# THE AGGREGATE KEY: ONE SPELLING, AND IT IS LIVE AGAIN
# ===========================================================================

class TestTheAggregateKeyHasOneSpelling(unittest.TestCase):

    def test_the_two_modules_share_one_object_not_two_equal_literals(self):
        # IDENTITY, not equality: two independently written literals with the same
        # characters would satisfy an equality assertion and would be exactly the
        # re-spelling this rule forbids.
        self.assertIs(run_envelope.AGGREGATE_LEDGER_KEY,
                      wg.AGGREGATE_LEDGER_KEY)

    def test_the_value_is_the_one_the_real_records_are_keyed_by(self):
        self.assertEqual(wg.AGGREGATE_LEDGER_KEY, "__run_envelope_aggregate__")

    def test_the_decoder_reads_the_total_through_that_key_and_no_other(self):
        # A control differing in exactly one respect: the SAME document, with the
        # total filed under a near-miss key, is not read as a total at all -- it
        # refuses for the total being missing, not for the number being wrong.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            wid = led.ledger_scope.window_id
            real = wg.decode_ledger_document(
                _v1(wid, {wg.AGGREGATE_LEDGER_KEY: 9}),
                expected_scope=led.ledger_scope)
            self.assertEqual(real.refusal.legacy_history.reserved_units, 9)
            near_miss = wg.decode_ledger_document(
                _v1(wid, {"_run_envelope_aggregate_": 9}),
                expected_scope=led.ledger_scope)
            self.assertEqual(near_miss.refusal.condition,
                             wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_ABSENT)
            self.assertIsNone(near_miss.refusal.legacy_history)


# ===========================================================================
# THE LOCK FILE THAT SHARES THE FOLDER -- characterised, not enumerated
# ===========================================================================

class TestTheLockFilesInTheSameFolder(unittest.TestCase):
    """Half of the entries in a real ledger folder are ZERO-BYTE lock files: the
    lock for a window is that window's record path with a suffix appended. A
    zero-byte file is not valid JSON, so an enumerator that lists the folder
    without filtering would refuse on every one of them -- on every project that
    has ever taken a lock, which is every project that has ever run anything.

    NO ENUMERATOR IS ADDED HERE, so this pins the hazard rather than a fix: the
    reader that will enumerate must filter on the record suffix, and the two
    facts it needs are asserted below."""

    def test_a_lock_file_is_zero_bytes_and_does_not_decode(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(1)
            lock = led.path + ".lock"
            self.assertTrue(os.path.exists(lock))
            self.assertEqual(os.path.getsize(lock), 0)
            decode = wg.decode_ledger_file(lock,
                                           expected_scope=led.ledger_scope)
            self.assertFalse(decode.decoded)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_UNPARSEABLE)

    def test_the_record_suffix_filter_excludes_the_lock_and_keeps_the_record(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(1)
            names = sorted(os.listdir(d))
            self.assertEqual(len(names), 2)
            kept = [n for n in names if n.endswith(".ledger.json")]
            self.assertEqual(kept, [os.path.basename(led.path)])


# ===========================================================================
# NOTHING NEW FIRES WHERE THERE IS NO EARLIER-FORMAT RECORD
# ===========================================================================

class TestTheLegacyArmIsUnreachableWithoutALegacyRecord(unittest.TestCase):

    def test_an_absent_ledger_folder_still_means_nothing_consumed(self):
        # A freshly emitted project has no ledger folder at all. The one sound
        # absence is unchanged, and no earlier-format condition is reachable.
        with tempfile.TemporaryDirectory() as d:
            missing = os.path.join(d, "does_not_exist", "invocation_ledgers")
            led = _led(missing)
            self.assertFalse(os.path.exists(missing))
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertTrue(decode.decoded)
            self.assertEqual(decode.state.verification_status,
                             wg.LEDGER_STATUS_ABSENT_FILE)
            self.assertEqual(decode.state.reserved_units, 0)
            self.assertTrue(_gate(led).permitted)

    def test_a_current_format_record_never_takes_a_legacy_arm(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(2)
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertTrue(decode.decoded)
            self.assertEqual(decode.state.reserved_units, 2)
            self.assertEqual(decode.state.verification_status,
                             wg.LEDGER_STATUS_ENVELOPE_CORROBORATED)


# ===========================================================================
# THE COMPOSED OPERATOR PARAGRAPH, OVER EVERY CONDITION THAT CAN REACH IT
# ===========================================================================
#
# The paragraph the gate builds for an undecodable record is ONE paragraph,
# SHARED by every ledger refusal -- the earlier format's and the current
# format's alike -- so a clause that is true for one family and false for
# another is still a false clause, and checking the new sentence in isolation
# cannot see it. These tests drive the REAL gate over every condition that can
# reach that paragraph and hold the whole composition to being true.
#
# WHAT WAS WRONG. The paragraph opens by saying the record "could not be read AS
# A TRUSTWORTHY COUNT" -- qualified, and true for every condition that reaches
# the arm, because that IS the arm's entry condition. It then closed by saying
# "A record that CANNOT BE READ is not evidence that nothing has been used" --
# the same claim with the qualifier dropped. Measured through the real gate: of
# the 25 conditions that reach this paragraph, only TWO are ones where the
# record genuinely could not be read (the file could not be opened, or was not
# JSON). For the other 23 the record was read perfectly and the refusal is about
# what it CONTAINS -- a negative count, another run's window, numbers that
# contradict each other, or an earlier-format total that cannot be tied to a
# run. The unqualified clause told all 23 of those operators something untrue.
#
# It reads worst on the one arm that reports a figure: that paragraph says the
# record could not be read, then says "It does say how much was set aside under
# it (25)", then says a record that cannot be read is not evidence -- one
# paragraph answering its own question two ways, to a reader who cannot inspect
# the file to settle it.

# The clause that was removed, kept as data so the pins below and the impostor
# control that proves they discriminate are driven from ONE spelling of it.
_THE_UNQUALIFIED_CLAUSE = ("A record that cannot be read is not evidence that "
                           "nothing has been used")
_THE_QUALIFIED_OPENING = "could not be read as a trustworthy count"
_THE_CORRECTED_CLAUSE = ("Not having a count that can be trusted is not the "
                         "same as knowing nothing was used")


def _every_condition_a_document_can_produce(led):
    """Every refusal condition reachable from a DOCUMENT, as
    ``condition -> (document, uses_a_verified_run)``.

    The UNION of the two matrices this suite already maintains, imported rather
    than re-listed: a third copy of either would be a fixture that can drift out
    of agreement with the thing it claims to enumerate, which is the defect this
    file's own retargeted fixtures were caught being. Completeness against the
    module's declared set is asserted below, not assumed."""
    cases = {condition: (document, True)
             for condition, document in _current_format_matrix(led).items()}
    for condition, pair in _one_legacy_document_per_condition(led).items():
        cases[condition] = pair
    return cases


class TestTheComposedParagraphIsTrueForEveryConditionItIsBuiltFor(unittest.TestCase):

    def _population(self, led):
        return _every_condition_a_document_can_produce(led)

    def test_the_population_is_the_modules_own_declared_set(self):
        """A condition added later must land in this check rather than escape
        it, so the population is joined against the module rather than counted.
        The two file-level conditions are excluded BY NAME because they are
        decided before a payload exists -- they are driven by file state in
        `test_the_two_file_level_conditions_are_the_only_ones_the_old_clause_was_true_for`."""
        declared = {v for k, v in vars(wg).items()
                    if k.startswith("LEDGER_REFUSAL_") and isinstance(v, str)}
        self.assertEqual(len(declared), 26)
        file_level = {wg.LEDGER_REFUSAL_INACCESSIBLE,
                      wg.LEDGER_REFUSAL_UNPARSEABLE}
        from_a_document = set(self._population(_led("/nonexistent")))
        self.assertEqual(from_a_document | file_level, declared)
        self.assertEqual(len(from_a_document), 24)

    def _paragraphs(self):
        """The REAL gate's paragraph for every condition it can be built for,
        as ``condition -> reason``. Asserted non-empty and complete by the
        caller: a loop over nothing satisfies every assertion in this class."""
        out = {}
        for condition, (_, with_run) in (
                self._population(_led("/nonexistent")).items()):
            if not with_run:
                # The gate always holds the run it is checking, so a condition
                # that exists only in the no-verified-run reader state cannot be
                # built here. Counted rather than skipped silently.
                continue
            with tempfile.TemporaryDirectory() as d:
                led = _led(d)
                _seed(led, self._population(led)[condition][0])
                decision = _gate(led)
                self.assertFalse(decision.permitted, condition)
                self.assertEqual(decision.refusal.detail["ledger_condition"],
                                 condition)
                out[condition] = decision.refusal.detail["reason"]
        # ...and the two file-level conditions, reached by file STATE rather
        # than by any document, which is the only way to reach them.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            Path(led.path).write_bytes(b"")
            decision = _gate(led)
            self.assertEqual(decision.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_UNPARSEABLE)
            out[wg.LEDGER_REFUSAL_UNPARSEABLE] = decision.refusal.detail["reason"]
            Path(led.path).write_text("{}", encoding="utf-8")
            os.chmod(led.path, 0o000)
            try:
                decision = _gate(led)
                self.assertEqual(decision.refusal.detail["ledger_condition"],
                                 wg.LEDGER_REFUSAL_INACCESSIBLE)
                out[wg.LEDGER_REFUSAL_INACCESSIBLE] = (
                    decision.refusal.detail["reason"])
            finally:
                os.chmod(led.path, 0o600)
        return out

    def test_no_paragraph_tells_an_operator_a_record_that_was_read_could_not_be(self):
        paragraphs = self._paragraphs()
        # Asserted BEFORE anything is read from it, and as an equality rather
        # than a floor: a loop over nothing, or over a shrunken population,
        # would satisfy every assertion below.
        self.assertEqual(len(paragraphs), 25)
        for condition, reason in paragraphs.items():
            self.assertNotIn(_THE_UNQUALIFIED_CLAUSE, reason, condition)
            # The QUALIFIED form is asserted present, not merely the false one
            # absent: deleting the clause outright would satisfy an absence
            # check while removing the thing that tells the operator why an
            # unreadable record is not a zero.
            self.assertIn(_THE_CORRECTED_CLAUSE, reason, condition)
            self.assertIn(_THE_QUALIFIED_OPENING, reason, condition)

    def test_the_two_file_level_conditions_are_the_only_ones_the_old_clause_was_true_for(self):
        """The measurement behind the rewrite, stated executably: 23 of the 25
        conditions that reach this paragraph are decided from a document that
        PARSED, so for those the record demonstrably was read. Only the two
        file-level conditions are ones where it was not."""
        from_a_document = set(self._population(_led("/nonexistent")))
        reachable = self._paragraphs()
        parsed = from_a_document & set(reachable)
        self.assertEqual(len(parsed), 23)
        self.assertEqual(set(reachable) - parsed,
                         {wg.LEDGER_REFUSAL_INACCESSIBLE,
                          wg.LEDGER_REFUSAL_UNPARSEABLE})

    def test_the_earlier_format_paragraph_reports_a_number_and_no_longer_denies_reading_it(self):
        """The sharpest instance, and the one that made this a contradiction
        rather than a looseness: this paragraph quotes a figure taken OUT of the
        record, so a clause saying the record could not be read denies, in the
        same breath, the number three sentences above it."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _real_shaped(led, 25, 25))
            reason = _gate(led).refusal.detail["reason"]
            self.assertIn("(25)", reason)
            self.assertIn("set aside", reason)
            self.assertNotIn(_THE_UNQUALIFIED_CLAUSE, reason)
            self.assertIn(_THE_CORRECTED_CLAUSE, reason)

    def test_the_absence_pin_above_rejects_the_paragraph_it_replaced(self):
        """GC-3, and the reason the pins above are worth having: an ``assertNotIn``
        is satisfied by every outcome that merely lacks the string, including a
        paragraph that says nothing at all. So the impostor is the REAL paragraph
        with the clause it replaced spliced back in, and the pin must reject it."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _real_shaped(led, 25, 25))
            real = _gate(led).refusal.detail["reason"]
            impostor = real.replace(_THE_CORRECTED_CLAUSE,
                                    _THE_UNQUALIFIED_CLAUSE)
            # The splice landed: a no-op replacement would make the assertion
            # below prove nothing about the pin.
            self.assertNotEqual(impostor, real)
            self.assertIn(_THE_UNQUALIFIED_CLAUSE, impostor)
            with self.assertRaises(AssertionError):
                self.assertNotIn(_THE_UNQUALIFIED_CLAUSE, impostor)


class TestTheSharedEarlierFormatRepairIsTrueForAllTwelve(unittest.TestCase):
    """ONE repair sentence covers twelve conditions, and it said "its own numbers
    could not be read". Measured against the twelve it is chosen for, that is
    false for the ones whose numbers read perfectly and whose refusal is about
    what those numbers COVER or whether they agree with each other."""

    def _the_twelve(self):
        legacy = {v for k, v in vars(wg).items()
                  if k.startswith("LEDGER_REFUSAL_LEGACY_") and isinstance(v, str)}
        # Derived from the module, so a thirteenth condition joining this repair
        # class is held to the same sentence rather than escaping the check.
        self.assertEqual(len(legacy), 12)
        return legacy

    def test_the_sentence_claims_only_what_is_true_of_all_twelve(self):
        for condition in self._the_twelve():
            sentence = wg.ledger_repair_instruction(condition)
            self.assertNotIn("its own numbers could not be read", sentence,
                             condition)
            self.assertIn("could be read as a count of what this run used",
                          sentence, condition)
            # The half that was always true, kept: the file is still evidence
            # the run happened and must not be deleted.
            self.assertIn("Keep this file rather than deleting it", sentence,
                          condition)

    def test_the_numbers_of_a_no_verified_run_record_are_demonstrably_readable(self):
        """The proof the old clause was false, and it is the SAME BYTES read
        twice. With a verified run the record's numbers are read and its total
        reported; with none, the identical document takes the repair class whose
        sentence said its numbers could not be read. What is missing is the RUN,
        never the numbers."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 9,
                            SURFACE + "::" + OP_KIND: 9})
            without = wg.decode_ledger_document(document, expected_scope=None)
            self.assertEqual(
                without.refusal.condition,
                wg.LEDGER_REFUSAL_LEGACY_ENTRIES_WITHOUT_A_VERIFIED_RUN)
            self.assertIsNone(without.refusal.legacy_history)
            self.assertIn(without.refusal.condition, self._the_twelve())
            with_run = wg.decode_ledger_document(document,
                                                 expected_scope=led.ledger_scope)
            self.assertEqual(with_run.refusal.condition,
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertEqual(with_run.refusal.legacy_history.reserved_units, 9)


# ===========================================================================
# THE IDENTITY FAMILY, PINNED THE WAY THE CONDITION FAMILY IS
# ===========================================================================

class TestTheIdentityStatusFamilyIsExhaustivelyPinned(unittest.TestCase):
    """The twelve condition tokens are joined against a set derived from the
    module, so a thirteenth fails loudly in two places. The two identity values
    had no such join: a third could be declared and the whole suite stayed
    green. That is the asymmetry closed here.

    THIS IS NOT A WRITE-AUTHORIZING ALLOWLIST, and it must not become one. No
    value of this field can authorize anything, because it rides on a REFUSAL
    and an earlier-format record never produces a decoded state to spend from --
    which is the property the whole design rests on. What is pinned is only that
    the family cannot GROW unnoticed, because the readers that will consume it
    are not written yet."""

    def _declared(self):
        return {k: v for k, v in vars(wg).items()
                if k.startswith("LEDGER_LEGACY_IDENTITY_") and isinstance(v, str)}

    def test_the_family_is_exactly_the_two_the_module_declares(self):
        declared = self._declared()
        self.assertEqual(set(declared),
                         {"LEDGER_LEGACY_IDENTITY_RECOMPUTED",
                          "LEDGER_LEGACY_IDENTITY_UNESTABLISHED"})
        # Values asserted distinct as well as named: two tokens spelled the same
        # would satisfy the name check and discriminate nothing, which is the
        # cardinality failure the condition family's own matrix exists to catch.
        self.assertEqual(len(set(declared.values())), 2)

    def test_every_declared_identity_value_is_produced_by_an_input(self):
        """The condition family's protection applied here: a declared value
        nothing can produce is either dead weight or a state a reader will meet
        with no test behind it. Same document, two reader states -- differing in
        exactly one respect."""
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            document = _v1(led.ledger_scope.window_id,
                           {wg.AGGREGATE_LEDGER_KEY: 7})
            produced = set()
            for expected_scope in (led.ledger_scope, None):
                decode = wg.decode_ledger_document(document,
                                                   expected_scope=expected_scope)
                produced.add(decode.refusal.legacy_history.identity_status)
            self.assertEqual(produced, set(self._declared().values()))

    def test_no_declared_identity_value_is_write_authorizing(self):
        # Derived from the module rather than named, so a third value added
        # later is checked by this too instead of arriving unexamined.
        for value in self._declared().values():
            self.assertNotIn(value, wg._WRITE_AUTHORIZING_LEDGER_STATUSES)
        self.assertEqual(wg._WRITE_AUTHORIZING_LEDGER_STATUSES,
                         frozenset({wg.LEDGER_STATUS_ABSENT_FILE,
                                    wg.LEDGER_STATUS_ENVELOPE_CORROBORATED}))


if __name__ == "__main__":
    unittest.main()
