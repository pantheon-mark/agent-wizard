"""Authorization, split from execution — the ONE place an external write is
authorized, and the single carrier both executors consume.

------------------------------------------------------------------------------
Why this module exists
------------------------------------------------------------------------------
`adapters.run_operation` used to do two jobs in one function body: it planned the
effect units, ran the deterministic pre-write gate, validated the receipt, and
then — in the very same call — applied those units. That is fine for the ordinary
write path, which applies and returns. It is NOT fine for a journaled TRIAL
(`apply -> verify -> undo -> verify-restored` against a real, bounded live
target), which must write a per-unit journal entry to disk BEFORE each mutation
so that a crash part-way through leaves something on disk able to drive recovery.

A trial therefore cannot simply call `run_operation`: that call enters the bare
apply loop immediately (`adapters._run_adapter_operation`), and the adapter layer
writes nothing to disk at all — so a partial application would leave real
mutations behind with no record of them anywhere.

The fix is NOT a second copy of the authorization logic. Two authorization paths
that must agree is the failure mode this package has paid for more than once. The
fix is to split the ONE authorization implementation out of execution:

    plan -> preflight -> authorize through the EXISTING live-bounded funnel
         -> AuthorizedPlan -> ordinary executor OR journaled trial executor

Both executors consume the SAME `AuthorizedPlan`. `run_operation` is the ordinary
executor's entry point and is now a CALLER of `authorize_operation` — so there is
exactly one implementation of "may this write proceed", and it is exercised on
every production write in the system, not only on the trial path.

------------------------------------------------------------------------------
What is, and is not, relaxed for a trial
------------------------------------------------------------------------------
Nothing here relaxes any enforcement, and there is deliberately NO "trial mode"
flag that could. A trial is authorized through `write_gate.evaluate_write_gate`'s
EXISTING live-bounded branch, which runs the SAME shared live-enforcement funnel
as an accepted live write: the recovery floor, the mandatory blast-radius cap, the
invocation ledger, and the irreversibility audit. No cap is re-implemented here.
No second ledger exists. Nothing is counted twice and nothing is counted less.

GATED OPERATIONS ONLY. `evaluate_write_gate` permits an ungated op BEFORE target
resolution, the cap and the ledger, so for the five of ten shipped `op_kind`s
whose contract is `reversible_external` without `requires_accepted_phase` the
live-bounded branch is never reached and a trial of one enforces no limit at all.
That qualifier is load-bearing, not pedantic: the five are the seeded status
writes built by `contracts._status_contract` (`add_note`, `complete_tasks`,
`set_priority`, `set_status`, `update_due_date`), `reversible_external` is also
what an unset `risk_class` resolves to on a hand-written contract, and a
`blast_radius_cap` declared on such a contract is silently inert -- it reads
identically to an enforced one in the source. The operator-facing changelog
states the same bound in plain language; these two surfaces must agree, and the
bound is stated here rather than widened because widening it is engine work at a
write-authorizing surface.

The ONE relaxation is the one that branch already grants — and it grants it to
every caller, not specially to a trial: `accepted: true` is not required, because
a DECLARED capability whose `declared_test_target` exactly matches the requested
target suffices before acceptance. Acceptance is precisely what a trial exists to
earn. A DECLARATION is still mandatory, and so is everything else.

The trial intent additionally NARROWS what is permitted, in two ways:

  * The target the gate will actually act on must be exactly `TRIAL_TARGET`.
    Every other value is refused, each for its own reason: `dry_run` performs no
    write at all, so a restoration proof derived from it would be evidence of
    nothing; `copy` lands on a separated surface, which cannot produce evidence
    about the operator's live record; an affirmative live target requires the
    very acceptance a trial exists to earn; `bounded_sample` is the OTHER
    live-bounded target and is refused for a reason of its own, given at
    `TRIAL_TARGET`'s own definition below; and an absent signal is refused, as it
    is everywhere else.
    The check is made against the target the GATE resolves
    (`write_gate.resolve_effective_target`), never the requested string — an
    operation on the copy-surface convention resolves to `copy` no matter what
    its caller asked for, and would take the gate's isolated branch (no cap, no
    ledger) while a naive check on the request string still believed a
    live-bounded funnel had run.

  * The trial-eligibility preflight (`trial_eligibility.check_trial_eligibility`)
    must return an ELIGIBLE verdict for exactly the planned units.

And the CONVERSE holds too, which is a separate rule and was missing until it
was written: `TRIAL_TARGET` belongs to the trial protocol, so no OTHER intent
may resolve to it. Until that rule existed the implication ran one way only —
a trial could not name another target, but an ordinary write could name the
trial's, and be granted the live-bounded branch's one relaxation (acceptance not
required where a matching DECLARATION exists) while carrying no eligibility
verdict, no recovery capsules, no attempt identity, no write-ahead journal and
no obligation to undo anything. The target was a LABEL any caller could apply.
It is now a protocol with obligations attached, which is also what makes the
sanctioned trial distinguishable from an ordinary live write at all.

Read that at the ceiling and no higher: this narrows authorization-BY-LABEL. It
is not a sandbox, and it does not make the trial protocol's obligations
enforceable against code that never asks for authorization. See the DISCLOSED
BOUND below.

------------------------------------------------------------------------------
The preflight is UNAVOIDABLE — precisely what makes it so
------------------------------------------------------------------------------
A gate that exists and is not on the enforced path is worth nothing. Four
structural facts, not one convention, put the preflight on the path:

  1. `AuthorizedPlan` is the ONLY carrier of authorization in this package. A
     trial executor is handed one; it has no other source of the units to apply,
     the dispatch to apply them through, or the audit to record.

  2. Every ORDINARY route to an `AuthorizedPlan` runs this module's private
     construction token check — not just `AuthorizedPlan(...)`. "Ordinary" is
     doing real work in that sentence and is not a hedge: see the DISCLOSED
     BOUND below for why a list of routes cannot be complete, and what these
     guards therefore are.
       * a direct construction without the token raises;
       * the token is an `InitVar`, so it is NOT retained as a field — it cannot
         be read back off a plan you were legitimately handed, and
         `dataclasses.replace` cannot carry it forward, so `replace` raises
         (this is the route that made an earlier version of this docstring
         false: while the token was an ordinary field, `replace` inherited it and
         could swap the units, the dispatch, the target, or escalate an ordinary
         plan to a trial plan, all while holding no token);
       * `__copy__` / `__deepcopy__` / `__reduce__` / `__replace__` all raise, so
         copying, deep-copying, pickling and (on interpreters that have it) the
         `copy.replace` protocol cannot yield a carrier that skipped
         `__post_init__`. An authorization is not a portable document: reviving
         one in another process, at another time, with the registry in another
         state, is not something the gate ever authorized.
       * SUBCLASSING raises, via `__init_subclass__`. This is the worst-behaved
         of the ordinary routes: a subclass that OVERRIDES `__post_init__` never
         runs the token check at all, so its instances carry NONE of the
         invariants below while still satisfying
         `isinstance(plan, AuthorizedPlan)` in every consumer — and the token is
         never named, so a guard watching the token cannot see it. It is refused
         at class-creation time rather than instance-creation time, so the
         refusal cannot depend on what the subclass happens to override.

  3. A trial-intent plan re-validates its own preconditions in
     `__post_init__`, so the invariants are re-established at CONSUMPTION time,
     not merely at the moment they were computed: the carried verdict must be a real
     `trial_eligibility.TrialEligibility`, eligible, with no refusals, for THIS
     operation kind; the plan's units must be byte-equal to the units that
     verdict blessed (a check-then-swap cannot substitute a different plan after
     the blessing); the resolved target must be the trial target; a dispatch must
     exist AND be the one the registry currently holds for this operation kind
     (`dispatch is None` alone was not enough — a plan carrying a DIFFERENT
     adapter's dispatch would apply the blessed units through someone else's
     `apply_one`); and the recovery capsules must be a mapping. An ordinary plan
     is forbidden from carrying a trial verdict at all.

  4. `authorize_operation` calls the preflight UNCONDITIONALLY on the trial
     branch — there is no flag, no argument and no early exit that skips it —
     and it calls it BEFORE the live-enforcement funnel, so an ineligible
     operation never consumes a blast-radius slot it was never entitled to.

------------------------------------------------------------------------------
DISCLOSED BOUND — what the guards above are, and what they are not
------------------------------------------------------------------------------
The ceiling is unchanged: build-time enforcement plus operator-as-approver. It is
NOT a runtime sandbox and not an operating-system-level control.

Read the construction guards accordingly. They are a BUILD-TIME ANTI-DRIFT
control: they stop a capability, or a future author of this package, from
ACCIDENTALLY bringing a carrier into existence or mutating one outside the
sanctioned path — an ordinary construction, an ordinary `replace`, an ordinary
copy / deepcopy / pickle revival, an ordinary subclass. They are NOT a runtime
integrity guarantee about the object, and they are not designed to defend against
a determined, adversarial use of Python's own reflection machinery from inside the
same process. In-process reflection defeats any of them by construction:
allocating an instance through the base object-construction machinery so no
initializer runs at all, reassigning fields by calling the built-in
attribute-setting machinery directly instead of using ordinary
attribute-assignment syntax, or removing a guard from the class at run time.

Those three are ILLUSTRATIVE, NOT EXHAUSTIVE, and that distinction is the whole
point of this section. This bound has now been stated three times and was wrong
twice: first it omitted a route (subclassing), then it asserted a closed COUNT of
remaining routes, which a plain allocate-then-assign forgery falsifies. No list of
in-process reflection paths can be complete, so this states the CEILING instead
and stops enumerating. Do not replace it with a count again.

This is the same framing, and the same honesty, that `scan.py`'s own
enforcement-ceiling section states for the sibling AST bypass scanner: a
deterministic check at build time, backed by a person approving the result, rather
than a runtime or operating-system-level sandbox — with the reflection paths it
cannot close disclosed plainly rather than left as silent gaps. The realistic
failure being guarded against is the one this codebase has actually shipped: a
mechanism drifting off the enforced path — a second construction site added in
good faith, a consumer specializing the carrier for convenience, a `replace` that
quietly escalates an ordinary plan to a trial plan. Not an author setting out to
forge an authorization. Such an author is equally free to hand-build an
eligible-looking verdict (nothing can check a verdict's provenance — it is an
ordinary frozen record), mis-implement `undo_one`, or edit this module.

What IS structurally true is narrower, and it is what the design rests on: no path
through this package's own production code, and no ordinary construction,
reconstruction, copy, revival or specialization of a plan a consumer was handed,
yields a trial authorization without the preflight having returned an eligible
verdict for exactly the units that will be applied. Two AST assertions over this
package's own source (`_modules_constructing` / `_modules_subclassing` in
`test_external_write_write_authorization.py`) keep the first half of that honest
as the package grows.

------------------------------------------------------------------------------
What this module does NOT do
------------------------------------------------------------------------------
  * It performs no external write and no external read. It plans (a
    contractually PURE adapter call), consults the gate, validates the receipt,
    and returns a value.
  * It never takes, resolves, constructs or returns a write-capable client.
    Credential isolation is unchanged: the write-capable client is still
    resolved inside the adapter EXECUTION path, keyed by the registered
    adapter's own captured provisioner, and this authorization surface cannot
    even name one.
  * It writes nothing to disk ITSELF. Stated precisely, because a looser claim
    would be false: the gate it calls consumes the blast-radius ledger, and when
    the caller supplies a PERSISTENT ledger that consumption is a real disk
    write — unchanged from before this split, and it is the ledger's own file,
    reached through the shared funnel, never anything this module writes. The
    write-ahead journal a trial needs is a separate concern with its own module;
    this one hands it an authorized plan.
  * It does not execute anything. Both executors live elsewhere: the ordinary
    one is `adapters.run_operation`'s tail, and a journaled trial executor is a
    separate module that consumes the same `AuthorizedPlan`.

Zone: SEALED_KERNEL (enumerated in `zones.py`). It reads sibling kernel
submodules (`adapter_registry`, `operations`, `trial_eligibility`, `write_gate`)
as ordinary internal kernel wiring, imports no vendor SDK, constructs no
credential, and performs no vendor mutation.

Stdlib only — no third-party dependencies.
"""

