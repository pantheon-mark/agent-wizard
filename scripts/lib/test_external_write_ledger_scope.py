"""The blast-radius ledger's IDENTITY and its strict decoder.

Two separate things are pinned here, and the first is a live fail-open.

THE FAIL-OPEN. The persistent ledger's reader used to answer an unreadable or
malformed file with an empty (all-zero) count, and its own docstring called that
"fail-safe ... never invents a non-zero count." For a blast-radius CAP that
reasoning is inverted: reading zero when the truth is twenty-five IS inventing
headroom. Worse, the value filter admitted any non-bool ``int``, INCLUDING
NEGATIVES, and the cap test is ``consumed + n > cap`` -- so a stored ``-1000``
manufactured headroom of ``cap - consumed``, unbounded below. A float value was
dropped silently while its siblings still counted, so a partial read was
presented as a whole one. And because the reserve is a read-modify-write, the
next reservation REWROTE the emptied interpretation over the file, destroying the
evidence that anything had ever been consumed.

The one absence that IS sound is preserved and pinned below: an absent ledger
FILE means zero consumed, because nothing was spent. The fail-open was a missing
or corrupt KEY inside a file that exists, and a file that exists but cannot be
read -- neither of which is evidence that nothing was spent.

THE IDENTITY. The window a ledger belongs to is derived from six values, and the
ledger file used to be handed only the derived digest -- a locator with nothing
binding it to the six inputs it came from. An immutable ``LedgerScope`` carries
all six, one constructor builds both the envelope-side and the ledger-side
representation from it, and the ledger's own reader recomputes the window id from
the payload's own scope and requires equality rather than trusting the stored
field. Neither API accepts independently assembled identity fields.

Runner: unittest, from wizard/scripts. Stdlib only.
"""

import json
import os
import stat as _stat
import sys
import tempfile
import unittest
from pathlib import Path

_AGENTS_LIB = Path(__file__).resolve().parents[3] / "wizard" / "agents" / "lib"
sys.path.insert(0, str(_AGENTS_LIB))

import external_write.write_gate as wg  # noqa: E402
from external_write.consent_narration import (  # noqa: E402
    FORBIDDEN_INTERNAL_TERMS,
)
from external_write.operations import Operation  # noqa: E402
from external_write.write_gate import (  # noqa: E402
    PersistentInvocationLedger,
    evaluate_write_gate,
)

# The refusal token this file pins, spelled ONCE here and pinned to the module's
# own constant by `test_the_token_this_file_pins_is_the_modules_own_constant`, so
# the literal cannot drift away from the thing it names.
_UNDECODABLE = "ledger_undecodable"

CAP_ID = "sheet_row_deleter"
OP_KIND = "delete_record"
SURFACE = "google_sheets"
CAP = 25

# The SIX window inputs, in one place, so both sides of every identity
# comparison in this file come from the same fixture.
_SIX = {
    "run_id": "run-2026-08-07-0001",
    "capability_id": CAP_ID,
    "op_kind": OP_KIND,
    "contract_hash": "c" * 64,
    "implementation_hash": "i" * 64,
    "reviewed_set_digest": "r" * 64,
}


def _op():
    return Operation(surface=SURFACE, object_id="o1", field="__record__",
                     new_value="<x>", op_kind=OP_KIND, batch_id="b1")


def _ds():
    return [{"id": CAP_ID, "name": CAP_ID, "action_class": "mutate",
             "risk_class": "irreversible_external",
             "declared_test_target": "native_undo",
             "blast_radius_cap": CAP, "recovery_profile_ref": "recovery/x.md",
             "accepted": True}]


def _scope(**overrides):
    """THE scope every test in this file builds a ledger from."""
    fields = dict(_SIX)
    fields.update(overrides)
    return wg.LedgerScope(**fields)


def _led(ledger_dir, **overrides):
    """THE ledger constructor for this file, in one place: the API takes a
    ``LedgerScope``, never an independently assembled window id."""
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


def _sound(led, reserved_units):
    """A well-formed CURRENT-schema document for `led`: its own scope, the window
    id that scope derives, and ONE reserved-unit count. Every corruption case
    below starts from this and changes exactly one thing, so the corruption is the
    only candidate explanation for the refusal.

    It used to take a MAP of per-operation counts. The key of that map was built
    from the operation's own surface, so it is deleted rather than re-spelled and
    this helper takes the integer the record now holds."""
    return {"schema": wg.LEDGER_SCHEMA_V2,
            "ledger_window_id": led.ledger_scope.window_id,
            "scope": led.ledger_scope.as_payload_scope(),
            "reserved_units": reserved_units}


def _sound_earlier_format(led, total=5):
    """A well-formed EARLIER-FORMAT document for `led`, in the shape the records
    on a real operator estate are actually in: a schema tag, a stored window id,
    and a map holding the run's whole-run total.

    IT REPLACES A FIXTURE THAT WAS NEVER AN EARLIER-FORMAT RECORD. The earlier
    format was previously stood in for by taking the CURRENT document above and
    swapping its schema tag -- a record carrying a scope block and a single count
    under the old tag, which no writer has ever produced. That was invisible while
    the tag alone decided the outcome, and the moment the earlier format started
    being READ it stopped being the thing it was named for: the same input now
    refuses for having no counts section at all. Measured on 15 real records, the
    shape below is the one that exists."""
    return {"schema": wg.LEDGER_SCHEMA_V1,
            "ledger_window_id": led.ledger_scope.window_id,
            "counts": {wg.AGGREGATE_LEDGER_KEY: total}}


# ===========================================================================
# THE LIVE FAIL-OPEN, closed. Driven through the REAL gate, because the claim is
# about what the cap does -- not about what a decoder returns.
# ===========================================================================

