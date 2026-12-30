"""Agent-layer emitter — emits the /agents/ execution tree from a validated EmissionPlan.

Reuses generator._substitute_placeholders (strict {{KEY}}, fail-fast). Stdlib-only,
pip-install-free. Emits to a STAGING directory (never a live operator root), so the
output is hash/diff-testable and a later upgrade step can diff staging against reality.

Realizes the ADR-derived Control-Plane / Data-Plane execution model: one Orchestrator
(control plane) + N specialist agents (data plane) + one QA agent. Per-shape adaptation
is by template selection, not by logic here (markdown-CC shape at v1).

Tier discipline (the model-tier split): agent/orchestrator PROMPTS receive tier NAMES
(`high`/`standard`/`fast`) — they never carry literal model strings; the tier->model
mapping lives in project_instructions.md (emitted by the scaffold layer). Specialist
INVOCATION SCRIPTS receive the RESOLVED model string (programmatic --model selection;
the operator never picks a model).
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from emission_plan import EmissionPlan  # type: ignore
from generator import _substitute_placeholders  # type: ignore
from bundle_templates import (  # type: ignore
    operating_layer_source_version, _bundle_dir, bundle_has_operating_layer,
)


# Template locations (build-repo-relative) — retained for the operator_system_emitter
# prewrite dependency check. EMISSION sources these from the frozen bundle templates/
# tree (single home), via the _bundle_agent_template paths below.
ORCHESTRATOR_TEMPLATE = "wizard/agents/orchestrator_prompt.md"
SPECIALIST_TEMPLATE = "wizard/agents/agent_prompt_template.md"
QA_TEMPLATE = "wizard/agents/qa_agent_prompt.md"
INVOCATION_TEMPLATE = "wizard/scripts/agent_invocation_template.sh"
CRON_TEMPLATE = "wizard/templates/agents/cron_config.md"

# Build-repo-relative home of the external-write lib SOURCE tree — the directory a bundle
# cut copies the files listed in _EXTERNAL_WRITE_LIB_FILES FROM, into
# <bundle>/templates/<_BUNDLE_EXTERNAL_WRITE_LIB_REL>/. Declared here, alongside the other
# build-repo-relative template locations, so that a check comparing a bundle copy against
# its source joins the two halves on declared values instead of a hardcoded directory.
# Distinct from _EXTERNAL_WRITE_LIB_REL below, which is the EMITTED-tree relpath (no
# `wizard/` prefix) — same leaf layout, different role, different value.
EXTERNAL_WRITE_LIB_SOURCE_DIR = "wizard/agents/lib/external_write"

# Bundle-relative subpaths (inside <bundle>/templates/) for the agent-layer templates.
_BUNDLE_ORCHESTRATOR_REL = "agents/orchestrator_prompt.md"
_BUNDLE_SPECIALIST_REL = "agents/agent_prompt_template.md"
_BUNDLE_QA_REL = "agents/qa_agent_prompt.md"
_BUNDLE_INVOCATION_REL = "scripts/agent_invocation_template.sh"
_BUNDLE_CRON_REL = "agents/cron_config.md"

SCRIPT_MODE = 0o755

# The external-write substrate (single home: wizard/agents/lib/external_write/). These files
# are emitted into a system ONLY when its plan has a writes-back (boundary_output) dependency —
# a system that writes back to nothing carries none of this lib (no dead code for non-writing
# systems). Bundle-relative subpaths (inside <bundle>/templates/agents/lib/external_write/);
# the ship target is agents/lib/external_write/ in the emitted tree.
_EXTERNAL_WRITE_LIB_FILES = (
    "operations.py",
    "adapters.py",
    "broker.py",
    "scan.py",
    "verification_modes.py",
    "contracts.py",
    "topology.py",
    "verifiers.py",
    "boundary.py",
    "proof_hash.py",
    "copy_run_proof.py",
    "coverage_gate.py",
    "write_gate.py",
    # B2-T9a: the operator-originated-enhancement flow runtime + build-time machinery. Without
    # these three the flow's substrate ships but the flow itself is dead — a built capability
    # can never be accepted (ceremony), a new capability can never be registered (registration),
    # and the operator can never act on an acceptance (operator_acceptance).
    "acceptance_ceremony.py",
    "capability_registration.py",
    "operator_acceptance.py",
    # T14 (external-write-gate-generalization bundle cut): the five modules added by this
    # slice's generalized Operation/adapter/credential-isolation/zone work. Without these an
    # emitted writes-back system imports operations.py/scan.py/etc. successfully but those
    # modules themselves import adapter_registry/effects_manifest/read_facade/zones (and the
    # Gmail adapter registers itself against adapter_registry+contracts+zones at import time) —
    # omitting them breaks the emitted package at import time, not just at some later call.
    "adapter_registry.py",
    "adapters_gmail.py",
    "effects_manifest.py",
    "read_facade.py",
    "zones.py",
    # R7 (external-write-gate-generalization, CAPABILITY-zone hardening): the CAPABILITY-zone
    # surface split out of the runtime substrate above. capability_api.py is the sanctioned
    # entry point CAPABILITY-zone code must call instead of touching adapter_registry/adapters
    # directly; read_facades_gmail.py is the Gmail read-facade counterpart the scaffold-generated
    # per-capability read facade imports. Omitting either breaks an emitted writes-back system at
    # import time the same way the T14 five above would.
    "capability_api.py",
    "read_facades_gmail.py",
    # v0.12.0 Slice 1 (RunEnvelope trust core): the four modules this slice added under
    # agents/lib/external_write/. evidence.py is HARD-load-bearing — adapters.py, adapters_gmail.py,
    # and copy_run_proof.py all `from external_write.evidence import AdapterEvidence` at module load,
    # so omitting it breaks the emitted package at import time (same failure class as T14/R7 above).
    # run_envelope.py (the run_enveloped_operation orchestrator carrying the persistent ledger +
    # apply-by-id + aggregate ceiling) and consent_narration.py (the machine-generated consent
    # sentence + narration) are the trust core's leaf API surfaces — emitted capability code imports
    # them directly, so nothing inside the lib imports them, but the routing invariant REQUIRES them
    # present or a live multi-unit write has no enveloped path to route through. bounds.py is pulled
    # in by run_envelope.py (two-knob progressive ceiling) and breaks run_envelope's import if absent.
    "evidence.py",
    "run_envelope.py",
    "bounds.py",
    "consent_narration.py",
    # Task 7 (A4 / F-37, v0.13.0 Slice 2): the static adapter-registration import
    # list. operator_acceptance.py hard-imports `external_write.registered_adapters`
    # at module scope (see that module's own docstring) -- omitting it here means a
    # freshly-emitted writes-back system ships operator_acceptance.py WITHOUT the
    # module it imports, dying with a raw ModuleNotFoundError at import time, before
    # the operator's first add-capability ever creates the file. Same failure class
    # as the T14/R7/v0.12.0-S1 entries above.
    "registered_adapters.py",
    # Task 8 (A3 / F-48, v0.13.0 Slice 2): the read-only judgment-path triage tool.
    # Nothing else in the lib imports it at module scope (it is a standalone,
    # read-only primitive an emitted capability's judgment-path skill calls
    # directly), but a writes-back system's operator-facing triage skill needs
    # `external_write.triage` present on disk to import at all -- omit it and that
    # skill's very first invocation dies with ModuleNotFoundError.
    "triage.py",
    # Task 9 (B2 / F-42, v0.13.0 Slice 2): the safe standing-automation entrypoint
    # primitive. Nothing else in the lib imports it at module scope (it is a
    # standalone dispatcher a standing-automation runner script calls directly),
    # but a writes-back system's standing-automation runners (a Gmail filter
    # sweep, a recurring digest, ...) need `external_write.standing_automation`
    # present on disk to import at all -- omit it and the runner's very first
    # invocation dies with ModuleNotFoundError, and the F-42 fail-open defect
    # this primitive closes has nothing to route through.
    "standing_automation.py",
    # Task 4 (F-55 C, v0.13.1): the composite, AST-first capability
    # health-check primitive. Nothing else in the lib imports it at module
    # scope (it is a standalone, read-only probe an agent's session-start
    # orientation -- or an operator's own add-capability consult -- calls
    # directly), but a writes-back system's orientation step needs
    # `external_write.capability_health` present on disk to import at all --
    # omit it and the deterministic "don't invite the operator into a broken
    # capability" check this module backs has nothing to route through.
    "capability_health.py",
    "hold_classification.py",
    # The one authority for what is currently holding a capability back. Enrolled in the same
    # change that adds it: a module the gate imports at module scope and that is not physically
    # copied into an emitted package is an ImportError on the operator's first status read.
    "durable_write.py",
    "hold_ledger.py",
    # The project-scoped lock covering the four stores a lifecycle change touches. Enrolled in
    # the same change that adds it, for exactly the reason the entry above states:
    # `lifecycle_state.py` imports it at MODULE scope, so an emitted package missing this file is
    # a ModuleNotFoundError on the operator's first status read rather than a degraded lock.
    #
    # And the omission would be worse than an import error, which is why it is worth a sentence.
    # This lock is what stops one process acting on capability state another process has already
    # changed underneath it -- a reconcile holding a stale `accepted` snapshot racing a
    # revocation, which destroys the revocation's hold and leaves nothing on disk recording why
    # the capability was ever held. Reproduced in real processes before this was built.
    "lifecycle_lock.py",
    # Task A1/A2/A3 (identity split fix, Phase 3 Cut 1): the capability identity index +
    # resolver. `capability_registration.py` already hard-imports
    # `external_write.capability_identity` at module scope (A2's four-way coherence gate), and
    # Task A3 adds the SAME hard import to `operator_acceptance.py` (canonical-id
    # migration-queue match) and `capability_health.py` (canonical-owning-module health
    # resolution) -- omitting this file here means an emitted writes-back system ships three
    # modules that hard-import a module never physically copied into the package, a
    # ModuleNotFoundError at import time, not a caught omission (see
    # ExternalWriteLibRegistryEnrollmentTests, the same regression class this file's own docstring
    # already documents for registered_adapters.py/triage.py/standing_automation.py).
    "capability_identity.py",
    # Task B1 (materialized-view lifecycle reconciler, Phase 3 Cut 1): the
    # descriptor.accepted-is-SSOT reconciler that makes the pause marker and the
    # pending-migration queue agree with it. It hard-imports both
    # `external_write.capability_identity` and `external_write.operator_acceptance` at module
    # scope (see its own docstring's "Reuse, not duplication" section), so omitting it here
    # would leave a later sanctioned resume/complete tool (B3) with no module to import at
    # all -- a ModuleNotFoundError at import time, not a caught omission (same regression
    # class this file's own docstring already documents for every prior entry above).
    "lifecycle_state.py",
    # Task D1-1 (AWB-authored deterministic capability-invariant battery, Phase 3 Cut 1,
    # D-Layer-1): composes scan.py/write_gate.py/capability_identity.py/contracts.py/
    # acceptance_ceremony.py into five structural checks the next-phase skill's Step 4 runs
    # before a capability reaches Step 5's supervised trial. It hard-imports
    # `external_write.capability_identity`, `external_write.contracts`,
    # `external_write.acceptance_ceremony`, and `external_write.registered_adapters` at module
    # scope (see its own docstring), so omitting it here would leave D1-3's wiring with no
    # module to import at all -- a ModuleNotFoundError at import time, not a caught omission
    # (same regression class this file's own docstring already documents for every prior entry
    # above).
    "capability_invariants.py",
    # Task A3 (hermetic lifecycle tests + probe, Cut 1.1 / F-71): the hermetic
    # paused-mechanisms test-fixture helper a capability's own test imports instead of
    # reading/writing the real project's ambient `.wizard/paused-mechanisms/` directory (the
    # exact F-71 defect -- see that module's own docstring). Nothing else in the lib imports
    # it at module scope (a capability's TEST file is the only intended caller), but omitting
    # it here means an emitted writes-back system's `next-phase.md` rebuild guidance points a
    # capability author at a fixture helper that was never physically shipped -- a
    # ModuleNotFoundError the moment a capability's test actually tries to import it, not a
    # caught omission (same regression class this file's own docstring already documents for
    # every prior entry above).
    "lifecycle_test_fixtures.py",
    # Task C1 (Cut 1.1 Cluster C / F-78): the operator-invocable command
    # manifest -- classifies every operator-invocable command (read_only /
    # read_only_pii / live_write) by role. Nothing else in the lib imports it
    # at module scope (it is a standalone, read-only classification primitive
    # a future PreToolUse hook / settings-allowlist build calls directly, Task
    # C2), but omitting it here means a freshly-emitted writes-back system has
    # no manifest for Task C2's allowlist/hook or Task C3's bulk-verify to
    # read against -- the single-source guarantee those tasks depend on would
    # have nothing to point at.
    "command_manifest.py",
    # Task C3 (Cut 1.1 Cluster C / F-78): the emitted bulk-verify/status
    # command -- reads reconciled totals + per-id recoverability from
    # run_envelope.report_run_recoverability (durable records only) and
    # attempts an honestly-bounded read-only-facade final-state confirmation
    # (capability_api.build_read_facade). Nothing else in the lib imports it
    # at module scope (it is a standalone CLI a real operator invokes
    # directly, at the exact path command_manifest.py's "bulk-verify" entry
    # reserves), but omitting it here means Task C1/C2's settings-allowlist +
    # PreToolUse hook allow a command prefix that was never physically
    # shipped -- a ModuleNotFoundError the first time an operator (or the
    # allowlisted hook) actually runs it, not a caught omission (same
    # regression class this file's own docstring already documents for every
    # prior entry above).
    "bulk_verify.py",
    # Task E1 (Cut 1.1 Cluster E / F-73): the redacted, committable audit
    # projection. Nothing else in the lib imports it at module scope (it is a
    # standalone primitive a session-close flow calls directly), but omitting
    # it here means an emitted writes-back system has no way to produce a
    # durable, privacy-safe, COMMITTABLE record of a live run at all -- the
    # audit trail stays local-working-tree-only and git-clean-destroyable,
    # exactly the F-73 defect this task closes -- not a caught omission
    # (same regression class this file's own docstring already documents for
    # every prior entry above).
    "audit_projection.py",
    # Task E3 (Cut 1.1 Cluster E / F-85): the honest bulk-run outcome
    # narration helper. It imports `external_write.audit_projection` at
    # module scope (reuses its `_claim_level` classification rather than
    # duplicating it), so omitting it here means an emitted writes-back
    # system's triage-review handoff has no sanctioned way to render a bulk
    # run's outcome from the typed `BulkRunSummary` at all -- the exact
    # gap that let the estate's "Applied"/"493 recoverable" narration go
    # hand-authored instead of derived from a typed result (F-85) -- not a
    # caught omission (same regression class this file's own docstring
    # already documents for every prior entry above).
    "run_narration.py",
    # Cut 1.4 Task 5 (F-9, review CRITICAL fix): capability third-party
    # dependency enrollment. Nothing else in the lib imports it at module
    # scope (it is a standalone CLI the build agent invokes directly --
    # `python3 agents/lib/external_write/dependency_enrollment.py ...` --
    # from add-capability.md/next-phase.md, at the moment it writes a vendor
    # `import` into a capability's adapter code), but omitting it here means
    # a freshly-emitted writes-back system's add-capability/next-phase flow
    # points the build agent at a module that was never physically shipped
    # -- a 404 the FIRST time any capability needs a vendor SDK, hard-
    # blocking next-phase (the skill does not continue until this script
    # exits 0) -- not a caught omission (same regression class this file's
    # own docstring already documents for every prior entry above).
    "dependency_enrollment.py",
    # Cut 1.5 / v0.19.0 Task A (V15-3 false-green keystone): the ONE canonical
    # open-bespoke-writer-bypass predicate. BOTH `lifecycle_state.py` (the
    # completion gate) AND `capability_health.py` (`overall_status`/`--overall`)
    # now hard-import `external_write._ext_write_state` at MODULE SCOPE -- so
    # omitting it here means a freshly-emitted writes-back system ships two
    # already-enrolled trust-core modules that import a module never physically
    # copied into the package, dying with a raw ModuleNotFoundError at import
    # time (the session-start health read and the completion self-check both
    # break before the operator ever runs anything) -- not a caught omission
    # (same regression class this file's own docstring already documents for
    # every prior entry above).
    "_ext_write_state.py",
    # Cut 1.6 (v0.20.0) -- BOTH of these are load-bearing at session start, so
    # omitting either reproduces exactly the regression class documented above:
    # capability_runner.py is the kernel-as-runner that resolves a capability's
    # adapter, builds its READ-ONLY client and injects the facade (without it a
    # read-dependent capability cannot run at all -- F-VAL19-5), and
    # writer_acknowledgement.py is the ONLY sanctioned exit from
    # WriterState.NEEDS_PERSON, which `_ext_write_state` imports lazily and
    # whose absence silently means "no acknowledgements", leaving an
    # unrepairable writer blocking acceptance forever.
    "capability_runner.py",
    "writer_acknowledgement.py",
    # Cut 1.9 Task 1 (v0.23.0): the trial-eligibility preflight -- the
    # fail-closed gate that decides which operations may legally undergo a
    # journaled apply/verify/undo/verify-restored TRIAL, evaluated before any
    # external write. The trial protocol is what finally makes a `copy_run_proof`
    # producible (and therefore acceptance reachable) in a real operator project,
    # so this module must physically reach that project or the whole path stays
    # unreachable exactly as it is today. It is the FIRST module of that
    # protocol; the journal + executor tasks that follow import it, so omitting
    # it here would ship those modules without the gate they import -- a raw
    # ModuleNotFoundError at import time, the same regression class this file's
    # own docstring documents for every prior entry above.
    "trial_eligibility.py",
    # write_authorization.py: the split of AUTHORIZATION out of EXECUTION -- the
    # ONE implementation of "may this write proceed" and the single AuthorizedPlan
    # carrier both the ordinary executor and a journaled trial executor consume.
    # `adapters.py` IMPORTS IT AT MODULE SCOPE (run_operation delegates its plan /
    # gate / receipt steps to it), so omitting it here does not merely disable a
    # feature -- it makes `external_write.adapters` unimportable in an emitted
    # project, and with it every writes-back path in the system, exactly the
    # ModuleNotFoundError regression class this file's own docstring documents for
    # every prior entry above.
    "write_authorization.py",
    # trial_journal.py (Cut 1.9 Task 3): the trial WRITE-AHEAD JOURNAL -- the
    # durable per-unit record under `security/trial_runs/` that makes a journaled
    # trial survivable across a crash, plus the JSON-only per-unit
    # recovery-capsule format the trial protocol's later stages read. A trial runs
    # in the OPERATOR's project against their live resource, so omitting this
    # module does not merely disable a feature: the trial would run there with no
    # write-ahead record at all, which is the state the bare apply loop is in
    # today -- a mid-plan failure leaving real external mutations that nothing on
    # disk knows about. The journal is a precondition of the trial's correctness,
    # not a robustness extra, so it must physically reach the project.
    "trial_journal.py",
    # trial_executor.py (Cut 1.9 Task 4): the journaled TRIAL EXECUTOR -- the
    # driver that carries one authorized operation through
    # apply -> observe -> undo -> observe and emits the `copy_run_proof` at
    # `agents/handoffs/<capability_id>.copy_run_proof.json` that the operator
    # acceptance step reads. Nothing else in the lib imports it at module scope
    # (it is the top of the trial protocol, not a dependency of it), but this is
    # the entry whose omission would be worst of the whole set: the proof lives in
    # the OPERATOR's project, is produced against the OPERATOR's live resource,
    # and is the ONE artifact acceptance cannot proceed without. Ship the
    # preflight, the authorization split and the journal without this module and
    # the operator project has every piece of the trial protocol except the thing
    # that runs it -- acceptance stays exactly as unreachable as it was before the
    # protocol existed, which is the defect this cut is closing.
    "trial_executor.py",
    # trial_recovery.py (Cut 1.9 Task 5) — the recovery driver, and the operator's
    # one exit from an interrupted trial. Its omission is worse than a missing
    # feature: the journal can durably record a unit as needing attention, and this
    # module is the only thing that can bring that unit back and clear the record.
    # A project that received the trial protocol without it would have a real
    # blocking state with no performable repair — the dead-end shape this cut
    # exists to remove, recreated by an emit-set omission.
    "trial_recovery.py",
    # Cut 1.9 Task 7 — the writer-state machinery, split into layers so the
    # acknowledgement eligibility rule could be tightened at all (it used to sit
    # behind a two-way, function-scope import cycle between `_ext_write_state.py`
    # and `writer_acknowledgement.py`). All three are load-bearing at session start
    # and omitting ANY of them is a raw ModuleNotFoundError rather than a degraded
    # feature, which is the same regression class this file's own docstring
    # documents for every prior entry above:
    #   writer_state_core.py -- the structural state (the WriterState vocabulary,
    #     the open-bespoke-writer queue reader, and the classification that depends
    #     on nothing but the queue entry and the writer file). `_ext_write_state.py`
    #     imports it AT MODULE SCOPE and re-exports its public surface, and both
    #     `lifecycle_state.py` (the completion gate) and `capability_health.py`
    #     (`overall_status`/`--overall`) hard-import `_ext_write_state` at module
    #     scope in turn -- so omitting this file breaks the session-start health
    #     read and the completion self-check before the operator runs anything.
    #   writer_ack_store.py -- the acknowledgement records: persistence plus the
    #     hash-validity rule that voids a record the instant the writer's bytes
    #     change. `_ext_write_state` imports it lazily and fails closed to "no
    #     acknowledgements", so omitting THIS one is SILENT: it leaves an
    #     unrepairable writer blocking acceptance forever with the exit intact in
    #     source and absent on disk.
    #   writer_commands.py -- `acknowledge_writer` itself, the ONLY sanctioned exit
    #     from the needs-a-person writer state. `writer_acknowledgement.py` (already
    #     enrolled above, now a compatibility facade over these two) imports it at
    #     module scope, so omitting it makes that long-standing module unimportable
    #     in an emitted project.
    "writer_state_core.py",
    "writer_ack_store.py",
    "writer_commands.py",
    # state_actions.py (Cut 1.9 Task 9) — the State->Action registry: for every
    # state the project can be stuck in, the declared way out, and the single home
    # every operator-facing surface renders that instruction from. Three modules
    # hard-import it at MODULE SCOPE — `capability_health.py` (the session-start
    # health read, which is also where an interrupted trial is discovered from
    # durable state), `operator_acceptance.py` (the acceptance refusal that
    # advertises the accept-the-risk route), and nothing else — so omitting it is a
    # raw ModuleNotFoundError on the operator's first orientation, not a degraded
    # feature. Worse in kind than that, though: this registry is the ONLY thing
    # that names the two exits this cut made reachable, so a project that received
    # them without it would have both blocking states back exactly as they were —
    # a real, working repair that no surface the operator reads ever names.
    "state_actions.py",
    # acceptance_repudiation.py (Cut 1.9) — the operator's entrypoint to taking an
    # approval BACK. `capability_invariants.py` imports it at MODULE SCOPE (its
    # dangling-receipt failure renders the take-it-back command from this module's
    # single renderer rather than spelling the invocation again), so omitting it is
    # a raw ModuleNotFoundError on the emitted self-QA battery, not a degraded
    # feature. And the feature it carries is the one this entry exists for: without
    # it an emitted project can grant a capability live-write authorization and has
    # no sanctioned way to withdraw it — an approval the operator does not
    # recognise, or has changed their mind about, stays live with a hand edit of a
    # trust file as the only way out. That is the dead-end shape this cut exists to
    # remove, recreated by an emit-set omission.
    "acceptance_repudiation.py",
    # capability_keep_disabled.py (Cut 1.11) — the operator's terminal decision that a
    # switched-off capability STAYS switched off, and the only thing that can settle a
    # consent-class re-trial entry. `capability_health.py` imports it AT MODULE SCOPE (the
    # session-start status renders the decision's command and lists what has been decided), so
    # omitting it is a raw ModuleNotFoundError on the operator's first orientation rather than
    # a degraded feature. And what it carries is the exit itself: without it a capability whose
    # approval was withdrawn holds the project non-green forever, with the queue entry's own
    # next-step text naming a command the project does not have — the dead-end shape this cut
    # exists to remove, recreated by an emit-set omission.
    "capability_keep_disabled.py",
    # capability_reapproval.py — the OTHER half of that same decision: the operator's
    # explicit request to begin earning a switched-off capability's approval back. It is
    # the only thing that records the REQUEST, and `lifecycle_state.py` consults it on
    # every reconcile to decide whether a consent pause may stop being re-asserted.
    # Omitting it does not degrade a feature, it removes the exit: the reconcile branch
    # would find no request, re-assert the marker forever, and the command the manifest
    # names would not exist on disk for the operator to run. That is the same dead-end
    # shape the entry above exists to remove, recreated by an emit-set omission.
    "capability_reapproval.py",
    # operator_decision_log.py — the ONE authority over the two entries above. They are two
    # independent stores with two independent readers and no supersession between them, so both
    # can bind to one capability at once and each surface answers from its own half. This module
    # is the append-only log, the single reducer and the typed view that every consumer projects,
    # so a direction is decided in exactly one place. Omitting it is not a degraded feature: the
    # health surface and the re-approval path would go back to reading half the truth each, and
    # the machine would again be able to report a capability switched off and the project running
    # normally in one breath. It also carries the only exit from an imported decision conflict —
    # without the module the conflict has no renderable resolution command, which is the
    # state-the-operator-cannot-leave shape these entries exist to remove.
    "operator_decision_log.py",
    # suppressed_invocation.py — the durable record of an entrypoint pause
    # guard FIRING. `capability_health.py` (already enrolled above) imports it at
    # MODULE SCOPE for the session-start surface that reports a stopped scheduled
    # run, so omitting it is a raw ModuleNotFoundError on the operator's first
    # orientation, not a degraded feature. And there is a second, worse omission
    # shape unique to this entry: the guard the upgrade inserts into a paused
    # wrapper invokes this file BY PATH as a subprocess. Ship the guard without the
    # module and every suppressed run is silently not recorded — which is exactly the
    # state a real project sat in for nine days, nine scheduled jobs deep, with
    # nobody told.
    "suppressed_invocation.py",
)
_EXTERNAL_WRITE_LIB_REL = "agents/lib/external_write"
_BUNDLE_EXTERNAL_WRITE_LIB_REL = "agents/lib/external_write"

# B2-T9a — the initial machine-readable descriptor set the build-time coverage gate reads. Its
# emitted-tree relpath, and the bundle-relative subpath of the JSON template (a full-body
# {{CAPABILITY_DESCRIPTORS_JSON}} placeholder) that fills it. Emitted ONLY for a writes-back plan
# and source-gated on the bundle carrying the template (canonical-only at T9a; the bundle copy +
# system-artifacts.json entry + parity are T9b) — inert until then, mirroring the lib emit.
_CAPABILITY_DESCRIPTOR_SET_REL = "security/capability_descriptors.json"
_BUNDLE_CAPABILITY_DESCRIPTOR_TEMPLATE_REL = "security/capability_descriptors.json"

# F-35 fix (dogfood finding) — requirements.txt at the operator-project ROOT, emitted ONLY for a
# writes-back plan, gated + source-gated IDENTICALLY to the external_write lib and the capability
# descriptor set above: a read-only system carries no Python dependency and gets no requirements.txt
# (no dead file — start-session.sh's venv-bootstrap block keys off this file's presence). The
# canonical template lives under the scaffold's "root" tree (wizard/templates/root/
# requirements_template) rather than "agents/lib/external_write" because the emitted file itself
# belongs at the project root (pip convention), not inside the lib package; scaffold_emitter
# excludes its basename from the unconditional root/ walk (EXCLUDE_BASENAMES) so only this
# conditional emitter ever produces it.
_REQUIREMENTS_TXT_REL = "requirements.txt"
_BUNDLE_REQUIREMENTS_TEMPLATE_REL = "root/requirements_template"


def _plan_has_writes_back(plan: "EmissionPlan") -> bool:
    """True iff the plan's external-dependency identity record contains at least one
    dependency that plays the boundary_output (writes-back) role.

    Single source: reads the same EXTERNAL_DEPENDENCY_IDENTITY field the permission
    derivation reads (the canonical identity record produced by interview step 09).
    A foundation-only plan never writes back (no agent layer)."""
    if plan.foundation_only_mode:
        return False
    import json
    from dependency_projection import IDENTITY_FIELD, ROLE_BOUNDARY_OUTPUT  # type: ignore
    raw = plan.foundation_doc_inputs.get(IDENTITY_FIELD)
    if not raw or not str(raw).strip():
        return False
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(data, list):
        return False
    for dep in data:
        if isinstance(dep, dict) and ROLE_BOUNDARY_OUTPUT in (dep.get("roles") or []):
            return True
    return False


def ensure_capability_descriptor_emit_field(plan: "EmissionPlan") -> None:
    """Upstream hydration: idempotently fill `plan.foundation_doc_inputs[CAPABILITY_
    DESCRIPTORS_JSON]` for a writes-back plan, BEFORE either
    `_emit_capability_descriptor_set` or `replay_capsule.build_replay_capsule` reads
    `foundation_doc_inputs` — the seam that closes the upgrade-path gap where a freshly
    emitted system's replay capsule could not reproduce
    `security/capability_descriptors.json` on its first `apply_upgrade` (the capsule
    builder persists `foundation_doc_inputs` verbatim, but nothing had ever computed
    this key INTO it — only the descriptor emitter computed it inline, and only for
    its own output, never for the capsule to read back). Completes the "forward-compat
    with a persisted-field wiring" `_emit_capability_descriptor_set`'s docstring names
    but that never fully landed (T9b).

    Mutates `plan.foundation_doc_inputs` IN PLACE — a frozen EmissionPlan's referenced
    dict is still a mutable object; only the attribute binding is frozen. No-op when:
      - the plan has no writes-back (boundary_output) dependency (mirrors
        `_plan_has_writes_back` exactly — a plan with no descriptor emission needs no
        persisted value either), or
      - a value is already present and non-blank (existing value wins — mirrors the
        descriptor emitter's own precedence exactly, so this can never diverge from an
        explicitly-supplied value).

    Deliberately NOT a special case inside `replay_capsule.build_operating_block` (that
    shape was rejected by cross-vendor review — it would couple the structural capsule
    serializer to one producer's domain logic). Hydrating the SAME key both consumers
    already read keeps `replay_capsule` fully generic."""
    if not _plan_has_writes_back(plan):
        return
    import capability_descriptor_registry as cdr  # type: ignore  # sibling under lib/
    from dependency_projection import IDENTITY_FIELD  # type: ignore
    fdi = plan.foundation_doc_inputs
    if fdi is None:
        return
    existing = fdi.get(cdr.EMIT_FIELD)
    if existing is not None and str(existing).strip():
        return  # existing value wins (idempotent)
    identity_json = fdi.get(IDENTITY_FIELD) or "[]"
    fdi[cdr.EMIT_FIELD] = cdr.render_initial_descriptor_set_json(str(identity_json))


def external_write_lib_emit_set(plan: "EmissionPlan") -> List[str]:
    """The emitted-tree relpaths of the external_write lib files this plan should emit.

    Returns all thirty lib files under agents/lib/external_write/ when the plan has a
    writes-back dependency: the original four substrate files (operations, adapters,
    broker, scan), the six contract-and-verification modules (verification_modes,
    contracts, verifiers, boundary, proof_hash, copy_run_proof), the two B1-4/B1-5
    safety-gate modules (coverage_gate — build-time descriptor-coverage gate; write_gate —
    runtime pre-write gate) enrolled at B2-T2, the three B2 operator-originated-enhancement
    flow modules (acceptance_ceremony, capability_registration, operator_acceptance) enrolled at
    B2-T9a, the five external-write-gate-generalization modules (adapter_registry,
    adapters_gmail, effects_manifest, read_facade, zones) enrolled at T14, the two R7
    CAPABILITY-zone modules (capability_api, read_facades_gmail), the four v0.12.0 Slice-1
    RunEnvelope-trust-core modules (evidence, run_envelope, bounds, consent_narration), the
    Task 7 (v0.13.0 Slice 2) static adapter-registration import list (registered_adapters), the
    Task 8 (v0.13.0 Slice 2) read-only judgment-path triage tool (triage), the Task 9
    (v0.13.0 Slice 2) standing-automation entrypoint primitive (standing_automation), and the
    Task 4 (F-55 C, v0.13.1) composite AST-first capability health-check primitive
    (capability_health).
    Canonical enrollment; the physical bundle copy + system-artifacts.json + parity entries land
    at the bundle cut — each copy below is source-gated on the bundle carrying the file, so a
    newly enrolled name is a no-op until that file exists in the source bundle.

    Returns [] when the plan has no writes-back (boundary_output) dependency — no dead
    code for read-only systems, and none for foundation-only plans (which have no agent
    layer at all).

    This is the DECISION + file-selection function the agent-layer emitter consults; the
    actual file copy depends on the source bundle carrying the lib."""
    if not _plan_has_writes_back(plan):
        return []
    return [f"{_EXTERNAL_WRITE_LIB_REL}/{f}" for f in _EXTERNAL_WRITE_LIB_FILES]


def _emit_external_write_lib(plan: "EmissionPlan", staging_dir: Path,
                             build_repo_root: Path) -> List[Path]:
    """Copy the external_write lib files into the staging tree when the plan writes back.

    Sources from the frozen bundle templates tree (single home; same bundle the agent
    templates come from). A bundle that does not yet carry the lib files (the lib ships in
    a later bundle cut) yields no copy — the emit-set decision still reports them via
    external_write_lib_emit_set; the physical emit is gated on the source existing."""
    targets = external_write_lib_emit_set(plan)
    if not targets:
        return []
    bt = _bundle_agent_templates_root(build_repo_root, plan.bundle_version)
    src_dir = bt / _BUNDLE_EXTERNAL_WRITE_LIB_REL
    written: List[Path] = []
    out_dir = staging_dir / _EXTERNAL_WRITE_LIB_REL
    init_src = src_dir / "__init__.py"
    pkg_init_src = src_dir.parent / "__init__.py"
    # Only emit when the source bundle actually carries the lib (deferred until the bundle
    # cut ships it). The decision is reported regardless; the copy is source-gated.
    if not src_dir.is_dir():
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    # Package markers so the lib imports cleanly from the emitted tree.
    if pkg_init_src.is_file():
        dst = staging_dir / "agents" / "lib" / "__init__.py"
        dst.write_text(pkg_init_src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append(dst)
    if init_src.is_file():
        dst = out_dir / "__init__.py"
        dst.write_text(init_src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append(dst)
    for fname in _EXTERNAL_WRITE_LIB_FILES:
        src = src_dir / fname
        if not src.is_file():
            continue
        dst = out_dir / fname
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append(dst)
    return written


def _emit_capability_descriptor_set(plan: "EmissionPlan", staging_dir: Path,
                                    build_repo_root: Path) -> List[Path]:
    """Emit security/capability_descriptors.json — the INITIAL machine-readable descriptor set
    the build-time coverage gate reads back — for a writes-back plan (B2-T9a).

    Gated IDENTICALLY to the external_write lib (via _plan_has_writes_back): a read-only or
    foundation-only system carries no descriptor set — no dead artifact, and its coverage gate
    never runs. Source-gated on the emitted bundle carrying the JSON template (canonical-only at
    T9a; the bundle copy + system-artifacts.json entry + parity land at T9b), so this is inert
    until then — the same source-gating as _emit_external_write_lib.

    The emitted content is the COMPLETE initial set: base_declared_descriptors() (ALWAYS present,
    so a fresh writes-back build passes the coverage gate and is not dead-on-arrival) + the
    operator's declared-capability descriptors, every entry accepted:false. Filled into the
    template's full-body {{CAPABILITY_DESCRIPTORS_JSON}} placeholder via the same strict,
    fail-fast substitution every other template uses (JSON single-braces are not {{KEY}}
    placeholders, so the JSON body passes through cleanly). The value is a producer projection
    over the canonical EXTERNAL_DEPENDENCY_IDENTITY record: a value already projected into
    foundation_doc_inputs under EMIT_FIELD wins (forward-compat with a persisted-field wiring at
    T9b), else it is computed here — so the set is GUARANTEED present for every writes-back build
    regardless of interview-carrier state (the reachability property T9a delivers)."""
    if not _plan_has_writes_back(plan):
        return []
    import capability_descriptor_registry as cdr  # type: ignore  # sibling under lib/
    from dependency_projection import IDENTITY_FIELD  # type: ignore
    bt = _bundle_agent_templates_root(build_repo_root, plan.bundle_version)
    template_path = bt / _BUNDLE_CAPABILITY_DESCRIPTOR_TEMPLATE_REL
    if not template_path.is_file():
        # Source-gated: the bundle does not carry the template yet (T9b's copy). Inert until then.
        return []
    fdi = plan.foundation_doc_inputs or {}
    value = fdi.get(cdr.EMIT_FIELD)
    if value is None or not str(value).strip():
        identity_json = fdi.get(IDENTITY_FIELD) or "[]"
        value = cdr.render_initial_descriptor_set_json(str(identity_json))
    out_path = staging_dir / _CAPABILITY_DESCRIPTOR_SET_REL
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return [_emit_from_template(template_path, out_path, {cdr.EMIT_FIELD: str(value)},
                                "capability_descriptors.json")]


def _emit_requirements_txt(plan: "EmissionPlan", staging_dir: Path,
                           build_repo_root: Path) -> List[Path]:
    """Emit requirements.txt at the operator-project root for a writes-back plan ONLY (F-35 fix,
    dogfood finding: an emitted Python-shape system had no pinned interpreter, no venv, and no
    declared dependencies — the operator had to fix this by hand).

    Gated IDENTICALLY to the external_write lib and the capability descriptor set
    (_plan_has_writes_back): a read-only or foundation-only system has no Python component and
    gets no requirements.txt — no dead file, and start-session.sh's venv-bootstrap block (which
    keys off this file's presence) is a silent no-op for it. Source-gated on the bundle carrying
    the template — inert until a bundle cut copies wizard/templates/root/requirements_template
    into <bundle>/templates/root/, mirroring the same source-gating as the lib and descriptor set.

    DERIVED, not static (Cut 1.4, Task 5 / F-9): the template's content is the static preamble
    (no {{KEY}} placeholders — the substitution below always sees an empty inputs dict, so it is
    unconditionally emitted verbatim), PLUS — when `staging_dir` already carries a capability
    dependency-enrollment manifest (`agents/lib/external_write/operator_requirements.json`, the
    segregated file `wizard/agents/lib/external_write/dependency_enrollment.py` writes/reads at
    NEXT-PHASE time on an existing project) — one pinned `package==version` line per enrolled
    entry, appended after the preamble. A FRESH emit (or one against a synthetic staging dir with
    no manifest, as this function's own unit tests use) has no such manifest yet, so this is
    byte-identical to the static preamble alone — the back-compat invariant this task's own tests
    pin. See `_render_requirements_txt_content`'s own docstring for why this small amount of
    rendering logic is duplicated here rather than imported from the emitted module."""
    if not _plan_has_writes_back(plan):
        return []
    bt = _bundle_agent_templates_root(build_repo_root, plan.bundle_version)
    template_path = bt / _BUNDLE_REQUIREMENTS_TEMPLATE_REL
    if not template_path.is_file():
        # Source-gated: the bundle does not carry the template yet (pending a bundle cut).
        return []
    preamble_text = template_path.read_text(encoding="utf-8")
    manifest_entries = _load_operator_requirements_manifest(staging_dir)
    content = _render_requirements_txt_content(preamble_text, manifest_entries)
    out_path = staging_dir / _REQUIREMENTS_TXT_REL
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    return [out_path]


_OPERATOR_REQUIREMENTS_MANIFEST_REL = f"{_EXTERNAL_WRITE_LIB_REL}/operator_requirements.json"


def _load_operator_requirements_manifest(staging_dir: Path) -> List[Dict[str, str]]:
    """Read the segregated dependency-enrollment manifest (F-9) from
    `<staging_dir>/agents/lib/external_write/operator_requirements.json`, if present. A missing
    manifest (the overwhelming common case: a fresh emit, or any system no capability has ever
    enrolled a third-party package into) is a clean empty list — never an error. A present but
    corrupt/malformed manifest degrades to an empty list too (fail-isolated, matching
    `dependency_enrollment.load_manifest`'s own discipline) rather than aborting the whole emit
    over one bad file — this is a toolkit-side READ ONLY, never a write, so there is nothing to
    lose by degrading gracefully here."""
    manifest_path = staging_dir / _OPERATOR_REQUIREMENTS_MANIFEST_REL
    if not manifest_path.is_file():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("package_name") and e.get("version")]


def _render_requirements_txt_content(preamble_text: str, manifest_entries: List[Dict[str, str]]) -> str:
    """Preamble verbatim + one sorted `package==version` line per manifest entry. Byte-identical
    to `preamble_text` alone when `manifest_entries` is empty (F-9 Step 2 back-compat invariant).

    Duplicated (not imported) from `wizard/agents/lib/external_write/dependency_enrollment.py`'s
    own `render_requirements_txt`: this module is TOOLKIT (ships via `wizard self-update`) while
    that one is EMITTED (ships inside the bundle, into the operator's own project tree) — the two
    are never on the same sys.path at runtime, so a real import would cross a channel boundary
    this codebase does not otherwise cross (mirrors `capability_code_scaffold.py`'s own
    `_REGISTERED_ADAPTERS_BASELINE` duplicate-content discipline). This toolkit copy only ever
    needs to reproduce a FRESH derivation from a manifest (no pre-existing requirements.txt to
    merge against — this function only runs at emit time, before the operator project exists) —
    the emitted module's own `render_requirements_txt` additionally merges against an
    already-existing file, which this one deliberately does not need to do."""
    if not manifest_entries:
        return preamble_text
    out = preamble_text if preamble_text.endswith("\n") else preamble_text + "\n"
    out += ("\n# Enrolled by capability code (see agents/lib/external_write/"
            "operator_requirements.json) -- do not hand-edit these lines; they are "
            "regenerated on the next enrollment.\n")
    for entry in sorted(manifest_entries, key=lambda e: str(e["package_name"]).lower()):
        out += f"{entry['package_name']}=={entry['version']}\n"
    return out


def _bundle_agent_templates_root(build_repo_root: Path, version: Optional[str] = None) -> Path:
    """The frozen bundle templates/ tree that homes the agent-layer templates.

    `version` pins the bundle to use; if omitted the legacy
    operating_layer_source_version() discovery is used."""
    if version is None:
        version = operating_layer_source_version(str(build_repo_root))
    return _bundle_dir(version, build_repo_root) / "templates"


def _emit_from_template(template_path: Path, out_path: Path, inputs: Dict[str, str],
                        name: str) -> Path:
    """Substitute placeholders in a template and write the result. Fail-fast on
    any unsubstituted {{KEY}} (delegates to generator._substitute_placeholders)."""
    content = template_path.read_text(encoding="utf-8")
    result, _seen = _substitute_placeholders(content, inputs, template_name=name)
    out_path.write_text(result, encoding="utf-8")
    return out_path


def _md_bullets(items: List[str], empty_text: str) -> str:
    """Render a list as continuation bullets for a markdown template line that
    already begins with '- ' / '  - '. Empty -> a single honest 'none' line."""
    if not items:
        return empty_text
    return "\n- ".join(items)


def _md_bullets_indented(items: List[str], empty_text: str) -> str:
    if not items:
        return empty_text
    return "\n  - ".join(items)


def _bash_context_array(items: List[str]) -> str:
    """Render additional-context files as bash array entries (one per line),
    each resolved under $PROJECT_ROOT. Empty -> empty (the array stays empty)."""
    return "\n  ".join(f'"$PROJECT_ROOT/{f}"' for f in items)


# Human-readable schedule labels — mirror the cron_config.md "Schedule reference" table.
_CRON_HUMAN = {
    "0 6 * * *": "Every day at 6 AM",
    "0 0 * * *": "Every day at midnight",
    "0 * * * *": "Every hour",
    "0 9 * * 1-5": "Every weekday at 9 AM",
    "0 20 * * 0": "Every Sunday at 8 PM",
}

# Empty-state note. The leading newline reproduces the blank line the static template
# carried between the table separator and the note, so the no-cron case stays
# byte-equivalent to the prior verbatim copy (preserves the retirement differential).
_CRON_EMPTY_NOTE = "\n*No entries yet. Cron entries are added during the wizard closing sequence.*"


def _orchestrator_invocation(plan: EmissionPlan, agent_id: str, cadence: str) -> str:
    """The default scheduled-run command (the control plane): invoke the Orchestrator
    headlessly at the resolved high tier, carrying the schedule TRIGGER (which agent, what
    cadence) so the Orchestrator knows which scheduled work is due — NOT a specialist
    invocation script. The Orchestrator reads the work queue and routes to the specialist;
    directly scheduling a specialist is the declared advanced exception, not the default."""
    model = plan.model_tiers[plan.orchestrator["model_tier_high"]]
    # `refresh_agent_models` finds this command by its opening words; change both together.
    return (f'claude --model {model} --print "Act as the Orchestrator (agents/prompts/'
            f'orchestrator_prompt.md). Scheduled trigger: agent={agent_id} cadence={cadence}. '
            f'Read the work queue + agents/cron/cron_config.md and run or enqueue the due '
            f'scheduled work for that agent through normal routing."')


def _render_cron_entries(plan: EmissionPlan) -> str:
    """Render the cron_config.md table body from agents carrying a cron_cadence.

    Each scheduled agent (the requires_cron path: the assembler stamps
    orchestrator.schedule onto cron_cadence) becomes one row whose invocation targets
    the Orchestrator by default. With no scheduled agent, the honest empty-state note
    is preserved."""
    rows: List[str] = []
    for a in plan.agents:
        if not a.cron_cadence:
            continue
        first_line = (a.role_description.replace("|", "\\|").splitlines() or [""])
        what = first_line[0] if first_line else ""
        human = _CRON_HUMAN.get(a.cron_cadence, "Custom schedule")
        invocation = _orchestrator_invocation(plan, a.id, a.cron_cadence)  # per-agent trigger
        rows.append(f"| {a.id} | {what} | {human} | `{a.cron_cadence}` | {invocation} | — | — |")
    return "\n".join(rows) if rows else _CRON_EMPTY_NOTE


def _orchestrator_resolved_inputs(plan: EmissionPlan) -> Dict[str, str]:
    """The EXACT substitution map emit_agent_layer feeds the orchestrator prompt."""
    orch = plan.orchestrator
    return {
        "PROJECT_NAME": plan.project_name,
        "MODEL_TIER_HIGH": orch["model_tier_high"],
        "MODEL_TIER_STANDARD": orch["model_tier_standard"],
        "MODEL_TIER_FAST": orch["model_tier_fast"],
    }


def _qa_resolved_inputs(plan: EmissionPlan) -> Dict[str, str]:
    """The EXACT substitution map emit_agent_layer feeds the QA prompt."""
    return {
        "PROJECT_NAME": plan.project_name,
        "MODEL_TIER_HIGH": "high",
        "MODEL_TIER_STANDARD": "standard",
        "MODEL_TIER_FAST": "fast",
    }


_OPERATOR_OUTPUT_POINTER_TEXT = (
    "For any operator-facing deliverable, follow the deliverable location, naming, and "
    "voice/channel rules in `project_instructions.md` and `docs/voice_and_style.md`."
)


def _operator_output_pointer(a) -> str:
    """Return the operator-output routing pointer for a specialist agent.

    operator-facing agents get the full pointer text; internal agents get an
    empty string so the placeholder resolves without adding any content.
    Mirrors how PERMITTED_WRITE_DIRECTORIES is set per-agent from the record."""
    return _OPERATOR_OUTPUT_POINTER_TEXT if getattr(a, "operator_facing", False) else ""


def _agent_prompt_resolved_inputs(plan: EmissionPlan, a) -> Dict[str, str]:
    """The EXACT substitution map emit_agent_layer feeds a specialist prompt."""
    return {
        "PROJECT_NAME": plan.project_name,
        "AGENT_NAME": a.id,
        "AGENT_ROLE_DESCRIPTION": a.role_description,
        "CRITICALITY_TIER": a.criticality_tier,
        "ADDITIONAL_CONTEXT_FILES": _md_bullets(
            a.additional_context_files, "(none beyond the foundational documents)"),
        "PERMITTED_WRITE_DIRECTORIES": _md_bullets_indented(
            a.permitted_write_directories, "(none)"),
        "STEP_COMPLETION_CRITERIA": a.step_completion_criteria,
        "TASK_COMPLETION_CRITERIA": a.task_completion_criteria,
        "OUTPUT_FORMAT_SPECIFICATION": a.output_format_specification,
        "OPERATOR_OUTPUT_POINTER": _operator_output_pointer(a),
        "MODEL_TIER": a.primary_model_tier,
        "MODEL_TIER_FAST": a.status_model_tier,
    }


def _agent_script_resolved_inputs(plan: EmissionPlan, a) -> Dict[str, str]:
    """The EXACT substitution map emit_agent_layer feeds a specialist invocation script."""
    return {
        "AGENT_NAME": a.id,
        "AGENT_MODEL": plan.model_tiers[a.primary_model_tier],
        "OUTPUT_DIRECTORY": a.output_directory,
        "ADDITIONAL_CONTEXT_FILES": _bash_context_array(a.additional_context_files),
    }


def _cron_resolved_inputs(plan: EmissionPlan) -> Dict[str, str]:
    """The EXACT substitution map emit_agent_layer feeds cron_config.md."""
    return {"CRON_ENTRIES": _render_cron_entries(plan)}


def build_agent_resolved_inputs(plan: EmissionPlan) -> Dict[str, object]:
    """Return the resolved substitution dicts the agent layer feeds every
    `delivery:wizard render` agent-layer file, keyed by emitted relpath. Used by the
    replay capsule so a future upgrade can re-render each agent file as a pure
    template substitution from persisted values (no re-derivation from upstream
    facts). Reuses the SAME helpers emit_agent_layer substitutes from, so the values
    are identical to what was emitted.

    Empty when foundation_only_mode (no agent layer is emitted)."""
    if plan.foundation_only_mode:
        return {}
    by_relpath: Dict[str, Dict[str, str]] = {
        "agents/prompts/orchestrator_prompt.md": _orchestrator_resolved_inputs(plan),
        "agents/prompts/qa_agent_prompt.md": _qa_resolved_inputs(plan),
        "agents/cron/cron_config.md": _cron_resolved_inputs(plan),
    }
    for a in plan.agents:
        by_relpath[f"agents/prompts/{a.id}_prompt.md"] = _agent_prompt_resolved_inputs(plan, a)
        by_relpath[f"agents/scripts/{a.id}.sh"] = _agent_script_resolved_inputs(plan, a)
    return {"by_relpath": by_relpath}


_ORCHESTRATOR_COMMAND_RE = re.compile(
    r'(?<=claude --model )\S+(?= --print "Act as the Orchestrator \(agents/prompts/)')


def refresh_agent_models(
    by_relpath: Dict[str, Dict[str, str]], tiers: Dict[str, str]
) -> Dict[str, Dict[str, str]]:
    """Recorded agent-layer inputs with every model re-resolved from `tiers`.

    The setup record holds each agent's resolved model STRING beside the tier NAME it came
    from (in that agent's prompt inputs). An upgrade must follow the name; replaying the
    string keeps an agent on its creation-day model for good. Returns a new map.

    An entry with no recorded tier keeps the model it has: reading a tier out of a model's
    name would be a guess, and refusing would leave the operator no repair."""
    def tier_model(prompt_rel: str, key: str) -> Optional[str]:
        return tiers.get(by_relpath.get(prompt_rel, {}).get(key, ""))

    out = {rel: dict(inputs) for rel, inputs in by_relpath.items()}
    for inputs in out.values():
        if "AGENT_MODEL" in inputs:
            model = tier_model(f"agents/prompts/{inputs.get('AGENT_NAME')}_prompt.md", "MODEL_TIER")
            inputs["AGENT_MODEL"] = model or inputs["AGENT_MODEL"]
        if "CRON_ENTRIES" in inputs:
            model = tier_model("agents/prompts/orchestrator_prompt.md", "MODEL_TIER_HIGH")
            if model:
                inputs["CRON_ENTRIES"] = _ORCHESTRATOR_COMMAND_RE.sub(
                    lambda _m: model, inputs["CRON_ENTRIES"])
    return out


def emit_agent_layer(plan: EmissionPlan, staging_dir: Path, build_repo_root: Path) -> List[Path]:
    """Emit the /agents/ tree for `plan` into `staging_dir`. Returns paths written.

    Skips the agent IMPLEMENTATION layer entirely when foundation_only_mode is set
    (only the foundation-doc set is produced in that mode; this matches the loader's
    I7 invariant which forbids agents in foundation-only mode).

    Also skips when the emitted bundle_version carries no operating-layer templates (no
    system-artifacts.json — e.g. v0.4.0 or v0.5.0), producing a foundation-only system
    where agent files are absent."""
    written: List[Path] = []
    if plan.foundation_only_mode:
        return written  # no implementation layer in foundation-only mode
    if not bundle_has_operating_layer(plan.bundle_version, build_repo_root):
        return written  # foundation-only bundle: agent files absent

    agents_dir = staging_dir / "agents"
    prompts_dir = agents_dir / "prompts"
    scripts_dir = agents_dir / "scripts"
    cron_dir = agents_dir / "cron"
    for d in (prompts_dir, scripts_dir, cron_dir):
        d.mkdir(parents=True, exist_ok=True)

    bt = _bundle_agent_templates_root(build_repo_root, plan.bundle_version)

    # --- Orchestrator (control plane) — tier NAMES in the prompt ---
    written.append(_emit_from_template(
        bt / _BUNDLE_ORCHESTRATOR_REL,
        prompts_dir / "orchestrator_prompt.md",
        _orchestrator_resolved_inputs(plan),
        "orchestrator_prompt.md",
    ))

    # --- QA agent (every system gets exactly one) — tier NAMES ---
    written.append(_emit_from_template(
        bt / _BUNDLE_QA_REL,
        prompts_dir / "qa_agent_prompt.md",
        _qa_resolved_inputs(plan),
        "qa_agent_prompt.md",
    ))

    # --- Specialist agents (data plane) ---
    for a in plan.agents:
        # Prompt: tier NAMES (a.primary_model_tier / a.status_model_tier)
        written.append(_emit_from_template(
            bt / _BUNDLE_SPECIALIST_REL,
            prompts_dir / f"{a.id}_prompt.md",
            _agent_prompt_resolved_inputs(plan, a),
            f"{a.id}_prompt.md",
        ))
        # Invocation script: RESOLVED model string (programmatic --model)
        script_path = _emit_from_template(
            bt / _BUNDLE_INVOCATION_REL,
            scripts_dir / f"{a.id}.sh",
            _agent_script_resolved_inputs(plan, a),
            f"{a.id}.sh",
        )
        script_path.chmod(SCRIPT_MODE)
        written.append(script_path)

    # --- Cron config — scheduled agents become Orchestrator-invoked entries (control-plane default) ---
    cron_out = cron_dir / "cron_config.md"
    written.append(_emit_from_template(
        bt / _BUNDLE_CRON_REL,
        cron_out,
        _cron_resolved_inputs(plan),
        "cron_config.md",
    ))

    # --- External-write lib (emitted ONLY when the plan writes back to an external surface) ---
    # A system that writes back to nothing carries none of this lib (no dead code). The copy is
    # source-gated on the bundle carrying the lib files (decision reported by
    # external_write_lib_emit_set; physical emit lands once the bundle ships them).
    written += _emit_external_write_lib(plan, staging_dir, build_repo_root)

    # --- Initial capability-descriptor set (writes-back only) — the build-time coverage gate
    # reads security/capability_descriptors.json; without it a fresh writes-back build fails
    # closed (dead on arrival). Same writes-back + source gating as the lib emit above. ---
    written += _emit_capability_descriptor_set(plan, staging_dir, build_repo_root)

    # --- requirements.txt (writes-back only, F-35 fix) — pairs with start-session.sh's venv
    # bootstrap, which keys off this file's presence. Same writes-back + source gating. ---
    written += _emit_requirements_txt(plan, staging_dir, build_repo_root)

    # --- Roster (generated; the Orchestrator health check reads this) ---
    roster_out = agents_dir / "roster.md"
    roster_out.write_text(_render_roster(plan), encoding="utf-8")
    written.append(roster_out)

    return written


def _render_roster(plan: EmissionPlan) -> str:
    """Generate agents/roster.md — the agent registry the Orchestrator verifies at startup."""
    lines = [
        f"# {plan.project_name} — Agent Roster",
        "",
        "*Wizard-generated. The Orchestrator verifies every listed prompt file exists at startup.*",
        "",
        "| Agent | Role | Criticality | Prompt file |",
        "|-------|------|-------------|-------------|",
        "| Orchestrator | Control plane — work-queue + routing | critical | agents/prompts/orchestrator_prompt.md |",
        "| QA | Observe / challenge / verify (never modifies production) | critical | agents/prompts/qa_agent_prompt.md |",
    ]
    for a in plan.agents:
        role = a.role_description.replace("|", "\\|").splitlines()[0] if a.role_description else ""
        lines.append(f"| {a.id} | {role} | {a.criticality_tier} | agents/prompts/{a.id}_prompt.md |")
    return "\n".join(lines) + "\n"