from collections.abc import Mapping
from dataclasses import InitVar, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from uuid import uuid4

from external_write import trial_eligibility
from external_write.adapter_registry import get_dispatch
from external_write.operations import Operation, Result
# `proof_hash` and `run_envelope` are imported at MODULE SCOPE deliberately, and
# it was verified rather than assumed that neither closes an import cycle back to
# this module: measured over TOP-LEVEL import statements only, neither reaches
# this module by any path, against non-empty controls in the same run (`adapters`
# and `trial_journal` both do reach it). An earlier graph that counted
# function-local imports too reported a cycle for `run_envelope` -- that route is
# a deferred import inside a function and does not exist at package load.
#
# The three names taken from them are the package's ONE derivation of each
# digest. The window identity built below must come from the same functions the
# trial's own proof artifact and the sanctioned run path already use: a second
# implementation of a digest is two things that can drift apart.
from external_write.proof_hash import (
    ProofHashError, compute_contract_hash, compute_implementation_hash,
)
from external_write.run_envelope import compute_reviewed_set_digest
from external_write.write_gate import (
    DEFAULT_LEDGER_DIR, DRY_RUN_TARGET, LIVE_BOUNDED_TEST_TARGETS, TRIAL_TARGET,
    InvocationLedger, LedgerScope, PersistentInvocationLedger,
    evaluate_write_gate, resolve_effective_target,
)


# ---------------------------------------------------------------------------
# Execution intent. Two values, both explicit — never a boolean "is_trial" flag
# and never an absent-means-trial default. An unrecognized value REFUSES rather
# than falling through to either branch.
# ---------------------------------------------------------------------------
EXECUTION_INTENT_ORDINARY = "ordinary"
EXECUTION_INTENT_TRIAL = "trial"
EXECUTION_INTENTS: Tuple[str, ...] = (EXECUTION_INTENT_ORDINARY,
                                      EXECUTION_INTENT_TRIAL)

# The machine-readable name this module stamps into its own refusal details, in
# the convention `write_gate` already established with "write_gate_v1".
AUTHORIZATION_GATE_NAME = "write_authorization_v1"

# Typed conditions for the three refusals this layer owns over the trial's
# blast-radius counter store. Named constants rather than sentences, for the
# reason every other refusal in this package carries one: a caller must not have
# to parse prose to learn which check refused.
CONDITION_TRIAL_LEDGER_INJECTED = "trial_counter_store_injected"
CONDITION_TRIAL_CAPABILITY_ID_ABSENT = "trial_capability_identity_absent"
CONDITION_TRIAL_WINDOW_IDENTITY_UNDERIVABLE = "trial_window_identity_underivable"
# The typed hold policy's refusal. One condition, not one per cause: the causes are
# named in the sentence, and a caller deciding what to do next needs only to know that
# something on record forbids the trial.
CONDITION_TRIAL_HOLD_FORBIDS = "trial_forbidden_by_recorded_hold"

