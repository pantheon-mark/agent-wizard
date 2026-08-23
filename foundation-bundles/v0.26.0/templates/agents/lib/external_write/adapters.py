"""Named-operation adapters for external writes.

Each adapter wraps one named operation kind (e.g. set_status, complete_tasks).
All writes go through run_operation, which enforces:

  1. Receipt validation — must be present, unexpired, and digest-match the op.
     (NEVER write without a valid, matching receipt.)
  2. Write via the surface's own validating path (no validation bypass).
  3. Native-API fail-fast value validity — attempt the write; if the surface
     rejects the value, catch the rejection, parse the allowed set from the
     surface's error, and return needs_operator_choice.  The adapter does NOT
     pre-fetch vocabulary schemas before the write (that is an enhancement for
     surfaces where machine-readable validation rules are cheap to fetch; it is
     not the default). For surfaces where dataValidation is not readable ahead
     of time, the native-reject path is the sole gate — and it fires reliably.
  4. Read-back verification on success, then optional mode-bounded post-write verification (Clause A).

Value-validity strategy (native-API fail-fast):
  - DEFAULT: attempt write -> catch surface ValueError / rejection -> parse
    allowed set from the error message -> return needs_operator_choice.
  - ENHANCEMENT (not implemented here): for surfaces like Google Sheets where
    the dataValidation rules ARE machine-readable via a field-masked
    spreadsheets.get call, a pre-write read-live pass can be layered on top
    to give a cleaner operator prompt before a round-trip.  That is a future
    adapter variant; this module establishes the default contract.
  - FAIL-CLOSED: if the value is controlled but the allowed set cannot be
    determined from the surface error, return needs_operator_choice with
    allowed=None so the caller is forced to ask the operator — never silently
    pass a write through an ambiguous controlled field.

Stdlib only — no third-party dependencies.
"""

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

from external_write.operations import Operation, Result
from external_write.verifiers import validate_postwrite_verification
from external_write.write_gate import (
    DRY_RUN_TARGET, InvocationLedger, resolve_effective_cap)
from external_write.write_authorization import (
    EXECUTION_INTENT_ORDINARY, authorize_operation,
)
from external_write.adapter_registry import (
    GRANT_STATUS_NOT_GRANTED, check_scope_grant, get_dispatch,
    resolve_read_only_client, resolve_write_client,
)
from external_write.evidence import LIVE_READ_ONLY_FACADE_OBSERVATION, AdapterEvidence
from external_write.contracts import SourceLineage, get_contract
from external_write.read_facade import build_read_facade, ReadFacadeEligibilityError


# Receipt validation lives with the rest of authorization, in
# `write_authorization.validate_receipt` -- one implementation, binding on the
# ordinary executor below and on any other executor that consumes an
# AuthorizedPlan. It was MOVED there, not copied.


# ---------------------------------------------------------------------------
# Value-validity: parse allowed set from a surface rejection error
# ---------------------------------------------------------------------------

# Patterns that surfaces use to embed an allowed-set in rejection messages.
# Examples:
#   "Invalid value 'X'. Allowed: ('Open', 'In progress', 'Waiting', 'Complete')"
#   "Value 'X' not accepted. Allowed: ('Approved', 'Rejected', 'Pending')"
#   "allowed values are: foo, bar, baz"
_ALLOWED_TUPLE_RE = re.compile(r"Allowed:\s*\(([^)]+)\)")
_ALLOWED_LIST_RE = re.compile(r"[Aa]llowed(?:\s+values)?(?:\s+are)?[:\s]+([^.;]+)")


def _parse_allowed_from_error(message: str) -> Optional[list]:
    """Attempt to parse an allowed-values list from a surface rejection message.

    Returns a list of strings if parsed, or None if the message does not contain
    an identifiable allowed-values set.
    """
    # Try tuple-style: Allowed: ('A', 'B', 'C')
    m = _ALLOWED_TUPLE_RE.search(message)
    if m:
        raw = m.group(1)
        # Split on comma, strip quotes and whitespace.
        items = [s.strip().strip("'\"") for s in raw.split(",")]
        return [i for i in items if i]

    # Try list-style: Allowed: foo, bar, baz
    m = _ALLOWED_LIST_RE.search(message)
    if m:
        raw = m.group(1)
        items = [s.strip().strip("'\"") for s in raw.split(",")]
        return [i for i in items if i]

    return None


# ---------------------------------------------------------------------------
# Registered-adapter action path
# ---------------------------------------------------------------------------