class TestTheCapCannotBeOpenedByCorruptLedgerState(unittest.TestCase):

    def _assert_refused_undecodable(self, dec, led, before):
        # PINNED to which refusal. The refusal population at this gate is
        # nineteen conditions wide, so an unpinned "refused" is satisfied by
        # most of them and establishes almost nothing.
        self.assertFalse(dec.permitted)
        self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY], _UNDECODABLE)
        # THE EVIDENCE SURVIVES. The reserve is a read-modify-write, so a read
        # that answered "empty" used to be written back over the file as a
        # well-formed ledger with the prior consumption gone. Compared as BYTES,
        # not text: a text comparison normalises newlines and could not see that
        # class of damage.
        self.assertEqual(Path(led.path).read_bytes(), before,
                         "a refused read must not rewrite the file")

    def test_a_negative_stored_count_cannot_manufacture_headroom(self):
        # The worst case, and it is not "reads as zero": consumed = -1000 makes
        # `consumed + n > cap` false for every n up to cap + 1000.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _sound(led, -1000))
            dec = _gate(led, n_units=CAP)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_float_value_is_not_dropped_leaving_a_partial_read(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _sound(led, 25.0))
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_boolean_value_is_not_a_count(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _sound(led, True))
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_counts_block_that_is_not_a_mapping_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, {})
            doc["reserved_units"] = "twenty five"
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_an_absent_counts_block_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, {})
            del doc["reserved_units"]
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_document_that_is_not_a_mapping_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, ["not", "a", "mapping"])
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_an_unparseable_ledger_file_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            with open(led.path, "w", encoding="utf-8") as f:
                f.write("{not json at all")
            before = Path(led.path).read_bytes()
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_file_that_exists_but_cannot_be_read_does_not_read_as_zero(self):
        # EXISTS-BUT-INACCESSIBLE is not ABSENT. An absent file is evidence that
        # nothing was spent; a file whose contents are unavailable is evidence
        # of nothing at all.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _sound(led, 1))
            os.chmod(led.path, 0o000)
            try:
                dec = _gate(led)
            finally:
                os.chmod(led.path, _stat.S_IRUSR | _stat.S_IWUSR)
            self._assert_refused_undecodable(dec, led, before)

    def test_an_unknown_future_schema_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            doc["schema"] = "invocation_ledger-v9"
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_an_absent_schema_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            del doc["schema"]
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_tampered_stored_window_id_refuses(self):
        # Self-validation, from the id side: the stored id no longer matches what
        # the record's own scope derives.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            doc["ledger_window_id"] = "0" * 64
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_tampered_scope_field_refuses(self):
        # Self-validation, from the scope side: perturbing ONE of the six inputs
        # means the record's scope no longer derives the id it stores.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            doc["scope"]["run_id"] = "run-somebody-elses"
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_another_windows_internally_consistent_record_refuses_globally(self):
        # THE CORROBORATION CASE, and it is the one that needs a positive control:
        # the record is perfectly self-consistent -- its scope derives its stored
        # id exactly -- and it is simply a DIFFERENT run's record, differing in
        # exactly ONE of the six inputs. Nothing about the record itself is wrong,
        # so only a comparison against an independently held scope can catch it.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            other = _scope(run_id="run-2026-08-07-9999")
            self.assertNotEqual(other.window_id, led.ledger_scope.window_id)
            doc = {"schema": wg.LEDGER_SCHEMA_V2,
                   "ledger_window_id": other.window_id,
                   "scope": other.as_payload_scope(),
                   "reserved_units": 1}
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_an_absent_scope_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            del doc["scope"]
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_a_scope_missing_one_field_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            doc = _sound(led, 1)
            del doc["scope"]["reviewed_set_digest"]
            before = _seed(led, doc)
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)

    def test_the_legacy_schema_is_recognised_and_refused_never_decoded(self):
        # A v1 payload is a KNOWN schema, so it is refused as legacy rather than
        # as unknown -- and it is never decoded into a count the cap is enforced
        # against. Converting one is a separate mechanism, not this decoder's.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, {"schema": wg.LEDGER_SCHEMA_V1,
                                 "ledger_window_id": led.ledger_scope.window_id,
                                 "counts": {"a_surface::an_op_kind": 25}})
            dec = _gate(led)
            self._assert_refused_undecodable(dec, led, before)


class TestTheOneAbsenceThatStaysSound(unittest.TestCase):
    """An absent ledger FILE means zero consumed. Green before and after -- it is
    here so a decoder that refuses everything cannot be mistaken for a correct
    one."""

    def test_an_absent_ledger_file_still_means_zero_consumed_and_permits(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            self.assertFalse(os.path.exists(led.path))
            dec = _gate(led)
            self.assertTrue(dec.permitted,
                            "an absent ledger file is not a corrupt one")

    def test_a_well_formed_payload_still_accumulates_and_enforces_the_cap(self):
        # The effective cap is DERIVED through the gate's own resolver rather than
        # spelled here, because the smallest of the contract's default and the
        # descriptor's override wins and a literal would silently stop being the
        # cap-edge the moment either changed.
        effective = wg.resolve_effective_cap(_op(), _ds(), capability_id=CAP_ID)
        self.assertIsNotNone(effective)
        self.assertGreater(effective, 1)
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            self.assertTrue(_gate(led, n_units=effective - 1).permitted)
            self.assertEqual(led.reserved_units, effective - 1)
            # And the record the reserve wrote is the CURRENT schema, carrying its
            # own scope -- so the count above was read back through the same
            # strict decoder every corruption case above goes through, not through
            # a laxer path the writer happens to satisfy.
            written = json.loads(Path(led.path).read_text(encoding="utf-8"))
            self.assertEqual(written["schema"], wg.LEDGER_SCHEMA_V2)
            self.assertEqual(written["scope"], led.ledger_scope.as_payload_scope())
            self.assertEqual(written["ledger_window_id"],
                             led.ledger_scope.window_id)
            dec = _gate(led, n_units=2)
            self.assertFalse(dec.permitted, "the cap must still be enforced")
            self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_BLAST_RADIUS_CAP_REACHED)