# `TRIAL_TARGET` — the ONE target a trial may run against — is deliberately narrower
# than the gate's `LIVE_BOUNDED_TEST_TARGETS`, which this does NOT redefine.
#
# The VALUE is defined once, in `write_gate` (imported above, never re-spelled here):
# the gate now has to know it too, because a capability may declare that it may be
# trialled as an ADDITIVE second declaration, and the gate honours that declaration
# for this target only. The reasoning for the narrowing lives here, with the module
# that enforces it.
#
# Why one and not both. The two live-bounded targets are not interchangeable:
# the gate's own branch distinguishes them as perform-then-revert
# (`native_undo`) versus a bounded live sample (`bounded_sample`), and only the
# first describes what a trial does. A trial ALWAYS reverts — that is the whole
# point of `apply -> verify -> undo -> verify-restored`. So permitting
# `bounded_sample` would mean a capability whose operator-DECLARED test target
# says "a bounded sample, which persists" instead undergoes a reverting trial:
# the system doing something other than what the declaration describes. That is
# the declaration-fidelity failure this safety machinery exists to prevent, so
# it is refused here rather than shipped inside the mechanism meant to close it.
#
# Fail-closed and deliberately narrow: `bounded_sample` remains perfectly legal
# for its own, non-trial purpose (an ordinary write against a bounded-sample
# declaration is unaffected — only the TRIAL intent is narrowed). Widening this
# later is a one-line, reviewable change; an over-wide enforcement vocabulary
# shipped silently is not.
#
# AND THE CONVERSE, which is a separate rule and was missing: the target belongs
# to the trial PROTOCOL, so the trial intent is the only intent that may resolve
# to it. See step (3) of `authorize_operation`. Until that converse existed, the
# rule above ran in one direction only — a trial could not name another target,
# but any ORDINARY caller could name THIS one and collect the live-bounded
# branch's relaxation (acceptance not required, a declaration suffices) while
# carrying no eligibility verdict, no recovery capsules, no write-ahead journal
# and no obligation to undo the write. The target was a LABEL rather than a
# protocol. The converse is deliberately scoped to this ONE target and NOT to the
# gate's live-bounded branch, for the same reason the narrowing above is: the two
# live-bounded targets are not one abstraction.


