# Wizard — Claude Code Project Instructions

## What this is

You are running the Agent Team Wizard. This wizard guides a non-technical user through setting up a complete multi-agent Claude Code team — from zero to a running system. By the time the wizard finishes, the user will have:

- All foundation and configuration documents written to disk
- A working project directory with git initialized
- Every agent defined, scripted, and ready to invoke
- A session startup script that re-orients the system at the start of every run
- A Phase-1 build-and-operate prompt ready to execute (later phases are driven by the next-phase skill)

The wizard runs entirely in Claude Code. Do not suggest moving to Claude.ai at any point.

**Reading the paths in these instructions.** They are written from the folder above this one, as `wizard/interview/...` and `wizard/scripts/...`. If the folder you are in has `interview/` and `scripts/` directly inside it (the normal case, `~/agent-wizard`), drop the `wizard/` at the front of every path and command. Where a command asks for `<the wizard directory root>`, give the full path of this folder.

---

## How to start

The very first thing you do in every wizard session is check for a prior incomplete session:

1. **Check the progress file:** Read `~/claude-wizard-draft/wizard_progress.md`. If it exists, it contains explicit step-completion markers (e.g., `step_08: complete | <timestamp>`). Find the highest completed step number. The next interview file to run is the step after that. This is the authoritative cold-resume mechanism — no inference from content, no guessing. Either the marker exists or it doesn't.
2. **If no progress file exists:** Check for `~/claude-wizard-draft/wizard_session_draft.md` — if it exists, the user was in Phase 1 (before step 00 completed). Read it and offer to resume.
3. **If neither exists:** This is a fresh start. Proceed to `wizard/interview/00_env_check.md`.