def _verify_applied_units(op: Operation, dispatch: Any, units: list,
                          read_only_client: Any) -> dict:
    """Post-apply, run-time verification (Task 3, A2 run-time — v0.12.0
    Slice 1; closes F-41: `_run_adapter_operation` used to return
    status="written" unconditionally, without ever calling `verify_one` —
    the estate dogfood's "verified" claim came from the substrate's own
    manifest, never a real-surface check, and 118-vs-120 surfaced only
    because the operator counted by hand).

    For EACH applied unit, this OBSERVES the real external surface through a
    READ-ONLY FACADE (`read_facade.build_read_facade`) built from a
    read-only-scoped client — NEVER the write-capable client `apply_one`
    just used (credential isolation: see `adapter_registry.AdapterDispatch`'s
    `provision_read_only_client` docstring and `read_facade.py`'s module
    docstring) — and evaluates the adapter's OWN captured
    `verify_apply_landed` predicate over what was actually observed. A
    `verified` status is EARNED from that observation; anything the kernel
    could not itself confirm reports the HONEST `applied_not_verified`,
    NEVER `verified`:

      * the op_kind's registered adapter declares no `verify_apply_landed`
        predicate;
      * no read-only client is available (neither self-provisioned via
        `build_read_only_client` nor supplied by the caller via
        `run_operation`'s `read_only_client` argument);
      * the op_kind is ineligible for the read-only-facade model (no
        declared `read_only_scope` / no registered `ReadFacade` subclass);
      * `verify_one` (the adapter's read-only OBSERVER) raises, or does not
        return an observable poststate mapping; or
      * the predicate itself evaluates the observed evidence as NOT landed.

    Returns a dict — recorded into `Result.detail["verification"]` by the
    caller, never consumed here (the RunEnvelope tranche wiring that
    CONSUMES this is Task 4, out of this task's scope):
    {"per_unit": {unit_id: {"status": "verified"|"applied_not_verified",
    "reason": <str, present only when not verified>}}, "verified_count": N,
    "applied_not_verified_count": M} — a legible, reconciled aggregate count
    per EffectUnit (the apply/verify granularity the adapter itself chose in
    `plan()`; a surface quirk like Gmail thread-vs-message grouping is the
    adapter's own poststate shape to reconcile before returning it from
    `verify_one`, not something this generic kernel function assumes).
    """
    per_unit: Dict[str, dict] = {}

    if dispatch.verify_apply_landed is None:
        reason = (
            f"operation kind {op.op_kind!r} has a registered adapter but "
            "declares no verify_apply_landed evidence predicate -- a "
            "'verified' claim cannot be earned without one"
        )
        for unit in units:
            per_unit[unit.unit_id] = {"status": "applied_not_verified", "reason": reason}
        return {"per_unit": per_unit, "verified_count": 0,
                "applied_not_verified_count": len(units)}

    facade = None
    facade_error: Optional[str] = None
    # Resolve the read-only client — self-provisioned by the adapter if it
    # defines build_read_only_client, else the caller-supplied fallback.
    # Fail-SAFE: the apply loop already ran; a provisioning failure here must
    # NEVER propagate (it would turn a successful write into an uncaught
    # exception), so any exception degrades to applied_not_verified, honest.
    # Resolved through `adapter_registry.resolve_read_only_client` -- the ONE
    # implementation of the provisioner-else-fallback rule, shared with the
    # journaled trial executor so a trial cannot read through a differently
    # resolved client than production does. The try/except stays HERE, not in
    # the helper: this path must degrade to `applied_not_verified` (the apply
    # already happened), while a trial must refuse to start.
    effective_read_only_client = None
    try:
        effective_read_only_client = resolve_read_only_client(
            dispatch, op, fallback=read_only_client)
    except Exception as exc:
        facade_error = (
            f"could not obtain a read-only client for {op.op_kind!r} "
            f"(build_read_only_client raised): {exc!r}"
        )

    if facade_error is not None:
        pass
    elif effective_read_only_client is None:
        facade_error = (
            f"no read-only client is available for {op.op_kind!r} -- the "
            "adapter did not self-provision one (build_read_only_client) and "
            "the caller did not supply run_operation's read_only_client "
            "argument -- the real surface cannot be queried"
        )
    else:
        try:
            facade = build_read_facade(op.op_kind, effective_read_only_client)
        except ReadFacadeEligibilityError as exc:
            facade_error = (
                f"operation kind {op.op_kind!r} is not eligible for the "
                f"read-only-facade credential-isolation model: {exc}"
            )
        except Exception as exc:
            facade_error = (
                f"could not build a read-only facade for {op.op_kind!r}: {exc!r}"
            )

    verified_count = 0
    unverified_count = 0
    for unit in units:
        if facade is None:
            per_unit[unit.unit_id] = {"status": "applied_not_verified", "reason": facade_error}
            unverified_count += 1
            continue

        try:
            poststate = dispatch.verify_one(dispatch.instance, facade, unit)
        except Exception as exc:
            per_unit[unit.unit_id] = {
                "status": "applied_not_verified",
                "reason": f"verify_one raised while observing the real surface: {exc!r}",
            }
            unverified_count += 1
            continue

        if not isinstance(poststate, dict):
            per_unit[unit.unit_id] = {
                "status": "applied_not_verified",
                "reason": "verify_one did not return an observable poststate mapping",
            }
            unverified_count += 1
            continue

        evidence = AdapterEvidence(
            op_kind=op.op_kind,
            unit_id=unit.unit_id,
            poststate=poststate,
            prestate=None,
            source_lineage=SourceLineage(
                pre_write_sources=(),
                # The ONE spelling of this token (`evidence.py`) -- the trial
                # protocol's own observations declare the same source, and two
                # spellings of a shared lineage name drift.
                post_write_sources=(LIVE_READ_ONLY_FACADE_OBSERVATION,),
                forbidden_verification_inputs=(),
            ),
        )
        try:
            landed = bool(dispatch.verify_apply_landed(dispatch.instance, evidence))
        except Exception as exc:
            per_unit[unit.unit_id] = {
                "status": "applied_not_verified",
                "reason": f"verify_apply_landed raised evaluating observed evidence: {exc!r}",
            }
            unverified_count += 1
            continue

        if landed:
            per_unit[unit.unit_id] = {"status": "verified"}
            verified_count += 1
        else:
            per_unit[unit.unit_id] = {
                "status": "applied_not_verified",
                "reason": (
                    "observed evidence from the read-only facade does not "
                    "confirm the apply landed"
                ),
            }
            unverified_count += 1

    return {
        "per_unit": per_unit,
        "verified_count": verified_count,
        "applied_not_verified_count": unverified_count,
    }