class TestTheTokenIsTheModulesOwn(unittest.TestCase):

    def test_the_token_this_file_pins_is_the_modules_own_constant(self):
        self.assertEqual(wg.CONDITION_LEDGER_UNDECODABLE, _UNDECODABLE)


# ===========================================================================
# THE IMPOSTOR MATRIX — every pin is RUN against every sibling condition
#
# "Pin to a typed field rather than prose" is not sufficient on its own. The
# question a pin has to survive is: how many of the outcomes this test could have
# received would satisfy this assertion? `detail["gate"]` is one literal across
# the whole refusal population, so it has cardinality 1 and discriminates nothing;
# a substring like "cap" matches "capability" too. So the pins below are not
# merely asserted — each one is run against an input built for EVERY OTHER
# condition, and required to accept only its own.
# ===========================================================================

def _one_document_per_condition(led):
    """One input per payload-level refusal condition, each derived from the SAME
    well-formed record by changing exactly ONE thing — so the changed thing is the
    only candidate explanation for the refusal."""
    def base():
        return _sound(led, 1)

    def without(field):
        doc = base()
        del doc[field]
        return doc

    def replacing(field, value):
        doc = base()
        doc[field] = value
        return doc

    other = _scope(run_id="run-2026-08-07-9999")

    cases = {
        wg.LEDGER_REFUSAL_NOT_A_MAPPING: ["not", "a", "mapping"],
        wg.LEDGER_REFUSAL_SCHEMA_ABSENT: without("schema"),
        # RETARGETED: a real earlier-format record, not the current one with its
        # tag swapped. See `_sound_earlier_format` for why the old stand-in stopped
        # exercising this condition the moment the earlier format was read rather
        # than merely recognised.
        wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1: _sound_earlier_format(led),
        wg.LEDGER_REFUSAL_SCHEMA_UNKNOWN: replacing("schema", "invocation_ledger-v9"),
        wg.LEDGER_REFUSAL_WINDOW_ID_ABSENT: without("ledger_window_id"),
        wg.LEDGER_REFUSAL_SCOPE_ABSENT: without("scope"),
        wg.LEDGER_REFUSAL_SCOPE_MALFORMED: replacing("scope", {"run_id": "x"}),
        wg.LEDGER_REFUSAL_SCOPE_DOES_NOT_DERIVE_ITS_WINDOW_ID:
            replacing("ledger_window_id", "0" * 64),
        wg.LEDGER_REFUSAL_SCOPE_DISAGREES_WITH_EXPECTED: {
            "schema": wg.LEDGER_SCHEMA_V2,
            "ledger_window_id": other.window_id,
            "scope": other.as_payload_scope(),
            "reserved_units": 1},
        # THREE CONDITIONS WHERE THERE WERE FIVE, and the two that went are not
        # untested -- they are unrepresentable. `counts_not_a_mapping` and
        # `counts_key_not_a_string` were both about the SHAPE of a map, and the
        # record no longer holds one; the second was already unreachable from a
        # file, because a JSON object's keys are always strings. A test kept for
        # them would be a test of a state no input can produce.
        wg.LEDGER_REFUSAL_RESERVED_UNITS_ABSENT: without("reserved_units"),
        wg.LEDGER_REFUSAL_RESERVED_UNITS_NOT_AN_INT: _sound(led, 25.0),
        wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE: _sound(led, -1000),
    }
    return cases