def _mint_attempt_id() -> str:
    """Mint the identity of ONE trial attempt. The single minting implementation
    in this package: nothing else invents one, and no caller may supply one.

    A caller-supplied identity is a REPLAYER-supplied identity. Before this
    existed, an authorized plan carried no identity of its own and the durable
    record that spends it took a caller-chosen name, so one plan could back two
    write-ahead journals — two real bounded live writes bought with one
    blast-radius reservation.

    Shaped to be usable as a filename stem, because the durable record that
    spends the attempt is named for it. This function does not VALIDATE that
    property: `trial_journal._validated_trial_id`, which owns the path, does —
    one question, one owner, checked where the path is actually built.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"trial-{stamp}-{uuid4().hex[:12]}"


class AuthorizationRequiredError(Exception):
    """Raised when something attempts to bring an `AuthorizedPlan` into
    existence other than by being authorized.

    Deliberately an EXCEPTION, not a refusal Result: a refusal is the answer to
    a legitimate request ("may this write proceed?"), whereas this is a caller
    that has bypassed the question entirely. It must not be catchable as an
    ordinary "no" and must never be mistakable for one.
    """


# The private construction token. `AuthorizedPlan.__post_init__` requires
# identity against THIS object, so a plan cannot be constructed by anything that
# does not hold it — and it is passed at exactly one place (see
# `authorize_operation`). A plain sentinel object, in the same idiom
# `trial_eligibility._NO_BAD_KEY` uses: nothing about it is guessable or
# reconstructible, because identity is the whole check.
#
# It is declared on the carrier as an `InitVar`, which is load-bearing in two
# ways beyond documentation: the token is NOT retained as a field, so it cannot
# be read back off a plan a consumer was legitimately handed; and
# `dataclasses.replace` therefore cannot carry it forward, so a `replace` call
# reaches `__post_init__` with the default `None` and is refused. Both matter
# because a trial executor IS handed a plan.
_ISSUED_BY_AUTHORIZE = object()


@dataclass(frozen=True)
class AuthorizedPlan:
    """One authorized operation, ready to execute — the single thing both the
    ordinary executor and a journaled trial executor consume.

    Fields
    ------
    op:          the `Operation` that was authorized.
    intent:      `EXECUTION_INTENT_ORDINARY` or `EXECUTION_INTENT_TRIAL`.
    target:      the target signal as REQUESTED by the caller (may be None).
    resolved_target:
                 the target the gate actually acted on
                 (`write_gate.resolve_effective_target`) — this, never `target`,
                 is what the trial invariant is checked against.
    dispatch:    the FROZEN `adapter_registry.AdapterDispatch` for this op_kind,
                 or None for the legacy field-write path (no registered
                 adapter). Carried so an executor uses the same captured record
                 authorization resolved, never a fresh lookup that could have
                 changed underneath it — and validated below to BE the record the
                 registry currently holds for this operation kind, so a plan
                 cannot carry a different adapter's dispatch.
    units:       the planned effect units, as a tuple — or None for the legacy
                 field-write path and for a dry_run (which never plans).
    gate_audit:  the gate's audit dict to merge into a successful result (e.g.
                 the clock-stamped irreversibility acknowledgement); None when
                 the gate wrote no audit record.
    trial_verdict:
                 the `trial_eligibility.TrialEligibility` this plan rests on —
                 present IFF `intent` is the trial intent, and forbidden
                 otherwise.
    recovery_capsules:
                 the per-unit recovery capsules the preflight checked, carried
                 through to whatever writes the journal. Present for the trial
                 intent; None otherwise.
    attempt_id:  the KERNEL-MINTED identity of this trial attempt — present IFF
                 `intent` is the trial intent, and forbidden otherwise. It is
                 not a caller input at any layer (see `_mint_attempt_id`), and
                 it is what the write-ahead journal is NAMED for, so spending an
                 authorization is recorded on durable state rather than in
                 memory: a second attempt to open a journal for the same plan
                 lands on the record the first one wrote and is refused there.
                 The WITNESS a plan can carry before the write is therefore an
                 UNSPENT attempt, not a completed protocol — completion cannot
                 be proven in advance, and a journal HANDLE would only prove a
                 journal was opened, never that apply/verify/undo/verify-restored
                 will run.
    issued_by:   an `InitVar`, NOT a retained field: it must be this module's
                 private construction token, and because it is not kept it can
                 neither be read back off a plan nor carried forward by
                 `dataclasses.replace`. See the module docstring's "The preflight
                 is UNAVOIDABLE" section.

    Every invariant below is re-validated HERE rather than only at the moment
    authorization computed it, so an ordinarily-constructed plan re-establishes
    them at consumption time. See the module docstring's DISCLOSED BOUND for what
    that does and does not amount to -- these are build-time anti-drift checks,
    not a runtime integrity guarantee about the object.
    """

    op: Operation
    intent: str
    target: Optional[str]
    resolved_target: Optional[str]
    dispatch: Any
    units: Optional[Tuple[Any, ...]]
    gate_audit: Optional[Dict[str, Any]]
    trial_verdict: Any = None
    recovery_capsules: Any = None
    attempt_id: Optional[str] = None
    # The window identity this authorization's counter store is filed under --
    # the SAME `LedgerScope` object, not a copy of its parts. Carried so the
    # write-ahead journal can state it without deriving anything: two
    # representations, one constructor. `None` for the ordinary intent, which
    # constructs no store.
    ledger_scope: Any = None
    issued_by: InitVar[Any] = None

    def __post_init__(self, issued_by: Any) -> None:
        if issued_by is not _ISSUED_BY_AUTHORIZE:
            raise AuthorizationRequiredError(
                "an AuthorizedPlan can only be produced by "
                "write_authorization.authorize_operation -- it is the single "
                "authorization implementation, and a hand-built plan would be "
                "an external write that nothing authorized")
        if self.intent not in EXECUTION_INTENTS:
            raise AuthorizationRequiredError(
                f"unrecognized execution intent {self.intent!r}; must be one of "
                f"{list(EXECUTION_INTENTS)}")

        # The carried dispatch must BE the record the registry holds for this
        # operation kind. Checking only `is None` (as an earlier version did) let
        # a plan carry a DIFFERENT adapter's dispatch, so the preflight-blessed
        # units would be applied through someone else's `apply_one`. Identity
        # against the registry is the same resolution both the preflight and
        # `authorize_operation` performed, so a legitimately-issued plan always
        # passes; a plan whose op_kind was re-registered since it was authorized
        # correctly stops being valid, which is the fail-closed direction. The
        # legacy field-write path has no adapter, so both sides are None and this
        # is satisfied by agreement rather than by exemption.
        if self.dispatch is not get_dispatch(self.op.op_kind):
            raise AuthorizationRequiredError(
                "this plan's adapter dispatch is not the one currently "
                f"registered for operation kind {self.op.op_kind!r} -- a plan "
                "may not carry another adapter's dispatch, and a plan whose "
                "adapter was re-registered after it was authorized is no longer "
                "the plan that was authorized")

        if self.intent != EXECUTION_INTENT_TRIAL:
            if self.trial_verdict is not None:
                raise AuthorizationRequiredError(
                    "an ordinary-intent AuthorizedPlan must not carry a trial "
                    "eligibility verdict: the trial invariants below are not "
                    "checked for it, so carrying one would let a consumer read "
                    "a trial authorization off a plan that never earned one")
            if self.attempt_id is not None:
                raise AuthorizationRequiredError(
                    "an ordinary-intent AuthorizedPlan must not carry a trial "
                    "attempt identity: the identity is what the write-ahead "
                    "journal is named for, and a plan that never went through "
                    "the preflight has no attempt to spend")
            return

        verdict = self.trial_verdict
        if not isinstance(verdict, trial_eligibility.TrialEligibility):
            raise AuthorizationRequiredError(
                "a trial-intent AuthorizedPlan requires the trial-eligibility "
                "preflight's own verdict record; got "
                f"{type(verdict).__name__}")
        if verdict.eligible is not True or verdict.refusals != ():
            raise AuthorizationRequiredError(
                "a trial-intent AuthorizedPlan requires an ELIGIBLE preflight "
                f"verdict; this one refused on {list(verdict.failed_clauses)}")
        if verdict.op_kind != self.op.op_kind:
            raise AuthorizationRequiredError(
                "the preflight verdict is for operation kind "
                f"{verdict.op_kind!r}, but this plan would execute "
                f"{self.op.op_kind!r} -- a verdict earned by one operation kind "
                "never authorizes another")
        if self.dispatch is None:
            raise AuthorizationRequiredError(
                f"operation kind {self.op.op_kind!r} has no registered adapter, "
                "so there is no undo_one to reverse a trial with")
        if self.resolved_target != TRIAL_TARGET:
            raise AuthorizationRequiredError(
                f"a trial resolves to target {self.resolved_target!r}, but a "
                f"trial may only run against {TRIAL_TARGET!r} -- see that "
                "constant's own definition for why the other live-bounded target "
                "is not interchangeable with it")
        if not self.units or tuple(self.units) != tuple(verdict.units):
            raise AuthorizationRequiredError(
                "a trial-intent AuthorizedPlan must carry EXACTLY the units the "
                "preflight blessed; these differ, so the plan about to execute "
                "is not the plan that was checked")
        if not isinstance(self.recovery_capsules, Mapping):
            raise AuthorizationRequiredError(
                "a trial-intent AuthorizedPlan must carry the per-unit recovery "
                "capsules the preflight checked, as a mapping of unit_id -> "
                f"capsule; got {type(self.recovery_capsules).__name__}")
        # `bool` is excluded explicitly: `isinstance(True, str)` is False, but a
        # truthiness test alone would have accepted any non-empty value, and a
        # blank one would name a durable record nothing could tell apart.
        if not (isinstance(self.attempt_id, str) and self.attempt_id.strip()):
            raise AuthorizationRequiredError(
                "a trial-intent AuthorizedPlan must carry the kernel-minted "
                "attempt identity, as a non-blank string; got "
                f"{self.attempt_id!r}. That identity names the write-ahead "
                "journal, which is how spending this authorization is recorded "
                "on disk -- without it the same plan could be spent again")

    # -- Reconstruction is not authorization ---------------------------------
    #
    # A guard that only covers `AuthorizedPlan(...)` is not a construction
    # guard. `copy`, `deepcopy` and `pickle` all rebuild an instance WITHOUT
    # running `__post_init__` at all, so each of them silently produced a
    # carrier that had never been validated; and `copy.replace` (on the
    # interpreters that have it) reconstructs through `__replace__`. Every one
    # of those routes refuses here. The `InitVar` token already closes
    # `dataclasses.replace` on every interpreter — a `replace` call cannot
    # supply the token, so it reaches `__post_init__` with the default and is
    # refused there — and `__replace__` closes the newer protocol explicitly
    # rather than relying on a hook that older interpreters do not call.
    #
    # There is a substantive reason beyond guarding, not just a mechanical one:
    # an authorization is not a portable document. It is a decision about ONE
    # operation, taken against the descriptor set, the ledger and the adapter
    # registry as they were AT THAT MOMENT. Reviving one in another process, at
    # another time, or after the registry moved is not something the gate ever
    # authorized — so a copy is refused rather than quietly honoured.

    def __copy__(self) -> "AuthorizedPlan":
        raise AuthorizationRequiredError(
            "an AuthorizedPlan cannot be copied: a copy would be a second "
            "authorization that no gate issued. Authorize the operation again "
            "if it needs to run again.")

    def __deepcopy__(self, memo: Any) -> "AuthorizedPlan":
        raise AuthorizationRequiredError(
            "an AuthorizedPlan cannot be deep-copied: a copy would be a second "
            "authorization that no gate issued. Authorize the operation again "
            "if it needs to run again.")

    def __replace__(self, /, **changes: Any) -> "AuthorizedPlan":
        # Called by `copy.replace` / `dataclasses.replace` on interpreters that
        # implement the replace protocol. On older ones `dataclasses.replace`
        # goes through `__init__` instead and is refused by the InitVar token.
        raise AuthorizationRequiredError(
            "an AuthorizedPlan cannot be rebuilt with altered fields: that is "
            f"exactly the check-then-swap the carrier exists to prevent (asked "
            f"to change {sorted(changes)}). Authorize the operation you actually "
            "intend to run.")

    def __reduce__(self) -> Any:
        raise AuthorizationRequiredError(
            "an AuthorizedPlan cannot be serialized: an authorization is a "
            "decision about one operation against the descriptor set, ledger and "
            "adapter registry as they were at that moment, and reviving it "
            "elsewhere or later would not be that decision.")

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # SUBCLASSING is an ORDINARY route into existence, alongside a direct call
        # and the reconstruction protocols above, and until this guard existed it
        # was open: `class Forged(AuthorizedPlan): def __post_init__(self,
        # issued_by): return` produces instances that never ran a single check
        # here, hold no token, and still pass `isinstance(plan, AuthorizedPlan)`
        # in every consumer. Nothing watching the token could catch it, because
        # such a subclass never names the token. It is worth closing because it is
        # a shape a future author could reach for in good faith -- not because
        # closing it completes any set of routes; see the module docstring's
        # DISCLOSED BOUND for why no such set can be enumerated.
        #
        # Refused at CLASS-creation time on purpose. Refusing at instance
        # creation would have to reason about what the subclass overrode -- a
        # subclass that merely adds a field still reaches `__post_init__` without
        # a token and is refused there, but one that overrides `__post_init__`
        # never arrives. Removing the route is the fail-closed direction; watching
        # for its symptoms is not.
        #
        # This does not narrow any legitimate use. An adapter, an executor or a
        # journal CONSUMES a plan; none of them has a reason to specialize the
        # carrier, and a consumer that wants to carry extra state alongside an
        # authorization holds the plan as a field rather than inheriting from it.
        raise AuthorizationRequiredError(
            f"AuthorizedPlan cannot be subclassed (attempted by "
            f"{cls.__name__!r}): a subclass that overrides __post_init__ never "
            "runs the construction-token check, so its instances would carry "
            "none of the carrier's invariants while still passing isinstance() "
            "in every consumer of an authorization. Hold a plan as a field "
            "instead of inheriting from it.")


@dataclass(frozen=True)
class Authorization:
    """The outcome of an authorization attempt — the same shape
    `write_gate.GateDecision` uses, for the same reason: the caller either has a
    plan or has a refusal to return, never an ambiguous half state.

    authorized: True iff `plan` is present and the operation may execute.
    plan:       the `AuthorizedPlan`; None when not authorized.
    refusal:    the `Result` to return immediately; None when authorized.
    """

    authorized: bool
    plan: Optional[AuthorizedPlan] = None
    refusal: Optional[Result] = None


def _refuse(reason: str, **extra: Any) -> Authorization:
    detail: Dict[str, Any] = {"reason": reason, "gate": AUTHORIZATION_GATE_NAME}
    detail.update(extra)
    return Authorization(authorized=False,
                         refusal=Result(status="refused", detail=detail))


# ---------------------------------------------------------------------------
# Receipt validation
# ---------------------------------------------------------------------------

def validate_receipt(op: Operation, receipt: Any) -> Optional[str]:
    """Return None if the receipt is valid for this op; return a reason string if not.

    Receipt contract (minimal — the receipt-issuing side must produce conforming receipts):
      {
        "approved_operation_digest": "<sha256-hex>",
        "expires_at": "<ISO-8601 UTC, Z suffix>"
      }

    Lives here, alongside the gate call and the preflight, because validating
    the approval a write rests on IS authorization — and because both executors
    must be bound by exactly one implementation of it.
    """
    if not receipt:
        return "receipt is missing or empty"

    digest = receipt.get("approved_operation_digest")
    if not digest:
        return "receipt is missing approved_operation_digest"

    if digest != op.digest():
        return "receipt digest does not match this operation"

    expires_at_str = receipt.get("expires_at")
    if not expires_at_str:
        return "receipt is missing expires_at"

    try:
        expires_at = datetime.strptime(expires_at_str, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return f"receipt expires_at is not a valid ISO-8601 UTC timestamp: {expires_at_str!r}"

    if datetime.now(timezone.utc) >= expires_at:
        return "receipt has expired"

    return None


# ---------------------------------------------------------------------------
# The single authorization implementation
# ---------------------------------------------------------------------------

def authorize_operation(op: Operation, receipt: Any, *,
                        intent: str = EXECUTION_INTENT_ORDINARY,
                        target: Optional[str] = None,
                        descriptor_set: Any = None,
                        cap_ledger: Optional[InvocationLedger] = None,
                        clock: Any = None,
                        recovery_capsules: Any = None,
                        paused_root: Optional[str] = None,
                        capability_id: Optional[str] = None,
                        bound_surface: Optional[str] = None,
                        run_ceiling: Optional[int] = None,
                        ledger_dir: Optional[str] = None,
                        project_root: Optional[str] = None) -> Authorization:
    """Decide whether `op` may execute, and under what plan. The ONE
    authorization implementation in this package; a second copy of any part of
    it is the defect, not a convenience.

    Order — each step fails safe, and the order is load-bearing:

      1. Validate `intent`. An unrecognized value refuses; it never falls
         through to either branch.
      2. Resolve the registered adapter and PLAN ONCE. `plan()` is contractually
         pure, so planning ahead of the gate touches no surface; the resulting
         unit count is what the gate's unit-aware window is charged. A `dry_run`
         is exempted from planning entirely (it consumes no window and applies
         nothing, and planning malformed params is a crash risk). A `plan()`
         failure becomes a clean refusal, never a propagated exception.
      3. INTENT AND TARGET MUST AGREE, IN BOTH DIRECTIONS, and neither
         direction may consume a blast-radius slot before it is settled:
           * TRIAL INTENT: refuse unless the target the gate will act on is
             exactly `TRIAL_TARGET`, then run the trial-eligibility preflight
             and refuse unless it returns an ELIGIBLE verdict. The plan is then
             bound to the units the verdict blessed, never to a re-derived plan,
             and a kernel-minted attempt identity is issued with it.
           * ANY OTHER INTENT: refuse if the target the gate will act on IS
             `TRIAL_TARGET`. That target is the trial protocol's, and an
             ordinary write wearing it would take the live-bounded branch's
             relaxation while running none of the protocol's obligations.
         Both happen BEFORE step 4, so a refusal here never consumes a
         blast-radius slot.
      4. The deterministic pre-write gate (`write_gate.evaluate_write_gate`) —
         unchanged, and the SAME call for both intents. A trial reaches the
         live-enforcement funnel through the gate's existing live-bounded
         branch; nothing here re-implements the cap, the ledger or the recovery
         floor, and nothing here can relax them.
      5. Receipt validation. Required for both intents: a trial is a real live
         write to a bounded subset, and the one relaxation it gets is the
         gate's own (acceptance not required pre-acceptance), never this one.

    Parameters
    ----------
    op / receipt / target / descriptor_set / cap_ledger / clock:
        exactly as `adapters.run_operation` documents them — this function is
        where those arguments were always consumed. ONE EXCEPTION, and it is a
        contract change rather than a nuance: **under the TRIAL intent a
        supplied `cap_ledger` is REFUSED.** The trial's blast-radius counter
        store is CONSTRUCTED here, from a window identity derived here,
        because a caller that brings its own store can bring one that starts
        from nothing — and a limit that restarts on every invocation is the
        same as no limit. A type check would not hold the property: a
        conforming persistent store pointed at a FRESH DIRECTORY resets the
        count just as completely, so what is required is construction
        authority, not class membership. Refused rather than silently
        ignored — an argument quietly discarded leaves its caller believing it
        controls the window. The ORDINARY intent is unchanged: its store is
        still the caller's, because the gate's own live-target durability
        check already refuses a process-local one there, and a trial never
        reaches that check.
    ledger_dir:
        where the trial's durable counter record is kept. DATA, never
        authority — the same distinction, and the same reason, as
        `paused_root` below: a caller (a test, above all) must be able to
        avoid ambient project state without being handed the count itself.
        `None` — the default and what every production caller passes —
        resolves to the package's own `DEFAULT_LEDGER_DIR`, exactly as the
        sanctioned run path resolves it, so there is one answer to where these
        records live rather than two. Nothing is constructed for the ordinary
        intent, so it is unused there.
    intent:
        `EXECUTION_INTENT_ORDINARY` (the default, and every pre-existing
        behavior) or `EXECUTION_INTENT_TRIAL`.
    recovery_capsules:
        mapping of unit_id -> recovery capsule, required for the trial intent
        and handed to the preflight as-is. The capsule FORMAT belongs to
        whatever writes the journal, not here; the preflight checks presence,
        string mapping keys and a real JSON round trip, and nothing about shape
        (see `trial_eligibility`'s own clause (d) bound). Ignored for the
        ordinary intent.
    paused_root:
        threaded straight into the gate's paused-mechanisms check, and for the
        same reason the gate takes it: a caller (a test, above all) that must
        not depend on ambient project state can pass its own marker directory.
        None — the default and what every production caller passes — means the
        gate uses its own ambient default, unchanged.
    capability_id:
        the identity of the capability that is RUNNING, threaded straight into
        the gate, which uses it — and only it — to select the descriptor entry
        a live or live-bounded write is authorized against. It is never derived
        from `op`: `Operation.surface` names the external PLACE a write lands,
        several capabilities may legitimately share one, and it is a plain
        caller-supplied string, so selecting a descriptor by it lets one
        capability's acceptance cover another capability's operation.
        Optional in the SIGNATURE only — every caller of this function that
        reaches a descriptor lookup must supply it, and the gate REFUSES when
        it is absent at the point a descriptor would be selected. It is not
        optional in effect and there is no fallback arm; the parameter is
        optional so that the paths which permit BEFORE any descriptor is looked
        at (`dry_run`, an isolated `copy`, an ungated op_kind) keep working
        unchanged rather than being blocked for want of a value they never use.
    bound_surface:
        the surface the RUNNING capability itself declares, threaded straight into
        the gate, which requires `op.surface` to equal it for any operation that
        reaches the shared live-enforcement funnel. Permission for a live change of
        this kind, and the per-operation limit that comes with it, were granted to
        this capability for the outside system it DECLARES it works on, so an
        operation free to name any surface is an operation authorized by, and
        counted against, a grant that was never about that system. (This used to
        say the gate's blast-radius ledger key was built from `op.surface`, which
        was why an operation could otherwise start a fresh count. That key is
        deleted — one window, one counter — so the reason is spelled here as the
        gate itself now spells it, and the check is kept on those merits.) Read off the capability's own
        module by the trusted entrypoint, NEVER off the operation — a value the
        operation-building code also supplied would compare equal to itself.
        Optional in the SIGNATURE for the same reason `capability_id` is: absence
        refuses at the funnel and nowhere earlier, so the paths that decide before
        the ledger is reached are untouched.

    Returns an `Authorization`. NEVER raises for a refusable input: a malformed
    intent, an unplannable operation, an ineligible trial, a closed gate and a
    bad receipt all resolve to a refusal `Result`, because a traceback out of an
    authorization step is indistinguishable to its caller from a step that
    failed to run.

    A BROKEN preflight is the deliberate exception to that, and the distinction
    matters: an exception raised BY `check_trial_eligibility` itself is not a
    refusable input, it is the gate failing to run. It is left to propagate
    rather than caught, because catching it is how a gate silently stops gating —
    and a loud failure before anything has been written is strictly safer than a
    refusal an operator might read as an ordinary "no" and try to work around.
    This does not weaken `run_operation`'s "always returns a Result" contract:
    that path uses the ordinary intent, which never reaches the preflight.
    """
    if intent not in EXECUTION_INTENTS:
        return _refuse(
            f"operation refused: unrecognized execution intent {intent!r} -- "
            f"must be one of {list(EXECUTION_INTENTS)}. An unrecognized intent "
            "is never treated as either one; nothing is authorized by default.",
            op_kind=op.op_kind)

    # (2) Resolve the adapter and plan ONCE, ahead of the gate. plan() is
    # contractually PURE (no reads/writes), so this touches no surface; it
    # exists to compute the unit count the gate's window is charged, and — for a
    # trial — the units the preflight evaluates. dry_run never plans (it
    # consumes no window, applies nothing, and planning malformed params is a
    # crash risk); every other path converts a plan() failure into a clean
    # refusal rather than propagating it.
    dispatch = get_dispatch(op.op_kind)
    planned_units: Optional[list] = None
    n_units = 1
    if dispatch is not None and target != DRY_RUN_TARGET:
        try:
            planned_units = dispatch.plan(dispatch.instance, op.params)
            # plan() is contractually a List[EffectUnit], but nothing upstream
            # enforces that at the type level. A non-list (e.g. a string, which
            # is itself len()-able and iterable and would otherwise be misread
            # as a sequence of one-character "units") must become a clean
            # refusal here, not a TypeError later or a silent corruption.
            if not isinstance(planned_units, list):
                raise TypeError(
                    "plan() must return a list of EffectUnit; got "
                    f"{type(planned_units).__name__!r}"
                )
        except Exception as exc:
            return Authorization(
                authorized=False,
                refusal=Result(
                    status="refused",
                    detail={
                        "reason": (
                            "operation refused: could not plan effect units from the "
                            f"operation params for op_kind {op.op_kind!r} — {exc!r}"
                        ),
                    },
                ))
        n_units = len(planned_units)

    # The target the GATE will act on — never the requested string. An operation
    # on the copy-surface convention resolves to 'copy' whatever its caller
    # asked for, and would take the gate's isolated branch (no cap, no ledger):
    # a trial check made on the request string would believe a live-bounded
    # funnel had run when none did. Resolved through the gate's own public
    # accessor so there is one implementation of target resolution, not two.
    resolved = resolve_effective_target(op, target)

    # (3) INTENT AND TARGET MUST AGREE, IN BOTH DIRECTIONS — and unconditionally
    # within each. There is no flag, argument or early exit that reaches step 4
    # with the trial intent and an unchecked plan, and none that reaches it with
    # the trial TARGET and any other intent.
    verdict = None
    attempt_id = None
    trial_ledger_scope = None
    if intent == EXECUTION_INTENT_TRIAL:
        # CONSTRUCTION AUTHORITY over the blast-radius counter store, and the
        # refusal comes FIRST in this branch because it depends on nothing else
        # being right and it consumes nothing.
        #
        # WHY THIS IS NOT A TYPE CHECK. Requiring a disk-backed CLASS would leave
        # the property unheld: a caller can construct a perfectly conforming
        # persistent store against a FRESH DIRECTORY, which resets the count as
        # completely as an in-memory one. So the property required is
        # construction authority, not class membership -- this function builds
        # the store, from an identity it derives itself, below.
        #
        # WHY REFUSE RATHER THAN IGNORE. Silently discarding the argument would
        # leave the caller believing it controls the window when it does not,
        # which is a surface asserting more than its inputs support -- the defect
        # class this whole family is about. A caller may still say WHERE the
        # record lives (`ledger_dir`), for exactly the reason `paused_root`
        # exists; it may never say what the count is.
        #
        # WHY THE TRIAL BRANCH ONLY. The ordinary path is untouched: the gate's
        # own live-target durability check already refuses a process-local store
        # there. A trial never reaches that check, because its effective target
        # is not the live one and the gate cannot tell a journaled trial from a
        # direct call naming the same target -- execution intent is deliberately
        # not a parameter of the gate, and this is the one-layer-up move that
        # keeps it that way.
        if cap_ledger is not None:
            return _refuse(
                "trial refused: this trial supplied its own record of how much "
                "of the capability's limit has been used, and that record has to "
                "be the one the system keeps rather than one the caller brings. "
                "A supplied record can start from nothing -- and a limit that "
                "starts again on every run is the same as having no limit. "
                "Nothing was written. Fix step: run the trial through its own "
                "entrypoint without supplying a usage record; if the record has "
                "to be kept somewhere specific, name the DIRECTORY instead.",
                condition=CONDITION_TRIAL_LEDGER_INJECTED, op_kind=op.op_kind)
        if resolved != TRIAL_TARGET:
            # Refused immediately rather than reported alongside the preflight's
            # own grounds: the target is chosen by the kernel-driven trial
            # protocol, not by an operator, so a wrong one is a caller error to
            # correct rather than an eligibility fact about the operation.
            other_live_bounded = sorted(LIVE_BOUNDED_TEST_TARGETS - {TRIAL_TARGET})
            return _refuse(
                "trial refused: a trial performs a real write to a bounded "
                "subset of the live resource and then REVERTS it, so its target "
                f"must be exactly {TRIAL_TARGET!r}; this operation resolves to "
                f"{resolved!r}. A dry run performs no write, so nothing could be "
                "observed as restored; a copy surface is not the operator's live "
                "record; an affirmative live target requires the acceptance a "
                "trial exists to earn; an absent target never defaults to "
                f"anything; and {other_live_bounded} declares a bounded live "
                "sample that PERSISTS, so running a reverting trial under that "
                "declaration would do something other than what the declaration "
                "describes.",
                op_kind=op.op_kind, requested_target=target,
                resolved_target=resolved, trial_target=TRIAL_TARGET)

        # `capability_id` is REQUIRED here rather than at the gate, and the
        # difference is real: the gate refuses an absent one at the point a
        # descriptor would be selected, which is downstream of everything below.
        # A window identity with a blank part still hashes to a perfectly
        # plausible digest, so it is refused before anything is filed under it --
        # and it is refused BEFORE the hold policy below, because that policy's
        # per-capability half needs a real identity to join on. With a blank one
        # every entry reads as somebody else's and only the project-wide half
        # could fire, which is an arm that establishes less than it appears to.
        if not (isinstance(capability_id, str) and capability_id.strip()):
            return _refuse(
                "trial refused: the trial did not say which capability it is "
                "running for, and the record of how much of that capability's "
                "limit has been used is filed under that name. Nothing was "
                "written. Fix step: run the trial through its own entrypoint, "
                "which supplies the capability's identity from the capability's "
                "own module.",
                condition=CONDITION_TRIAL_CAPABILITY_ID_ABSENT,
                op_kind=op.op_kind)

        # THE TYPED HOLD POLICY, consulted HERE: above the gate, at the layer where
        # `intent` lives and is already validated.
        #
        # PLACEMENT. Not at the gate -- `evaluate_write_gate` takes no `intent`, and
        # adding one is a standing prohibition the design review upheld; a gate-resident
        # rule could only key on the TARGET, which is the exact shape a prior
        # refutation killed. And not in the trial driver either, even though that is
        # today the only production caller carrying this intent: the gate's own comment
        # states the rule against itself -- "'No production caller today' is not a
        # durable safety argument" -- so the check belongs where the intent is, not
        # where the intent currently comes from.
        #
        # ORDER. After the caller-contract refusals above (an injected store, a target
        # this protocol does not own) and BEFORE the eligibility preflight and the
        # gate, so a project-state refusal never arrives dressed as an adapter problem
        # and never consumes a blast-radius slot.
        #
        # THE REFUSAL ANSWER, NEVER THE ADMISSION ANSWER. `refused` asks *is anything
        # on record forbidding a trial here?*; `admitted` asks *is there a lapsed
        # approval to re-earn?*. They are not complements. A brand-new capability
        # seeking its FIRST acceptance has nothing queued, so it is not admitted and is
        # not forbidden -- and keying this on `admitted` would refuse the one trial a
        # new capability cannot become acceptable without. `reason` is relayed, never
        # parsed: the boolean is the decision.
        #
        # LOCAL IMPORT, and it is the package's own idiom for exactly this cycle rather
        # than an evasion. Measured over top-level imports only, `hold_classification`
        # reaches this module through `lifecycle_state -> operator_acceptance ->
        # state_actions -> trial_journal`, so a module-scope import here would close a
        # cycle at package load. Two siblings already break the same kind of cycle the
        # same way (`lifecycle_state`'s deferred `capability_health`; `run_envelope`'s
        # deferred `adapters`). An ImportError here PROPAGATES rather than refusing --
        # a gate that cannot load is not a refusable input, which is the distinction
        # this function's own docstring already draws for the preflight.
        from external_write import hold_classification

        holds = hold_classification.trial_admission(
            project_root if project_root is not None else ".", capability_id)
        if holds.refused:
            return _refuse(
                f"trial refused: {holds.reason}",
                condition=CONDITION_TRIAL_HOLD_FORBIDS, op_kind=op.op_kind,
                hold=holds.hold)

        verdict = trial_eligibility.check_trial_eligibility(
            op.op_kind, planned_units or (), recovery_capsules)
        if not verdict.eligible:
            return _refuse(
                f"trial refused: operation kind {op.op_kind!r} is not eligible "
                "for a trial, so nothing was written and no blast-radius slot "
                f"was consumed.\n{verdict.reason_text()}",
                op_kind=op.op_kind,
                trial_ineligible_clauses=list(verdict.failed_clauses))
        # Bind to the units the preflight blessed, NOT to a re-derived plan: a
        # second plan() call could return something the gate never saw.
        planned_units = list(verdict.units)
        n_units = len(planned_units)
        # The attempt this authorization is good for, minted HERE and by nothing
        # else. It is what the write-ahead journal is named for, so spending
        # this authorization becomes a durable fact rather than an in-memory one.
        attempt_id = _mint_attempt_id()

        # THE WINDOW IDENTITY, DERIVED HERE. Six parts, all of them either
        # kernel-minted or read off a declaration; none of them supplied by the
        # operation.
        #
        # `run_id` carries the ATTEMPT. The window IS this attempt, and the
        # minted value already reads `trial-<stamp>-<hex>`, so the record on disk
        # says on its face that it belongs to a trial rather than to a run --
        # without inventing a prefix convention a reader would then have to
        # parse. Verified before choosing it: nothing joins a ledger record's own
        # `run_id` back to a run envelope for any safety decision, and the health
        # reader names a record's owner from the payload with no run record in
        # hand, which is exactly what makes this record the durable statement of
        # which capability a completed trial ran for.
        #
        # A ProofHashError here is a REFUSAL, not a propagated exception, and the
        # distinction is deliberate. These digests are taken over the operator's
        # own files and registrations, so a missing dependency module or an
        # unregistered verifier is an ordinary project state -- a refusable input
        # -- rather than this gate failing to run. What must never happen is the
        # identity resolving to a blank or partial value, and it cannot: the
        # scope refuses to exist that way and this arm refuses before it is asked
        # to.
        try:
            trial_ledger_scope = LedgerScope(
                run_id=attempt_id,
                capability_id=capability_id,
                op_kind=op.op_kind,
                contract_hash=compute_contract_hash(op.op_kind),
                implementation_hash=compute_implementation_hash(op.op_kind),
                reviewed_set_digest=compute_reviewed_set_digest(
                    [{"unit_id": unit.unit_id} for unit in planned_units]),
            )
        except (ProofHashError, ValueError, TypeError, OSError) as exc:
            return _refuse(
                "trial refused: the system could not build a complete "
                "description of what this trial is allowed to spend against, so "
                "its usage could not be tracked and nothing was written. Fix "
                "step: rebuild this capability, then run the trial again.",
                condition=CONDITION_TRIAL_WINDOW_IDENTITY_UNDERIVABLE,
                op_kind=op.op_kind, cause=repr(exc))

        # ONE constructor, the same one the sanctioned run path uses. `ledger_dir`
        # is resolved exactly as the run path resolves it, so there is one answer
        # to where these records live and not two.
        cap_ledger = PersistentInvocationLedger(
            trial_ledger_scope,
            ledger_dir=ledger_dir if ledger_dir is not None else DEFAULT_LEDGER_DIR)

    elif resolved == TRIAL_TARGET:
        # THE CONVERSE of the check directly above, and it is a different rule
        # rather than the same one restated. Without it the implication ran one
        # way only -- a trial could not name another target, but ANY other
        # intent could name the trial's, and nothing refused it. Such a call
        # collects the gate's live-bounded relaxation (acceptance not required
        # when a matching DECLARATION exists) while carrying no eligibility
        # verdict, no recovery capsules, no attempt identity, no write-ahead
        # journal and no obligation to undo anything -- so the target was a
        # LABEL a caller could apply to an ordinary live write, not a protocol.
        #
        # Refused HERE, before step 4, for the same reason the trial branch
        # refuses before it: a caller naming a target it is not entitled to must
        # not be able to drain the capability's blast-radius window doing it.
        #
        # Scoped to TRIAL_TARGET and NOT to the gate's live-bounded branch. The
        # other member of that branch declares a bounded live sample that
        # PERSISTS; an ordinary write under that declaration does exactly what
        # the declaration describes, and refusing it would break a legitimate
        # path to close this one.
        # TWO THINGS THIS TEXT MAY NOT DO, both learned on it.
        #
        # It may not name a Python symbol. It leaves here inside
        # `Result.detail["reason"]`, which reaches an operator, and the
        # paste-ready trial command has ONE renderer already
        # (`trial_executor.trial_command`) precisely so every surface names the
        # same thing. This module CANNOT call it: `trial_executor` imports this
        # module, so the reverse import closes a cycle. Describing the protocol
        # is what is available here, and the symbol stays in this comment, where
        # only a developer reads it.
        #
        # And it may not offer a repair that does not clear the refusal. An
        # earlier draft said "name the test target the capability actually
        # declares" -- which is CIRCULAR for a capability whose declared target
        # IS this one, a state the registration writer explicitly handles. The
        # alternative is named by value instead, off the gate's own vocabulary
        # rather than a second spelling, with its precondition stated.
        other_live_bounded = sorted(LIVE_BOUNDED_TEST_TARGETS - {TRIAL_TARGET})
        return _refuse(
            f"operation refused: {TRIAL_TARGET!r} is the target of the journaled "
            "trial protocol, not a target an ordinary write may name. It is "
            f"reached only with the {EXECUTION_INTENT_TRIAL!r} execution intent, "
            "which is what carries the eligibility preflight, the per-unit "
            "recovery capsules and the write-ahead journal that make the change "
            f"reversible; this operation carries the {intent!r} intent, so none "
            "of those would run and nothing would be obliged to undo the write. "
            "Fix step: run it as a TRIAL. A trial is a separate, kernel-driven "
            "protocol with its own entrypoint, and that entrypoint is the only "
            "thing that carries the trial intent -- no argument to this path "
            "turns an ordinary write into one. If a trial is NOT what was "
            "wanted, then the bounded live write that PERSISTS rather than "
            f"reverting is {other_live_bounded}, and reaching it requires the "
            "capability to declare THAT target AND to have been approved for "
            "live use -- a write that leaves its change in place is not "
            "something a capability can authorize for itself by declaring it. "
            "Asking for this one instead does not make an ordinary write "
            "reversible.",
            op_kind=op.op_kind, intent=intent, requested_target=target,
            resolved_target=resolved, trial_target=TRIAL_TARGET)

    # (4) The deterministic pre-write gate — the SAME call for both intents. A
    # trial reaches the shared live-enforcement funnel (recovery floor +
    # mandatory blast-radius cap + invocation ledger + irreversibility audit)
    # through the gate's EXISTING live-bounded branch. Nothing here duplicates
    # or weakens any of it.
    #
    # GATED OPERATIONS ONLY. `evaluate_write_gate` permits an ungated op BEFORE
    # target resolution, the cap and the ledger, so for the five of ten shipped
    # `op_kind`s whose contract is `reversible_external` without
    # `requires_accepted_phase` the live-bounded branch is never reached.
    #
    # ~~and a trial of one enforces no limit at all.~~ **THAT HALF IS NO LONGER
    # TRUE and is struck rather than deleted**, because a comment that describes a
    # mechanism after the mechanism changed is a defect this package has shipped
    # before. The gate now decides accounting separately from authority: any
    # operation whose effective target reaches the real outside resource --
    # which every trial target does -- must arrive at a ceiling, and one that
    # reaches the reserve transition with no ceiling of any kind is REFUSED
    # rather than permitted uncounted. So a trial of a reversible op_kind with no
    # declared cap now refuses instead of running unbounded. The first clause
    # above still holds: the live-bounded FUNNEL is still not reached, so no
    # descriptor is selected and no acceptance is required -- only the count is
    # now mandatory. See this module's docstring and the gate's own step 3.
    # `run_ceiling` is a PASS-THROUGH and nothing here reads it. It is the units
    # the operator's approval granted for this run, named by the sanctioned run
    # path off its own disk-authoritative envelope; the gate's one reserve
    # transition checks it against the same counter the capability's per-operation
    # limit is checked against. Threading it rather than resolving it here is
    # deliberate: a second place that decided what a run was granted would be a
    # second answer to one question.
    decision = evaluate_write_gate(
        op, target=target, descriptor_set=descriptor_set,
        cap_ledger=cap_ledger, clock=clock, n_units=n_units,
        paused_root=paused_root, capability_id=capability_id,
        bound_surface=bound_surface, run_ceiling=run_ceiling,
        project_root=project_root)
    if not decision.permitted:
        return Authorization(authorized=False, refusal=decision.refusal)

    # (5) Receipt validation — refuse before anything touches the surface.
    reason = validate_receipt(op, receipt)
    if reason:
        return Authorization(
            authorized=False,
            refusal=Result(status="refused", detail={"reason": reason}))

    return Authorization(
        authorized=True,
        plan=AuthorizedPlan(
            op=op,
            intent=intent,
            target=target,
            resolved_target=resolved,
            dispatch=dispatch,
            units=None if planned_units is None else tuple(planned_units),
            gate_audit=decision.audit,
            trial_verdict=verdict,
            recovery_capsules=(recovery_capsules
                               if intent == EXECUTION_INTENT_TRIAL else None),
            attempt_id=attempt_id,
            ledger_scope=trial_ledger_scope,
            issued_by=_ISSUED_BY_AUTHORIZE,
        ))