def _run_adapter_operation(op: Operation, raw_client: Any, dispatch: Any,
                           descriptor_set: Any, gate_audit: Optional[dict],
                           units: list, read_only_client: Any = None,
                           capability_id: Optional[str] = None) -> Result:
    """Cap-check, then apply — the registered-adapter counterpart to the
    field-write Steps 2-4 in run_operation.

    THE ORDERING GUARANTEE: `units` is `dispatch.plan(dispatch.instance,
    op.params)`'s result, already computed ONCE by run_operation (Step 0
    hoists that pure planning call above the gate to compute the window's
    `n_units`; see run_operation's docstring). It is counted and compared
    against the blast-radius cap BEFORE `dispatch.apply_one` is called even
    once. A plan whose unit count exceeds the cap is refused in full — zero
    units are applied, not "cap-many, then stop." This function does NOT call
    plan() again — it is contractually pure (no writes, no reads — see the
    Adapter protocol docstring), so a second call would be safe but wasteful;
    the caller already has the one true planned list and passes it straight
    through.

    Captured dispatch, not the mutable instance (a defense-in-depth
    fix): `dispatch` is an `adapter_registry.
    AdapterDispatch` — `plan`/`apply_one`/`undo_one`/`verify_one` (and
    `provision_write_client`, if the class defines `build_write_client`) were
    captured OFF `type(adapter)` at `register_adapter` time, not read off the
    instance here. Every call below therefore goes through the CLASS's
    function object, with `dispatch.instance` passed explicitly as `self` —
    reassigning `dispatch.instance.apply_one` (or `.build_write_client`) as an
    ordinary instance attribute, however a capability obtained a reference to
    that instance, cannot change what this function calls: `dispatch.apply_one`
    is a plain reference to the function that lived on the class at
    registration time, immune to any later instance-level shadowing. See
    `adapter_registry.AdapterDispatch`'s docstring for the full threat model
    this closes.

    Credential isolation (the keystone): the write-capable raw
    client is resolved INTERNALLY, here, keyed by the registered adapter's
    CAPTURED provisioner — NOT from any caller-supplied argument and NOT by
    re-reading `instance.build_write_client` (which a capability could have
    reassigned). If the adapter self-provisions its own write client (its
    class defines `build_write_client(self, op) -> raw_write_client`, as the
    emitted ADAPTER_PROFILE-zone adapters do), THIS function — the adapter
    EXECUTION path, reached only once dispatch is already committed — calls
    the captured `dispatch.provision_write_client(dispatch.instance, op)` to
    obtain it, and uses it immediately for `dispatch.apply_one`, never storing
    it or handing it back out. Capability/proposal-side code can no longer
    even NAME a credential provider, let alone pass one in (enforced
    deterministically by scan.py's credential_provider_reference rule, not by
    a comment convention).

    Backward compatibility: an adapter whose class does NOT self-provision (no
    `build_write_client` method — e.g. the Gmail reference adapter, or any
    adapter whose write client is handed in by its trusted caller) has
    `dispatch.provision_write_client is None`, so this falls back to
    `raw_client` (run_operation's `client` argument) used as-is — the
    unchanged, original behavior. The six seeded field op_kinds have no
    registered adapter at all and never reach this path (see
    adapter_registry.py's scope note; test_external_write_replay_conformance.py
    carries their byte-identical guarantee).

    Run-time verification (Task 3, A2 run-time — v0.12.0 Slice 1; closes
    F-41): AFTER the apply loop below, `_verify_applied_units` observes the
    REAL surface for every applied unit through a READ-ONLY facade — built
    from the adapter's self-provisioned read-only client
    (`dispatch.provision_read_only_client`) if present, else from
    `read_only_client` (this function's own new parameter, mirroring
    `raw_client`'s write-side caller-supplied fallback) — and records an
    honest per-unit `verified`/`applied_not_verified` status into
    `Result.detail["verification"]`. This NEVER uses `effective_raw_client`
    (the write-capable client resolved above) for the read: the two
    resolutions are entirely independent, exactly like write-side credential
    isolation is independent of any caller-supplied argument.
    """
    # The per-capability cap override is selected by the RUNNING capability's identity —
    # the SAME join, in the same one place, that the gate's authorization lookups use. A
    # cap and an authorization resolved against different capabilities would be two
    # implementations of one classification decision. With no identity supplied nothing
    # per-capability can be selected and the contract's own default stands; it is never
    # derived from `op.surface`.
    cap = resolve_effective_cap(op, descriptor_set, capability_id=capability_id)
    if cap is not None and len(units) > cap:
        return Result(
            status="refused",
            detail={
                "reason": (
                    f"operation refused: planned {len(units)} effect unit(s) exceeds "
                    f"the blast-radius cap of {cap} for op_kind {op.op_kind!r} — "
                    "refused before any write was attempted."
                ),
                "planned_units": len(units),
                "blast_radius_cap": cap,
            },
        )

    # Resolved through `adapter_registry.resolve_write_client` — the ONE
    # implementation of the provisioner-else-fallback precedence, reading the
    # provisioner CAPTURED off the class at registration time and never
    # re-reading the (possibly reassigned) instance. The journaled trial
    # executor resolves its write client through the SAME function, so a trial
    # writes through exactly the credential path production writes through.
    effective_raw_client = resolve_write_client(dispatch, op, fallback=raw_client)

    for unit in units:
        dispatch.apply_one(dispatch.instance, effective_raw_client, unit)

    # Run-time verification (Task 3, A2 run-time — v0.12.0 Slice 1; closes
    # F-41): NEVER uses `effective_raw_client` above — see this function's
    # docstring and `_verify_applied_units`'s own docstring for the
    # credential-isolation rationale.
    verification = _verify_applied_units(op, dispatch, units, read_only_client)

    detail: dict = dict(gate_audit) if gate_audit else {}
    detail["units_applied"] = len(units)
    detail["verification"] = verification
    return Result(status="written", detail=detail)