class TestEveryDecoderPinDiscriminates(unittest.TestCase):

    def test_each_condition_is_produced_by_its_own_input_and_no_other(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            cases = _one_document_per_condition(led)
            produced = {}
            for expected, document in cases.items():
                decode = wg.decode_ledger_document(
                    document, expected_scope=led.ledger_scope)
                self.assertFalse(decode.decoded,
                                 f"{expected}: the input meant to be refused was "
                                 f"accepted")
                produced[expected] = decode.refusal.condition

            # Each input produces its OWN condition...
            for expected, actual in produced.items():
                self.assertEqual(actual, expected)
            # ...and therefore each condition is produced by exactly ONE of the
            # inputs. Asserted as a count, so a token shared by two conditions --
            # the cardinality failure this matrix exists to catch -- fails here
            # rather than passing every individual assertion above.
            self.assertEqual(len(set(produced.values())), len(cases))
            for expected in cases:
                accepting = [name for name, actual in produced.items()
                             if actual == expected]
                self.assertEqual(
                    accepting, [expected],
                    f"the pin for {expected} is satisfied by {len(accepting)} of "
                    f"{len(cases)} sibling inputs, not 1")

    def test_the_two_file_level_conditions_are_not_reachable_by_a_payload(self):
        # Inaccessible and unparseable are decided BEFORE any payload exists, so
        # they must never be produced by a document — otherwise the file-level and
        # payload-level halves of the decoder would be telling the same story
        # twice, and a test pinning one could pass on the other.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            file_level = {wg.LEDGER_REFUSAL_INACCESSIBLE,
                          wg.LEDGER_REFUSAL_UNPARSEABLE}
            for document in _one_document_per_condition(led).values():
                decode = wg.decode_ledger_document(
                    document, expected_scope=led.ledger_scope)
                # Asserted BEFORE the refusal is dereferenced, so that a guard
                # which stops firing fails on this assertion rather than on an
                # AttributeError against a None refusal. A red that comes from
                # dereferencing None is still a red, and it is a worse one: it
                # cannot be told apart from a red caused by a typo.
                self.assertTrue(decode.decoded is False,
                                "a corrupt document was ACCEPTED")
                self.assertNotIn(decode.refusal.condition, file_level)

    def test_an_unsearchable_ledger_directory_is_not_read_as_an_absent_file(self):
        """THE ARM A MUTATION PROBE FOUND UNTESTED, and it is the dangerous one.

        `os.stat` on a mode-000 FILE succeeds — stat needs only search permission
        on the parent, not read permission on the file — so the mode-000 case is
        actually caught one step later, when `open` raises. The `os.stat` split
        between absent and inaccessible is reached by a different input: a ledger
        DIRECTORY that cannot be searched. Nothing exercised that, so widening the
        stat's `except FileNotFoundError` to `except OSError` — which would make an
        unreadable ledger directory read as "no file, nothing consumed" — passed
        the whole suite. That is the absent-versus-inaccessible fail-open, one
        directory up."""
        with tempfile.TemporaryDirectory() as d:
            inner = os.path.join(d, "invocation_ledgers")
            os.makedirs(inner)
            led = _led(inner)
            _seed(led, _sound(led, 25))
            os.chmod(inner, 0o000)
            try:
                # The precondition this test rests on, asserted rather than
                # assumed: if stat does not raise here, the test is measuring
                # something else and must say so instead of passing.
                with self.assertRaises(OSError) as raised:
                    os.stat(led.path)
                self.assertNotIsInstance(raised.exception, FileNotFoundError)
                decode = wg.decode_ledger_file(led.path,
                                               expected_scope=led.ledger_scope)
            finally:
                os.chmod(inner, _stat.S_IRWXU)
            self.assertFalse(
                decode.decoded,
                "an unsearchable ledger directory must not read as an absent file")
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_INACCESSIBLE)

    def test_a_non_directory_in_the_ledger_path_is_not_read_as_an_absent_file(self):
        # The sibling input to the same arm, and a different errno: a plain file
        # sitting where the ledger directory should be.
        with tempfile.TemporaryDirectory() as d:
            plain = os.path.join(d, "invocation_ledgers")
            with open(plain, "w", encoding="utf-8") as f:
                f.write("not a directory")
            led = _led(plain)
            with self.assertRaises(OSError) as raised:
                os.stat(led.path)
            self.assertNotIsInstance(raised.exception, FileNotFoundError)
            decode = wg.decode_ledger_file(led.path,
                                          expected_scope=led.ledger_scope)
            self.assertFalse(decode.decoded)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_INACCESSIBLE)

    def test_the_file_level_conditions_each_have_their_own_input(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            with open(led.path, "w", encoding="utf-8") as f:
                f.write("{not json at all")
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertFalse(decode.decoded)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_UNPARSEABLE)

            _seed(led, _sound(led, {}))
            os.chmod(led.path, 0o000)
            try:
                decode = wg.decode_ledger_file(led.path,
                                               expected_scope=led.ledger_scope)
            finally:
                os.chmod(led.path, _stat.S_IRUSR | _stat.S_IWUSR)
            self.assertFalse(decode.decoded)
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_INACCESSIBLE)


class TestTheGatePinDiscriminatesAgainstItsSiblingRefusals(unittest.TestCase):
    """The gate emits ONE condition token for every undecodable record, on purpose:
    a caller needs one branch for "the count is unavailable", and the specific
    cause travels in `detail["ledger_condition"]`. So the discrimination that
    matters at the gate is against the gate's OTHER refusals — and that is what is
    run here.

    NOT because the repair is the same for all of them. It is not, for two of
    them, and the sentence is chosen per condition — see
    `TestTheNamedRepairClearsTheConditionItIsNamedFor`. One token, several
    repairs."""

    def test_no_sibling_gate_refusal_produces_the_undecodable_condition(self):
        op = _op()
        siblings = {}

        # 1. Cap reached — a well-formed record at the cap.
        effective = wg.resolve_effective_cap(op, _ds(), capability_id=CAP_ID)
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _sound(led, effective))
            siblings["cap_reached"] = _gate(led)

            # 2. Lock unavailable — same well-formed record, no POSIX lock.
            original = wg._fcntl
            wg._fcntl = None
            try:
                siblings["lock_unavailable"] = _gate(led)
            finally:
                wg._fcntl = original

        # 3. Ledger absent — no ledger object at all.
        siblings["ledger_absent"] = evaluate_write_gate(
            op, target="live", descriptor_set=_ds(), cap_ledger=None, n_units=1,
            capability_id=CAP_ID, bound_surface=op.surface)

        # 4. Bound surface mismatch — the operation names another surface.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            siblings["bound_surface_mismatch"] = evaluate_write_gate(
                op, target="live", descriptor_set=_ds(), cap_ledger=led,
                n_units=1, capability_id=CAP_ID, bound_surface="somewhere_else")

        # 5. Not in the descriptor set — an empty set.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            siblings["not_in_descriptor_set"] = evaluate_write_gate(
                op, target="live", descriptor_set=[], cap_ledger=led, n_units=1,
                capability_id=CAP_ID, bound_surface=op.surface)

        for name, decision in siblings.items():
            self.assertFalse(decision.permitted, name)
            self.assertNotEqual(
                decision.refusal.detail[wg.REFUSAL_CONDITION_KEY], _UNDECODABLE,
                f"the sibling refusal {name!r} satisfies the undecodable pin, so "
                f"that pin does not discriminate")
        # And the five siblings are five DIFFERENT conditions, so this test is not
        # quietly measuring one refusal five times.
        self.assertEqual(
            len({d.refusal.detail[wg.REFUSAL_CONDITION_KEY]
                 for d in siblings.values()}), len(siblings))

    def test_the_specific_cause_travels_with_the_gate_refusal(self):
        # The one gate token is coarse by design, so the cause has to be carried
        # rather than lost: without this the operator-facing sentence would be the
        # only record of WHICH condition fired, and prose is not a channel a caller
        # can read.
        for document, expected in (
                (None, wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE),
                (wg.LEDGER_SCHEMA_V1, wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)):
            with tempfile.TemporaryDirectory() as d:
                led = _led(d)
                if document is None:
                    _seed(led, _sound(led, -1000))
                else:
                    _seed(led, _sound_earlier_format(led))
                dec = _gate(led)
                # Both asserted BEFORE the detail is indexed, so a guard that
                # stops firing fails on an assertion rather than on a KeyError or
                # on dereferencing a None refusal.
                self.assertFalse(dec.permitted)
                self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                                 _UNDECODABLE)
                self.assertEqual(dec.refusal.detail["ledger_condition"], expected)
                # AND THE REPAIR NAMES THE FILE. "Restore that file" is not a
                # repair an operator can perform; a blocking condition whose exit
                # cannot be followed is a state they cannot leave.
                self.assertEqual(dec.refusal.detail["ledger_path"], led.path)
                self.assertIn(led.path, dec.refusal.detail["reason"])