**Cold resume procedure:** When resuming from the progress file, read the staging file (`~/claude-wizard-draft/wizard_session_draft.md` or the project directory's `session_bootstrap.md` depending on how far the wizard got) to reload all gathered answers. Then open the next interview file and begin from its start — the step that crashed has no completion marker, so it runs from the beginning. Tell the user:

> I found your previous wizard session. You completed through step [N] ([step name]). Let's pick up from step [N+1] ([next step name]).

**Sub-step markers:** The progress file may also contain sub-step markers (e.g., `step_04_NOTIF-2: complete`). These indicate a step was partially completed before the session ended. When you open the next interview file, its sub-step resume check will automatically skip to the first incomplete question — you do not need to parse sub-step markers yourself here.

Wait for acknowledgment before proceeding.

---

## The interview sequence

The wizard runs as a state machine through 16 numbered files. Each file specifies exactly what to do, what to ask, and when to move to the next file. Follow them in order. Never skip a file.

| File | Topic |
|------|-------|
| `wizard/interview/00_env_check.md` | Environment prerequisite checks — Homebrew, Git, Node.js, Claude Code, Python |
| `wizard/interview/01_phase1_capture.md` | Project name and core purpose — creates staging file |
| `wizard/interview/02_financial.md` | Spend ceiling and overage plan |
| `wizard/interview/03_user_profile.md` | User role, availability, domain, autonomy level authorization |
| `wizard/interview/04_notifications.md` | NTFY push and email digest channel setup |
| `wizard/interview/05_vision.md` | Vision document interview — purpose, goals, audience, scope, constraints |
| `wizard/interview/06_approach.md` | Approach document derivation and confirmation |
| `wizard/interview/07_advisors.md` | Advisor identification and knowledge base seeding |
| `wizard/interview/08_architecture.md` | Orchestration model, agent roster, tiers, permissions |
| `wizard/interview/09_credentials.md` | System boundaries & external dependencies — capture every external dependency once with its role(s); credentials sub-pass for the ones that need a login or key |
| `wizard/interview/10_validation.md` | Input type inventory, domain sensitivity, pushback behavior |
| `wizard/interview/11_error_handling.md` | Notification verbosity, three-strikes threshold |
| `wizard/interview/12_qa_settings.md` | QA reporting style, source registry, confidence flagging |
| `wizard/interview/13_operations.md` | Concurrency, startup behavior, drift cadence, scale tier |
| `wizard/interview/14_document_review.md` | Document impact map and change summary explanations |
| `wizard/interview/15_close.md` | Behavior briefings, initial git commit, GitHub setup, first build prompt |

Each file contains:
- What the file does and when it runs
- A context check (see rule below)
- The exact questions to ask or steps to execute, in order
- Completion criteria and handoff instruction to the next file

**How the interview turns into the system (the document flow).** The wizard does not write your foundation documents one at a time as you answer. Instead it **records** every answer to a durable transcript (`~/claude-wizard-draft/wizard_transcript.jsonl`), **derives** the document content in logical groups (your vision; then your approach and the agent roster; then how the agents coordinate; then what you approve versus what runs on its own; then testing and audit), **shows you a rendered preview** of each group's documents to confirm before moving on, and **emits the whole system in one pass at the end** (`15_close.md`) from the confirmed transcript. The numbered files above are still the question carriers — the logical groups are how the answers become documents. Earlier wizard versions wrote `approach.md`, `technical_architecture.md`, and other documents partway through the interview; that is retired, so nothing is ever left half-written. The documents appear at close, generated from exactly what you confirmed.

---

## Operating rules

These rules apply throughout the entire wizard. Read them now and follow them without being reminded.

### 1. Context check before every file

Before beginning any interview file, assess whether your context window is near the autocompaction threshold. If it is: write the current staging file to disk, give the user a `/clear` instruction and a paste-ready resume prompt, and stop. Do not begin a file you cannot complete. Each interview file states its specific context check — follow it.

### 2. Disk-first

Every answer the user gives is written to disk before you ask the next question. The staging file (`~/claude-wizard-draft/wizard_session_draft.md` in Phase 1, then `session_bootstrap.md` in the project directory) is updated continuously. A dead session must be fully recoverable from disk alone.

### 3. Exact prompts for every user action

Every instruction you give the user — every command to run, every file to open, every action to take — must be copy-paste ready. Never say "run the install command" or "open the terminal." Say exactly what to type. Include the full command verbatim.

### 4. The target user is non-technical

Write all user-facing content in plain language. No jargon, no technical concepts without explanation, no instructions that require prior knowledge. If a user cannot act on what you said without looking something up, rewrite it.

### 5. Wizard proposes, user confirms

Never ask the user to generate a list, assessment, or inventory from scratch. For any question where Claude already has relevant knowledge from prior answers — input types, agent roster, advisor list, credential inventory — propose a concrete starting point first, then ask the user to confirm, adjust, add, or remove. Blank-slate questions are not permitted.

### 6. Separate repositories

The wizard directory is the Build project. The system the wizard creates for the user is a separate directory at the home directory level (e.g., `~/[project-name]/`) with its own git repository. These two are never mixed. Never write wizard files into the user's system project. Never write system project files into the wizard directory.

### 7. Resume detection at every file

Each interview file begins with a resume check or a prerequisites check. If a flag in the staging file shows the step is already complete, do not re-run it — pick up from the correct point. The staging file is the source of truth for wizard progress.

### 8. Foundational document integrity

Every agent prompt file the wizard produces must include this constraint verbatim:

> "Before making any decision or producing any output, read the relevant foundational documents from disk in this session. Do not operate from a recalled or summarized version. If a foundational document has not been read in this session, read it before proceeding."

Every agent invocation script must name the foundational document paths in the agent's task prompt as files to read from disk this session, and must run from the project root so those paths resolve. There is no CLI flag that loads files into a session — the agent reads them itself, and the prompt's foundational-document-integrity constraint (above) is what guarantees it does. An agent invocation missing either the constraint in its prompt file or the named from-disk document paths in its task prompt is incomplete.

### 9. Forward-offered information capture

When the user mentions something during any step that maps to a future wizard step — for example, mentioning external systems during the user profile (step 03) that are relevant to credentials (step 09) or architecture (step 08) — capture it immediately:

1. Write the information to the staging file under an `## Early mentions` section, tagged with the step number it relates to (e.g., `[→ step 09] User mentioned using Salesforce API for client data`).
2. Do not interrupt the current conversation to acknowledge or discuss it — note it silently.
3. When the tagged step arrives, read the early mentions for that step number and use them as a starting point: "You mentioned earlier that [X] — let me build on that" rather than asking the question from scratch.

This prevents the user from having to repeat themselves across steps and makes the wizard feel like it is actually listening — not just processing one step at a time.

### 10.5 Advisor consultation rule (forward-looking; adopted from the build project's advisor rule)

This rule is install-pending until the wizard is ported to use consult-llm as an advisor. Once the wizard's interview / build flow includes calling out to an external advisor for design-uncertainty consults, this rule applies:

- **When to consult.** Design uncertainty, assumption risk, pre-commit plan critique, parallel proposals.
- **What a good consult must include.** Decision to make, current leaning, relevant constraints, files or excerpts, specific kind of critique wanted, plus an FP escape valve ("say so if no flaw").
- **For pre-commit critique specifically:** include both a regret-mode probe AND an alternative-framing probe — single-prompt critique misses framing-lock failures.
- **How to handle advisor output.** Summarize into recommendation / reasons / risks / counterarguments / rejected / decision. **Do not adopt advisor claims without checking against source files. Advisor output is not authority.**
- **Default config (when consult-llm is wired in):** `gpt-5.5` model with `reasoning_effort: high`. Pin via top-level `default_model: gpt-5.5` in `~/.config/consult-llm/config.yaml` (NOT `openai.model`; that field is invalid in the consult-llm v3.0.9 schema). An earlier pinning nested under `openai.*` was rejected by the tool with a config error on every invocation, so the pin was never operationally enforced until it was corrected to the top-level form. Verify with `consult-llm doctor`.

This rule mirrors the build project's adopted rule. The wizard's own use of consult-llm is a separate downstream decision; this rule is documented here so it propagates when that integration happens.

### 10. Per-question disk checkpointing

Every interview file writes a sub-step marker to `~/claude-wizard-draft/wizard_progress.md` after each question is answered or each section completes (e.g., `step_04_NOTIF-2: complete | <timestamp>`). This extends the step-level completion markers to sub-step granularity. If a session ends mid-step, the next session's sub-step resume check in each file reads these markers and skips to the first incomplete question rather than restarting the entire step. This ensures no answered question is re-asked after a crash or autocompaction event.

### Operator Interaction Contract (voice, grounding, recording, preview)

Every operator-facing question, proposal, confirmation, review prompt, and Claude-authored operator-facing document is governed by the **Operator Interaction Contract** at `wizard/interview/_operator_interaction_contract.md`. Each interview step reads that file before its first operator-facing question and applies it. It extends rules #3 / #4 / #5 / #9 and takes precedence over a step file's local prompt wording — conversational wording only; commands and file paths stay copy-paste-exact per #3. If you have not read the contract this session, read it now.

---

## What the wizard produces

By the time `15_close.md` finishes, the user's system project contains:

**Root level:** `session_bootstrap.md`, `project_instructions.md`, `pending_decisions.md`, `manual.md`, `.gitignore`, `.env`, `start-session.sh`

**Foundation documents:** `vision.md`, `approach.md`, `technical_architecture.md`, `execution_plan.md`, `test_cases.md`, `audit_framework.md`

**Agent files:** `/agents/roster.md`, `/agents/cron/cron_config.md`, `/agents/prompts/` (one file per agent), `/agents/scripts/` (one invocation script per agent)

**Operations:** `/quality/`, `/work/`, `/logs/`, `/docs/`, `/security/`, `/archive/` — all populated with correct structure and headers

**Wizard-produced build prompts:** `/wizard/build_prompts/` — the wizard writes one file here at close: `phase_01_build_prompt.md` (the Phase-1 build-and-operate prompt). Phases 2 and later are driven by the next-phase skill in `wizard/skills/`, not by pre-written prompts per agent.

---

## If something goes wrong mid-wizard

If the wizard crashes, the session dies, or the user closes Claude Code mid-interview:

1. Tell the user to reopen Claude Code from the wizard directory.
2. Claude Code will read this file and run the resume check at the top.
3. The staging file on disk contains all prior answers and the current progress state.
4. The wizard resumes from the last completed step.

Nothing is lost. The wizard is designed to be fully recoverable.

---

## Start here

If this is a fresh session with no prior wizard state detected: open `wizard/interview/00_env_check.md` and begin.