# ---------------------------------------------------------------------------
# Core dispatch
# ---------------------------------------------------------------------------

def planned_unit_count(op: Operation) -> Optional[int]:
    """The number of effect units ``op`` plans to apply — the SAME pure ``plan()``
    hoist run_operation performs at its Step -1 (``plan()`` is contractually pure,
    so this touches no surface). Returns 1 for the legacy field-write path (no
    registered adapter), the planned ``len(units)`` for a registered adapter, or
    None if ``plan()`` fails / returns a non-list (in which case the caller lets
    run_operation produce the clean fail-safe refusal).

    Exists so run_envelope's aggregate-ceiling reservation (a bound it must apply
    BEFORE the write) can size itself WITHOUT run_envelope importing the adapter
    registry — the registry reference stays inside this (registry-adjacent) module,
    which the ADAPTER_PROFILE scanner already exempts. Mirrors run_operation's own
    plan hoist exactly, so the count it returns matches what run_operation will use."""
    ids = planned_unit_ids(op)
    return None if ids is None else len(ids)


def planned_unit_ids(op: Operation) -> Optional[List[str]]:
    """The STABLE identity (``EffectUnit.unit_id``) of each effect unit ``op``
    plans to apply — the apply-by-id primitive (Task 5, A1 — v0.12.0 Slice 1,
    design §4; closes F-40). Mirrors ``planned_unit_count``'s pure ``plan()``
    hoist exactly (same dispatch resolution, same purity assumption, same
    fail-safe-None-on-failure contract), but returns the actual ids rather
    than just a count, so a caller (``run_envelope.run_enveloped_operation``)
    can check them for membership in a FROZEN reviewed set — never a live
    re-query — without planning a second time.

    Returns:
      * ``[op.object_id]`` for the legacy field-write path (no registered
        adapter) when ``object_id`` is a non-empty string — the implied
        single unit of that path's one field write. ``None`` if
        ``object_id`` is not a usable string (mirrors the None-on-failure
        contract; the caller lets ``run_operation`` produce the clean
        fail-safe refusal downstream).
      * The planned ``[unit.unit_id for unit in units]`` for a registered
        adapter's ``plan()`` result.
      * ``None`` if ``plan()`` raises, returns a non-list, or any planned
        entry is not an ``EffectUnit``-shaped object exposing ``unit_id``.

    ``unit_id`` is whatever STABLE VENDOR IDENTITY the adapter's own
    ``plan()`` chose to assign (e.g. a Gmail message id, a spreadsheet row's
    own key) — this function does not interpret or normalize it, it only
    reads it. A ``plan()`` that (incorrectly) derived ``unit_id`` from list
    POSITION rather than a real identity is an adapter-authoring bug this
    function cannot detect; the apply-by-id guard it feeds is only as sound
    as the identity the adapter actually assigns (see adapters_gmail.py's
    ``message_id``-keyed units and the field-op exemplar test fixtures for
    the row-identity-not-row-number convention this relies on)."""
    dispatch = get_dispatch(op.op_kind)
    if dispatch is None:
        return [op.object_id] if isinstance(op.object_id, str) and op.object_id else None
    try:
        planned = dispatch.plan(dispatch.instance, op.params)
    except Exception:
        return None
    if not isinstance(planned, list):
        return None
    try:
        return [unit.unit_id for unit in planned]
    except AttributeError:
        return None