# ===========================================================================
# THE SCOPE ITSELF — write-once, validated, and one constructor for both sides
# ===========================================================================

class TestTheScopeIsOneImmutableIdentity(unittest.TestCase):

    def test_the_scope_derives_the_same_window_id_the_envelope_derivation_does(self):
        # ONE derivation in the package: the ledger's own id and the free function
        # the envelope reasons through must be the same value, or the record and
        # the envelope would disagree about which window they mean.
        self.assertEqual(_scope().window_id, wg.derive_ledger_window_id(**_SIX))

    def test_the_scope_is_write_once(self):
        scope = _scope()
        with self.assertRaises(Exception) as caught:
            scope.run_id = "run-rewritten"
        self.assertIn("FrozenInstanceError", type(caught.exception).__name__)
        self.assertEqual(scope.run_id, _SIX["run_id"])

    def test_each_of_the_six_fields_is_load_bearing_for_the_window_id(self):
        # A positive control differing in EXACTLY ONE respect, six times over: a
        # field that changed the id for some other reason would prove nothing.
        base = _scope().window_id
        for field in wg.LEDGER_SCOPE_FIELDS:
            perturbed = _scope(**{field: _SIX[field] + "-perturbed"})
            self.assertNotEqual(perturbed.window_id, base,
                                f"{field} does not affect the window id")

    def test_a_blank_field_refuses_construction_one_field_at_a_time(self):
        for field in wg.LEDGER_SCOPE_FIELDS:
            for blank in ("", "   ", None, 7):
                with self.assertRaises(ValueError) as caught:
                    _scope(**{field: blank})
                # Pinned to WHICH field, so a scope that refused for some other
                # reason cannot satisfy this.
                self.assertIn(f"LedgerScope.{field}", str(caught.exception))

    def test_both_representations_come_from_the_one_scope(self):
        scope = _scope()
        self.assertEqual(set(scope.as_payload_scope()),
                         set(wg.LEDGER_SCOPE_FIELDS))
        self.assertEqual(scope.as_payload_scope(), scope.as_envelope_identity())
        self.assertEqual(wg.LedgerScope.from_payload_scope(
            scope.as_payload_scope()), scope)

    def test_a_scope_block_with_a_seventh_field_is_refused(self):
        block = dict(_scope().as_payload_scope())
        block["surface"] = "google_sheets"
        with self.assertRaises(ValueError):
            wg.LedgerScope.from_payload_scope(block)

    def test_the_ledger_refuses_an_independently_assembled_window_id(self):
        # The API condition: a bare digest is a locator, and a ledger holding only
        # one cannot write the six inputs into its own record.
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(TypeError):
                PersistentInvocationLedger(_scope().window_id, ledger_dir=d)
            with self.assertRaises(TypeError):
                PersistentInvocationLedger(
                    _scope().as_payload_scope(), ledger_dir=d)

    def test_the_records_scope_block_is_the_ledgers_own_scope(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(3)
            written = json.loads(Path(led.path).read_text(encoding="utf-8"))
            self.assertEqual(written["scope"],
                             led.ledger_scope.as_payload_scope())
            # And the record RE-DERIVES its own id from its own contents, with no
            # envelope present at all.
            rebuilt = wg.LedgerScope.from_payload_scope(written["scope"])
            self.assertEqual(rebuilt.window_id, written["ledger_window_id"])


class TestTheConsumptionBound(unittest.TestCase):
    """An orphan — a record that re-derives its own window id with nothing to
    corroborate it — is admissible for a monotone safety decision and must never
    authorize a write."""

    def test_an_orphan_record_self_validates_and_reports_its_own_status(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(4)
            decode = wg.decode_ledger_file(led.path, expected_scope=None)
            self.assertTrue(decode.decoded)
            self.assertEqual(decode.state.verification_status,
                             wg.LEDGER_STATUS_SELF_CONSISTENT_ENVELOPE_ABSENT)
            # It CAN answer the monotone question: this window has history.
            self.assertEqual(decode.state.reserved_units, 4)
            self.assertEqual(decode.state.scope, led.ledger_scope)

    def test_an_orphan_record_may_not_authorize_a_write(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(4)
            orphan = wg.decode_ledger_file(led.path, expected_scope=None)
            self.assertFalse(wg.ledger_state_may_authorize_write(orphan.state))
            # ...while the corroborated read of the SAME file may. Differing in
            # exactly one respect: whether a scope was supplied to compare against.
            corroborated = wg.decode_ledger_file(
                led.path, expected_scope=led.ledger_scope)
            self.assertTrue(wg.ledger_state_may_authorize_write(
                corroborated.state))

    def test_no_read_time_status_is_ever_written_to_disk(self):
        # A persisted "this was verified" is an assertion no later reader can
        # check. Every status is derived on read, so none may appear in the file.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            led.record(1)
            text = Path(led.path).read_text(encoding="utf-8")
            for status in (wg.LEDGER_STATUS_ABSENT_FILE,
                           wg.LEDGER_STATUS_ENVELOPE_CORROBORATED,
                           wg.LEDGER_STATUS_SELF_CONSISTENT_ENVELOPE_ABSENT):
                self.assertNotIn(status, text)
            self.assertEqual(set(json.loads(text)),
                             {"schema", "ledger_window_id", "scope", "reserved_units"})

    def test_the_write_authorizing_status_set_is_an_allowlist(self):
        # Silence refuses: a status added later must not acquire write authority
        # by being forgotten.
        made_up = wg.LedgerState(schema=wg.LEDGER_SCHEMA_V2, reserved_units=0,
                                 scope=_scope(),
                                 verification_status="some_future_status")
        self.assertFalse(wg.ledger_state_may_authorize_write(made_up))


class TestTheMutatorsRefuseRatherThanReportZero(unittest.TestCase):

    def test_count_raises_rather_than_answering_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _sound(led, -1))
            with self.assertRaises(wg.LedgerUndecodable) as caught:
                led.reserved_units
            self.assertEqual(caught.exception.refusal.condition,
                             wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE)

    def test_record_refuses_rather_than_overwriting_the_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            before = _seed(led, _sound(led, -1))
            with self.assertRaises(wg.LedgerUndecodable):
                led.record(1)
            self.assertEqual(Path(led.path).read_bytes(), before)


# ===========================================================================
# WHAT THE OPERATOR IS ACTUALLY HANDED — the sentence, and whether its repair
# clears the thing it is emitted for
#
# Nothing in this package scanned refusal sentences, which is why a refusal built
# by interpolating an internal construction error shipped: its text names a field
# of the internal schema, and all six identity field names are on the list of
# internal identifiers that may never appear in operator-facing text. The scan
# below is driven from that list itself, never a copy of it.
# ===========================================================================

class TestNoRefusalSentenceNamesAnInternalField(unittest.TestCase):

    def _forbidden(self):
        terms = tuple(FORBIDDEN_INTERNAL_TERMS)
        # A zero from a scan is as suspect as a zero from a search. Two positive
        # controls: the list is the real one (non-trivially long), and it does in
        # fact catch the exact class of leak this test exists for.
        self.assertGreaterEqual(len(terms), 30)
        planted = "LedgerScope.contract_hash must be a non-blank string"
        self.assertEqual([t for t in terms if t in planted], ["contract_hash"])
        # ...and every one of the six identity field names is on it, which is why
        # ANY sentence built from a scope construction error leaks.
        self.assertEqual(
            sorted(f for f in wg.LEDGER_SCOPE_FIELDS if f in terms),
            sorted(wg.LEDGER_SCOPE_FIELDS))
        return terms

    def test_no_decoder_refusal_reason_names_an_internal_field(self):
        terms = self._forbidden()
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            documents = dict(_one_document_per_condition(led))
            # A SECOND malformed-scope shape, because the two take different
            # routes through the scope's own validation: a wrong field SET, and a
            # complete field set with one BLANK value. The second is the one whose
            # error text named a field.
            blank = _sound(led, 1)
            blank["scope"] = dict(led.ledger_scope.as_payload_scope(),
                                  contract_hash="")
            documents["scope_malformed_blank_field"] = blank
            for name, document in documents.items():
                decode = wg.decode_ledger_document(
                    document, expected_scope=led.ledger_scope)
                self.assertTrue(decode.decoded is False, name)
                leaked = [t for t in terms if t in decode.refusal.reason]
                self.assertEqual(leaked, [], f"{name}: {decode.refusal.reason}")

    def test_no_gate_undecodable_sentence_names_an_internal_field(self):
        # Through the REAL gate, condition by condition, because the gate builds
        # its sentence from the decoder's — so a leak in either one shows up here.
        terms = self._forbidden()
        checked = 0
        for name, document in _one_document_per_condition(_led("/nonexistent")).items():
            # EVERY condition in the matrix is now reachable from a file. The one
            # that was not -- a map key that is not a string -- described a shape
            # the record no longer has, so there is nothing to skip.
            with tempfile.TemporaryDirectory() as d:
                led = _led(d)
                doc = _one_document_per_condition(led)[name]
                _seed(led, doc)
                dec = _gate(led)
                self.assertFalse(dec.permitted, name)
                self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                                 wg.CONDITION_LEDGER_UNDECODABLE, name)
                reason = dec.refusal.detail["reason"]
                leaked = [t for t in terms if t in reason]
                self.assertEqual(leaked, [], f"{name}: {reason}")
                checked += 1
        # The loop actually ran over the population it claims to. TWELVE, not
        # the thirteen this asserted while the record held a map: the two
        # map-shape conditions were deleted with the map, and one of those two was
        # the entry this loop used to skip as unreachable from a file. So every
        # condition in the matrix is now checked and none is skipped.
        self.assertEqual(checked, 12)


class TestTheNamedRepairClearsTheConditionItIsNamedFor(unittest.TestCase):
    """A blocking condition whose named repair does not clear it is a state the
    operator cannot leave. The gate emits ONE condition token for every
    undecodable record — which is right, because a caller needs one branch — but
    the repair SENTENCE is not one sentence, because two of the conditions are
    not cleared by what the other twelve are cleared by."""

    def _conditions(self):
        # Derived from the module rather than re-spelled: a twenty-seventh
        # condition added later without a repair decision fails the coverage
        # assertion below instead of silently inheriting the wrong instruction.
        #
        # TWENTY-SIX, not the fourteen this asserted before the earlier format was
        # READ rather than merely recognised. Twelve conditions were added for it,
        # and they are separate tokens from their current-format siblings because
        # the repair differs: restoring an earlier-format record from a backup
        # produces another earlier-format record, so the general instruction does
        # not clear any of them.
        found = {v for k, v in vars(wg).items()
                 if k.startswith("LEDGER_REFUSAL_") and isinstance(v, str)}
        self.assertEqual(len(found), 26)
        return found

    def test_every_declared_condition_is_classified_by_the_one_repair_chooser(self):
        conditions = self._conditions()
        by_repair = {}
        for condition in conditions:
            by_repair.setdefault(wg.ledger_repair_instruction(condition),
                                 []).append(condition)
        # Exactly four repair classes, and each is asserted BY NAME rather than by
        # size. A size check is satisfied by any partition with the right shape, so
        # a condition that quietly moved from one class to another -- which is
        # exactly how a repair stops clearing the thing it is named for -- would
        # pass it. Sizes are stated too, so a class that grows and shrinks by one
        # in the same edit still fails.
        self.assertEqual(len(by_repair), 4)
        classes = {frozenset(v) for v in by_repair.values()}
        legacy = {v for k, v in vars(wg).items()
                  if k.startswith("LEDGER_REFUSAL_LEGACY_") and isinstance(v, str)}
        general = conditions - legacy - {wg.LEDGER_REFUSAL_INACCESSIBLE,
                                         wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1}
        self.assertEqual(classes, {
            frozenset({wg.LEDGER_REFUSAL_INACCESSIBLE}),
            frozenset({wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1}),
            frozenset(legacy),
            frozenset(general)})
        self.assertEqual(sorted(len(v) for v in by_repair.values()),
                         [1, 1, 12, 12])

    def test_an_unreadable_folder_is_not_told_a_fresh_approval_clears_it(self):
        # Measured: a fresh approval derives a NEW window, whose file lands in the
        # SAME folder — so for this condition the fresh-approval repair is false.
        sentence = wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_INACCESSIBLE)
        self.assertIn("could not be opened", sentence)
        self.assertIn("will not clear this", sentence)
        self.assertNotIn("restore that file from a backup", sentence)

    def test_the_earlier_format_is_not_told_a_backup_restore_clears_it(self):
        # A restored copy of a record in the earlier format is still in the
        # earlier format, so for this condition the backup repair is false.
        sentence = wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
        self.assertIn("will not clear it", sentence)
        self.assertIn("get a fresh approval", sentence)
        self.assertNotIn("restore that file from a backup", sentence)

    def test_a_corrupted_payload_is_still_offered_both_repairs(self):
        # The fourteen where both genuinely work — asserted so the narrowing above
        # cannot quietly become "nobody is told about backups any more".
        sentence = wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE)
        self.assertIn("restore that file from a backup", sentence)
        self.assertIn("get a fresh approval", sentence)

    def test_the_backup_repair_discloses_that_an_older_copy_rewinds_the_count(self):
        # THE REPAIR IS DEFENSIBLE; THE SILENCE ABOUT ITS COST WAS NOT. This is
        # the only one of the four repair classes that RECOMMENDS restoring, and
        # a restored older copy is a perfectly valid record — same window, same
        # scope, a smaller non-negative count — so the reader takes it at face
        # value and the allowance used since the copy was taken comes back.
        #
        # MEASURED end to end on this branch, through the real gate: a copy taken
        # at 5 of an approved 25, the window then driven to 25 of 25 and the
        # record corrupted so this very branch is the sentence the operator is
        # handed; restoring the copy cleared the block AND returned 20 spendable
        # units to a fully spent window.
        #
        # The fix is disclosure, not withdrawal: in this state the record is
        # unreadable and the gate is refusing, so restoring can be the least-bad
        # option and the alternative is a blocked window. What it must not be is
        # silent.
        sentence = wg.ledger_repair_instruction("some_unclassified_condition")
        low = sentence.lower()
        self.assertIn("restore that file from a backup", sentence)
        self.assertIn(
            "older count", low,
            "the one repair that recommends a restore must say an older copy holds an "
            "older count")
        self.assertTrue(
            "give back" in low or "gives back" in low,
            "it must say what that costs: the allowance already used comes back")
        self.assertIn("already used", low)
        # The three sibling branches must NOT acquire this clause: two of them
        # deny restore as a repair and the third is about permissions, so a
        # give-back sentence there would be false.
        for condition in (wg.LEDGER_REFUSAL_INACCESSIBLE,
                          wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1,
                          wg.LEDGER_REFUSAL_LEGACY_AGGREGATE_NEGATIVE):
            self.assertNotIn("older count", wg.ledger_repair_instruction(condition).lower())

    def test_the_sentence_the_gate_emits_is_the_one_chosen_for_the_condition(self):
        # The chooser is only worth having if the gate actually consults it, so
        # this reads the sentence off the real gate for two conditions whose
        # repairs differ, and requires each to carry its own.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _sound_earlier_format(led))
            dec = _gate(led)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1)
            self.assertIn(
                wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_SCHEMA_LEGACY_V1),
                dec.refusal.detail["reason"])
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            _seed(led, _sound(led, -1))
            dec = _gate(led)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE)
            self.assertIn(
                wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_RESERVED_UNITS_NEGATIVE),
                dec.refusal.detail["reason"])