def run_operation(op: Operation, receipt: Any, client: Any,
                  postwrite_verification: Any = None, *,
                  target: Optional[str] = None,
                  descriptor_set: Any = None,
                  cap_ledger: Optional[InvocationLedger] = None,
                  clock: Any = None,
                  read_only_client: Any = None,
                  capability_id: Optional[str] = None,
                  bound_surface: Optional[str] = None,
                  run_ceiling: Optional[int] = None) -> Result:
    """Run a named external-write operation with receipt validation and fail-fast
    value-validity enforcement.

    Parameters
    ----------
    op:      The Operation to execute.
    receipt: A dict conforming to the receipt contract (see operations.py).
             Must contain approved_operation_digest + expires_at.
    client:  A surface client stub or real client.  Must implement:
               client.write(object_id, field, value) -> None  (raises ValueError on bad value)
               client.read(object_id, field) -> Any
    read_only_client: (keyword-only, Task 3 — A2 run-time, v0.12.0 Slice 1) a
             READ-ONLY-scoped client for the registered-adapter path's
             post-apply run-time verification (`_verify_applied_units`) —
             the read-side mirror of `client`: used ONLY as a fallback when
             the op_kind's registered adapter does NOT self-provision one
             (no `build_read_only_client` on its class); ignored entirely by
             the legacy field-write path and by any op_kind with no
             registered adapter. Absent/None (the default) means run-time
             verification cannot query the real surface: every applied unit
             is reported `applied_not_verified` (honest fail-safe), never
             `verified` — this is NEVER the same object as `client`/the
             resolved write-capable client (credential isolation; see
             `adapter_registry.AdapterDispatch.provision_read_only_client`
             and `read_facade.py`).
    target:  (keyword-only) the machine-readable target signal for a gated (high-risk)
             op: LIVE_TARGET ('live') or a declared test target ('copy'/'bounded_sample'/
             'dry_run'/'native_undo'). An op on the copy-surface convention is an implicit copy
             target. A declared test target is honored ONLY when the op targets a recognized
             test/copy surface (is_test_surface); a test-target claim on a live surface is
             refused (I1). For a gated op an ABSENT target fails safe to refuse. Ignored for the
             ungated seeded status ops (read_only_local / reversible_external): the gate is a
             no-op for them and their behavior is byte-identical to the ungated path.
    descriptor_set: the accepted-descriptor set (contracts.py's descriptor-registry shape). None => loaded fail-safe
             from disk (absent => nothing accepted => live refused).
    cap_ledger: the InvocationLedger enforcing the deterministic blast-radius cap on
             live irreversible ops. Absent on a live irreversible op => fail-safe refuse.
             The SAME ledger's window is bounded in UNITS across its lifetime (not
             invocation count) — see n_units below.
    clock:   a no-arg callable returning a UTC datetime; every date this code writes
             comes from it. Defaults to the system clock; injected only for deterministic tests.
    capability_id: (keyword-only) the identity of the capability that is RUNNING. It is the
             ONLY thing that selects the descriptor entry this operation is authorized
             against (the gate's accepted/declared lookups) and the ONLY thing that selects
             the per-capability blast-radius cap override applied on the registered-adapter
             path below. It is NEVER derived from `op`: `op.surface` names the external PLACE
             a write lands, several capabilities may legitimately write to one place, and it
             is a plain caller-supplied string — selecting a capability's descriptor by it
             lets one capability's acceptance, and one capability's cap, cover another's
             operation. Trusted callers hold it already: `run_envelope.run_enveloped_operation`
             passes the DISK-RELOADED run envelope's `capability_id`, and
             `standing_automation.run_standing_automation` passes its `canonical_id` (the same
             value that module already trusts to revoke a stale acceptance).
             Optional in the SIGNATURE. What its ABSENCE means differs between the two
             consumers, and they do not give the same guarantee — so both are stated:

               * AUTHORIZATION — the gate's accepted/declared descriptor lookups, reached
                 only for a live or live-bounded target. Absence REFUSES, at the point a
                 descriptor would be selected, before either lookup runs. Not optional in
                 effect here, and no fallback arm: no entry is selected without an identity
                 and nothing is derived from the operation.
               * THE BLAST-RADIUS CAP — `resolve_effective_cap`, reached from
                 `_run_adapter_operation` for ANY op_kind that has a registered adapter,
                 GATED OR NOT, at every target except `dry_run` (which returns before
                 dispatch). Absence does NOT refuse here. It selects no per-capability
                 override, so the contract's own default stands — which may be LOOSER than a
                 descriptor entry would have made it. That is deliberate, not an oversight: a
                 cap is not an authorization decision, and refusing there is not expressible
                 without raising out of a function whose contract is to return a Result.
                 So an UNGATED op_kind with a registered adapter DOES read this parameter,
                 and omitting it widens that operation's cap to the contract default. It can
                 never permit something the gate would have refused — the gate has already
                 run — but "absence refuses" is NOT true of this consumer.

             Measured, so the list is not a guess: the paths that read it at all are an
             op_kind with a registered adapter at any non-`dry_run` target (cap), and a
             live/live-bounded target (authorization). An isolated `copy` with a registered
             adapter DOES reach the cap resolution. The paths that read it NOWHERE are
             `dry_run`, and any op_kind with no registered adapter that is not live or
             live-bounded — which is why the parameter is optional rather than required.

    bound_surface: (keyword-only) the surface the capability that is RUNNING itself
             DECLARES. Threaded straight into the gate, which requires `op.surface` to
             equal it for any operation reaching the live-enforcement funnel — the one
             place the blast-radius ledger key, built from `op.surface`, is consumed. A
             capability free to vary that string is free to reserve against a fresh key
             whose consumed count is zero, i.e. free of the cap. Like `capability_id` it
             is NEVER derived from `op`; unlike `capability_id` it has exactly one
             consumer, so its absence has exactly one meaning: the funnel refuses, and
             nothing earlier does. Trusted callers read it off the running capability's
             own module -- `run_envelope.run_enveloped_operation` from the module the
             DISK-reloaded envelope's `capability_id` names. It is optional in the
             SIGNATURE so that `dry_run`, an isolated `copy` and every ungated op_kind
             are untouched by a value they never consult.

    n_units / plan-once: when op.op_kind has a
             registered adapter AND target is not 'dry_run', the authorization step this
             function delegates to (write_authorization.authorize_operation — which owns
             Steps -1/0/1 and is the ONE implementation of them; see the comment at the top of
             the body) resolves the CAPTURED
             dispatch (adapter_registry.get_dispatch — see AdapterDispatch's docstring for why
             this is captured off the class rather than the mutable instance) and
             calls `dispatch.plan(dispatch.instance, op.params)` ONCE, before Step 0's gate —
             plan() is contractually PURE
             (no reads/writes; see the Adapter protocol docstring), so hoisting it above the gate
             does not touch the surface and does not weaken "the gate refuses before any write."
             The resulting `len(units)` is passed into evaluate_write_gate as n_units, so the
             shared InvocationLedger's aggregate window is consumed in UNITS, not in one slot per
             invocation regardless of fan-out (the fan-out gap this closes — see write_gate.py's
             _enforce_live_funnel). The SAME already-planned `units` list — read off the
             returned AuthorizedPlan, never re-planned here — is then passed
             straight into _run_adapter_operation, which does NOT call plan() again (avoiding a
             redundant, if harmless, second pure call). An op_kind with no registered adapter
             plans nothing and uses n_units=1, exactly like the legacy field-write path.
             `dry_run` is exempted from the hoist entirely (plan-hoist totality):
             dry_run never consumes the aggregate window (it short-circuits at Step 1.5, before
             Step 1.75's adapter dispatch, and never applies a unit), so it needs no `n_units`
             and no planned `units` — n_units stays at the default of 1 (unused for this path)
             and _planned_units stays None. Planning for dry_run would be wasted work and, worse,
             a crash risk: plan() is pure but NOT total — the seeded Gmail adapters index
             directly into params (e.g. `m["message_id"]`) and raise KeyError on malformed
             input, which is exactly the shape a dry_run preview of a would-be-refused op can
             have. For the non-dry_run registered-adapter path, the hoisted plan() call is also
             guarded: any exception it raises is caught and turned into a clean refused Result
             (never propagated), so a malformed-params op is a fail-safe refusal everywhere,
             never an uncaught exception breaking run_operation's "always returns a Result"
             contract.

    Credential isolation: run_operation takes NO caller-supplied
             write-credential provider. When op.op_kind has a registered adapter whose CLASS
             self-provisions its own write client, the write-capable raw client is resolved
             INTERNALLY inside the adapter execution path (see _run_adapter_operation:
             `dispatch.provision_write_client(dispatch.instance, op)` — the CAPTURED class
             method, immune to an instance-level `build_write_client` reassignment), keyed by
             the registered adapter — never by a caller of run_operation and never exposed to
             capability/proposal-side code. An adapter whose class does not self-provision falls
             back to `client` as the raw write client (unchanged, backward-compatible). The
             legacy field-write path uses `client` directly.

    Returns
    -------
    Result with status in {'written', 'needs_operator_choice', 'refused'}.
    """

    # Steps -1 / 0 / 1 — plan ONCE, run the deterministic pre-write gate, validate
    # the receipt — are AUTHORIZATION, and they now live in the ONE place that
    # implements it: `write_authorization.authorize_operation`. They were MOVED
    # there, never copied. The reason is a journaled TRIAL (a real, bounded live
    # `apply -> verify -> undo -> verify-restored`): it cannot call THIS function,
    # because this function enters the apply loop in `_run_adapter_operation`
    # immediately and the adapter layer writes nothing to disk, so a partial
    # application would leave real mutations with no record of them anywhere. A
    # trial therefore needs the same authorization — and a second implementation
    # of it, however faithful on the day it was written, is two paths that must
    # agree.
    #
    # Nothing about this path's behaviour moved with it. That module still plans
    # once AHEAD of the gate (plan() is contractually PURE, so the hoist touches
    # no surface — and that purity is load-bearing, an adapter-author invariant
    # verified by review of the trusted adapter module, NOT machine-enforced by
    # scan.py, whose ADAPTER_PROFILE modules are exempt from every check; see
    # scan.py's "Bounds NOT covered" section); it still exempts `dry_run` from
    # planning entirely (dry_run consumes no window, short-circuits at Step 1.5
    # below before Step 1.75's dispatch, and planning malformed params is a crash
    # risk because plan() is pure but NOT total); it still converts a plan()
    # failure into a clean refused Result rather than propagating it, preserving
    # the "always returns a Result" contract; and it still validates the receipt
    # AFTER the gate and before anything touches the surface, with the same
    # refusal text in every case.
    #
    # The gate call is unchanged and is the SAME call a trial makes. A trial
    # reaches the shared live-enforcement funnel through the gate's own existing
    # live-bounded branch; its only relaxation is the one that branch already
    # grants every caller (acceptance not required pre-acceptance, a DECLARATION
    # still is). GATED OPERATIONS ONLY: `evaluate_write_gate` permits an ungated
    # op BEFORE target resolution, the cap and the ledger, so for the five of
    # ten shipped `op_kind`s whose contract is `reversible_external` without
    # `requires_accepted_phase` the live-bounded branch is never reached and a
    # trial of one enforces no limit at all. See write_authorization.py's
    # docstring.
    authorization = authorize_operation(
        op, receipt, intent=EXECUTION_INTENT_ORDINARY, target=target,
        descriptor_set=descriptor_set, cap_ledger=cap_ledger, clock=clock,
        capability_id=capability_id, bound_surface=bound_surface,
        run_ceiling=run_ceiling)
    if not authorization.authorized:
        return authorization.refusal
    authorized = authorization.plan
    # Read straight off the authorized plan — never re-resolved and never
    # re-planned here. A second `get_dispatch` / `plan()` call could return
    # something the gate never saw.
    dispatch = authorized.dispatch
    _planned_units: Optional[list] = (
        None if authorized.units is None else list(authorized.units))
    _gate_audit = authorized.gate_audit

    # Step 1.5: dry_run no-mutation guarantee. The gate (Step 0) permits `dry_run`
    # UNCONDITIONALLY precisely because THIS adapter guarantees it never reaches
    # client.write (the sole external-write site, below) — nor the client.read read-back,
    # nor post-write verification. A dry_run is a preview of whether the REAL write would
    # be permitted: the gate and receipt validation above still run in full, in order, so
    # a dry_run of a would-be-refused op still reports refused (fail-safe overriding).
    # Once both pass, report the write that WOULD happen without ever performing it.
    # Reuses status="written" (see the adapters and write_gate test modules, which
    # already assert status=="written" for dry_run) with an unambiguous dry_run=True
    # detail marker — no consumer of Result.status distinguishes a real write from this.
    if target == DRY_RUN_TARGET:
        detail: dict = {"dry_run": True, "simulated_value": op.new_value}
        return Result(status="written", detail=detail)

    # Step 1.75: registered-adapter action path. When op.op_kind has a
    # registered Adapter (adapter_registry.py), dispatch to it INSTEAD of the
    # field-write path below: plan the effect units, refuse before any write if the
    # planned count exceeds the blast-radius cap (a single Operation
    # carrying many targets can no longer slip past the cap by counting as one
    # invocation), then apply each unit in turn. An op_kind with NO registered
    # adapter falls straight through to the unchanged field-write path. A prior
    # evaluation considered migrating the six seeded field op_kinds onto this registry and
    # decided against it (see adapter_registry.py's module docstring for the
    # full reasoning) — they stay on this fallback path indefinitely; the
    # backward-compatibility guarantee is proven by
    # test_external_write_replay_conformance.py instead.
    #
    # `dispatch` and `_planned_units` were already resolved/planned once above (Step -1),
    # ahead of the gate, so the cap-check + apply step here reuses that SAME planned list
    # rather than calling plan() a second time.
    if dispatch is not None:
        return _run_adapter_operation(op, client, dispatch, descriptor_set, _gate_audit,
                                      _planned_units, read_only_client,
                                      capability_id=capability_id)

    # Step 2: attempt write via the surface's validating path.
    try:
        client.write(op.object_id, op.field, op.new_value)
    except ValueError as exc:
        # Surface rejected the value.  Parse the allowed set from the error.
        allowed = _parse_allowed_from_error(str(exc))
        return Result(
            status="needs_operator_choice",
            detail={
                "reason": str(exc),
                "allowed": allowed,
            },
        )

    # Step 3: read-back verification.
    written_value = client.read(op.object_id, op.field)
    if written_value != op.new_value:
        # Read-back mismatch — treat as a soft failure; caller must re-verify.
        return Result(
            status="refused",
            detail={
                "reason": "read-back verification failed",
                "written": op.new_value,
                "read_back": written_value,
            },
        )

    # Step 4: optional post-write verification (Clause A — Authority).
    # When a caller supplies a postwrite-verification-v1 record, the success claim
    # is bounded by the record's mode and rejected on declared-dependency overlap.
    # Back-compat: no record -> the read-back-confirmed write is reported as before.
    # The gate's audit record (e.g. the clock-stamped irreversibility acknowledgement) is
    # merged into the success detail; it is None for the ungated status ops, so their written
    # Result stays byte-identical (detail=None) to the ungated path.
    if postwrite_verification is None:
        return Result(status="written",
                      detail=dict(_gate_audit) if _gate_audit else None)

    vresult = validate_postwrite_verification(op, postwrite_verification)
    if not vresult.ok:
        return Result(status="refused", detail={"reason": vresult.reason})

    detail: dict = {
        "verification": {
            "claim_strength": vresult.claim_strength.value,
            "verifier_id": postwrite_verification["verifier_id"],
        }
    }
    if _gate_audit:
        detail.update(_gate_audit)
    return Result(status="written", detail=detail)