class TestTheENFORCEDPathRefusesRatherThanRaising(unittest.TestCase):
    """The two headline tests for the absent-vs-inaccessible split call the
    decoder directly, and the decoder is right. But the reserve acquires its
    cross-process lock BEFORE it decodes, so on an unreadable ledger FOLDER the
    enforced path used to raise instead — a traceback reaching an operator this
    project defines as unable to interpret one."""

    def test_an_unreadable_ledger_folder_refuses_through_the_gate(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            os.chmod(os.path.dirname(led.path), 0o000)
            try:
                # PRECONDITION: the folder really is unreadable to this process,
                # so a green here cannot come from a chmod that did nothing.
                with self.assertRaises(OSError):
                    open(led.path + ".lock", "w").close()
                dec = _gate(led)
            finally:
                os.chmod(os.path.dirname(led.path),
                         _stat.S_IRWXU)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                             _UNDECODABLE)
            self.assertEqual(dec.refusal.detail["ledger_condition"],
                             wg.LEDGER_REFUSAL_INACCESSIBLE)
            # ...and the sentence it hands the operator is the permissions one,
            # not the fresh-approval one, because a fresh approval writes its new
            # record into the same unreadable folder.
            self.assertIn(
                wg.ledger_repair_instruction(wg.LEDGER_REFUSAL_INACCESSIBLE),
                dec.refusal.detail["reason"])

    def test_the_named_repair_actually_clears_it(self):
        # CONSTRAINTS: every blocking condition needs a repair that, performed
        # exactly as instructed, clears it. So the repair is PERFORMED here.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            os.chmod(os.path.dirname(led.path), 0o000)
            try:
                blocked = _gate(led)
            finally:
                os.chmod(os.path.dirname(led.path), _stat.S_IRWXU)
            self.assertFalse(blocked.permitted)
            self.assertEqual(blocked.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                             wg.CONDITION_LEDGER_UNDECODABLE)
            # The instructed repair, and nothing else: the folder can be read and
            # written again.
            cleared = _gate(led)
            self.assertTrue(
                cleared.permitted,
                "the repair the refusal names must actually clear the block")

    def test_a_fresh_window_in_the_same_unreadable_folder_still_refuses(self):
        # The reason the fresh-approval repair may NOT be offered for this
        # condition, measured rather than argued: a different run derives a
        # different window and therefore a different file, in the same folder.
        with tempfile.TemporaryDirectory() as d:
            first = _led(d)
            os.makedirs(os.path.dirname(first.path), exist_ok=True)
            fresh = _led(d, run_id="run-2026-08-07-0002")
            self.assertNotEqual(fresh.path, first.path)
            os.chmod(os.path.dirname(first.path), 0o000)
            try:
                dec = _gate(fresh)
            finally:
                os.chmod(os.path.dirname(first.path), _stat.S_IRWXU)
            self.assertFalse(dec.permitted)
            self.assertEqual(dec.refusal.detail[wg.REFUSAL_CONDITION_KEY],
                             _UNDECODABLE)

    def test_the_record_is_not_written_when_the_folder_cannot_be_opened(self):
        # Fail-closed means nothing was written, not merely that nothing was
        # permitted.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            os.chmod(os.path.dirname(led.path), 0o000)
            try:
                _gate(led)
            finally:
                os.chmod(os.path.dirname(led.path), _stat.S_IRWXU)
            self.assertEqual(sorted(os.listdir(os.path.dirname(led.path))), [])