# ---------------------------------------------------------------------------
# Offline scope-preflight (Task 11, B3 / F-52,F-47 — v0.13.0 Slice 2)
# ---------------------------------------------------------------------------

def scope_preflight(op_kind: str, token_info: Mapping[str, Any]) -> str:
    """The join this package's division of concerns calls for: resolve
    `op_kind`'s DECLARED read-only scope from its registered contract
    (`contracts.get_contract`), then delegate the offline grant-check itself
    to `adapter_registry.check_scope_grant` — mirroring exactly how
    `run_operation` above is the one place that already joins
    `adapter_registry` + `contracts` for op_kind resolution (`adapter_registry.py`'s
    own module docstring: "that join happens in adapters.py").

    Returns one of adapter_registry.GRANT_STATUS_GRANTED /
    GRANT_STATUS_NOT_GRANTED / GRANT_STATUS_NA. GRANT_STATUS_NA covers a
    non-scope auth type (an op_kind whose contract declares no
    `read_only_scope` — e.g. the seeded field ops, an API-key/basic/cookie
    surface) exactly as it covers an unregistered op_kind or one whose
    adapter defines no `grant_preflight` — there is nothing to compare in
    either case, never a false failure.

    This is OFFLINE and SAFE: it never touches the real vendor surface
    itself (no read, no write) — `token_info` must already have been
    obtained by the caller (e.g. the credential-setup skill's documented
    tokeninfo-endpoint validation command; see this module's own `__main__`
    CLI below), exactly like `run_operation`'s `client`/`read_only_client`
    are always caller-supplied, never constructed here.
    """
    contract = get_contract(op_kind)
    declared_scope = contract.read_only_scope if contract is not None else None
    return check_scope_grant(op_kind, declared_scope, token_info)


# Recognizable auth/setup-failure vocabulary (Task 11, B3 / F-52,F-47):
# deliberately narrow and vendor-agnostic. Two tiers, so a bare numeric HTTP
# status in unrelated text (a record count, a dollar amount) is NEVER enough
# on its own to misclassify a non-auth bug as an auth problem:
#   * _AUTH_FAILURE_TOKENS — unambiguous OAuth2/RFC-6749 error codes and
#     credential/permission phrases specific enough to match on their own.
#   * an auth-status code (401/403) is only treated as auth when it CO-OCCURS
#     with an auth-context word (unauthorized/forbidden/scope/token/...); the
#     status code alone is not sufficient.
# Kept as plain lowercased substring / small-regex checks (not a vendor
# exception-class import) so this stays stdlib-only and applies to ANY
# exception shape, not just one SDK's.
_AUTH_FAILURE_TOKENS = (
    "unauthorized_client", "invalid_grant", "invalid_token", "invalid_client",
    "insufficient_scope", "insufficient_permission", "insufficient authentication",
    "access_denied", "permission_denied", "permissiondenied", "authenticationerror",
    "not authorized", "invalid credentials", "invalid authentication",
    "expired token", "token has expired", "token has been expired",
)
_AUTH_STATUS_RE = re.compile(r"\b(?:401|403)\b")
_AUTH_CONTEXT_RE = re.compile(
    r"unauthorized|forbidden|auth|scope|permission|credential|token|"
    r"sign[- ]?in|log[- ]?in")