class TestALinkToNothingIsNotAnAbsentFile(unittest.TestCase):
    """The one sound absence is sound because an absent file is positive evidence
    that no reservation was ever committed. A symlink whose target is gone is not
    that: something created the link, and what it pointed at is no longer there."""

    def test_a_dangling_symlink_at_the_record_path_does_not_read_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            os.symlink(os.path.join(d, "gone.ledger.json"), led.path)
            # PRECONDITION: a link exists and its target does not.
            self.assertTrue(os.path.islink(led.path))
            self.assertFalse(os.path.exists(led.path))
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertTrue(decode.decoded is False,
                            "a link to nothing must not read as an absent file")
            self.assertEqual(decode.refusal.condition,
                             wg.LEDGER_REFUSAL_INACCESSIBLE)

    def test_a_genuinely_absent_file_still_means_zero_consumed(self):
        # The control that keeps the change above from becoming "everything
        # refuses": the one sound absence is untouched.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertTrue(decode.decoded)
            self.assertEqual(decode.state.verification_status,
                             wg.LEDGER_STATUS_ABSENT_FILE)
            self.assertTrue(_gate(led).permitted)

    def test_a_symlink_to_a_real_record_is_still_read(self):
        # And it does not refuse a link that RESOLVES: the change distinguishes a
        # link to nothing from a link to something.
        with tempfile.TemporaryDirectory() as d:
            led = _led(d)
            real = os.path.join(d, "real.ledger.json")
            os.makedirs(os.path.dirname(led.path), exist_ok=True)
            with open(real, "w", encoding="utf-8") as f:
                f.write(json.dumps(_sound(led, 2)) + "\n")
            os.symlink(real, led.path)
            decode = wg.decode_ledger_file(led.path,
                                           expected_scope=led.ledger_scope)
            self.assertTrue(decode.decoded, "a link that resolves must be read")
            self.assertEqual(decode.state.reserved_units, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