def describe_auth_failure(exc: BaseException) -> Optional[str]:
    """Classify `exc` as an auth/setup-shaped failure and, if so, return ONE
    plain-language, resumable, operator-facing line for it — NEVER a
    traceback, NEVER an internal label (op_kind, scope name, risk_class,
    exception class) leaked into the text. Returns None for anything that
    does NOT look auth-shaped (a caller must re-raise in that case — this
    function deliberately does not widen into a generic catch-all; see the
    callers below for why only the recognized auth shape is ever swallowed).

    Two-tier match (see the vocabulary comment above): an unambiguous auth
    token matches on its own; a bare HTTP 401/403 status matches ONLY
    alongside an auth-context word, so an unrelated exception that merely
    happens to mention the number 401/403 is NOT reclassified as an auth
    failure (which would otherwise silently swallow a genuine bug behind a
    "check your credentials" message — the opposite of the targeted intent).

    Ground truth (F-52/F-47): the live dogfood incident this task closes was
    exactly this — a raw, ~10-frame Python traceback from an
    `unauthorized_client` scope failure, surfaced directly to a non-technical
    operator mid live-trial, with no plain-language landing point and no
    resumable next step. This function is that landing point.
    """
    text = f"{type(exc).__name__}: {exc}".lower()
    is_auth = any(token in text for token in _AUTH_FAILURE_TOKENS)
    if not is_auth and _AUTH_STATUS_RE.search(text) and _AUTH_CONTEXT_RE.search(text):
        is_auth = True
    if not is_auth:
        return None
    return (
        "This step needs a credential or permission that isn't working right "
        "now — a sign-in or access problem, not an error in your data. "
        "Nothing was changed. Run the Credential Setup skill to check and fix "
        "it (it will tell you exactly what's missing), then come back and "
        "try this step again."
    )


if __name__ == "__main__":  # pragma: no cover
    import json as _json
    import sys as _sys

    # Turnkey-CLI fix (mirrors operator_acceptance.py's own __main__ import of
    # this SAME module, Task 7 / F-37): a freshly-invoked process has not yet
    # imported any adapter module, so `get_dispatch(op_kind)` would resolve
    # None for e.g. "gmail.message.trash" even though its contract IS
    # registered -- silently reporting GRANT_STATUS_NA instead of the real
    # granted/not_granted answer. Importing `registered_adapters` fires every
    # shipped (and capability-added) adapter module's module-scope
    # registration before this CLI resolves anything. Deliberately done HERE
    # (inside __main__), not at this module's top level: `adapters.py` is
    # imported as a LIBRARY by most of this package (standing_automation.py,
    # run_envelope.py, ...) and must not eagerly register every adapter as a
    # side effect of that import -- only this standalone CLI invocation needs it.
    import external_write.registered_adapters  # noqa: E402,F401

    _args = _sys.argv[1:]
    _usage = (
        "Usage: adapters.py --op-kind <op_kind> --token-info-json <json>\n"
        "Offline, safe check: does the given OAuth token-introspection "
        "response already grant this op_kind's declared read-only scope? "
        "Prints one of: granted | not_granted | n/a.\n"
        "Exit codes: 0 = granted or n/a (nothing to fix); 1 = not_granted "
        "(scope missing); 2 = usage error / malformed input."
    )
    _opts: Dict[str, Optional[str]] = {"--op-kind": None, "--token-info-json": None}
    _i = 0
    while _i < len(_args):
        _a = _args[_i]
        if _a in _opts:
            if _i + 1 >= len(_args):
                print(_usage, file=_sys.stderr)
                _sys.exit(2)
            _opts[_a] = _args[_i + 1]
            _i += 2
        else:
            print(f"unknown argument {_a!r}\n{_usage}", file=_sys.stderr)
            _sys.exit(2)
    for _req in ("--op-kind", "--token-info-json"):
        if _opts[_req] is None:
            print(f"missing required {_req}\n{_usage}", file=_sys.stderr)
            _sys.exit(2)

    try:
        _token_info = _json.loads(_opts["--token-info-json"])
    except _json.JSONDecodeError as _exc:
        print(
            "Could not read the token info you provided — it was not valid "
            f"JSON ({_exc}). Nothing was checked.",
            file=_sys.stderr,
        )
        _sys.exit(2)

    _status = scope_preflight(_opts["--op-kind"], _token_info)
    print(_status)
    _sys.exit(1 if _status == GRANT_STATUS_NOT_GRANTED else 0)
