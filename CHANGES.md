# Wizard Changes — Public Release Notes

This file is the canonical public release-notes + provenance manifest for the `wizard/` subtree distributed via the public `pantheon-mark/agent-wizard` repository.

Each entry records:

- A short public-facing change note
- `Source-Meta-Commit:` — the commit SHA in the private build repo at the moment of publication
- The public repo commit SHA after the publication is complete (filled in after subtree push)

Entries appear newest-first.

---

## Standing corrections

Sentences in the dated entries below are the record of what was said at the time and are **never
edited**. Where a later change made one of them untrue, the correction is recorded here, with the
date it was made and the wording it corrects, so a reader who finds the old sentence can see that
it has been overtaken rather than discovering it the hard way.

### 2026-12-30 — the usual update command replaces a start-up script you edited, and does not ask first

**Corrects:** the `v0.28.0` entry, which says that if you changed a model yourself *"you are asked first"* and
that the update *"changes nothing until you confirm by adding `--ack`."*

**What is true.** That is how `wizard upgrade --apply` behaves. The command your assistant normally uses,
`wizard self-upgrade --apply`, does not stop. It replaces the start-up scripts you have edited, after saving
your versions in `.wizard/backups/`, and lists every file it replaced. It has always worked this way; the
`v0.28.0` entry described it wrongly.

**What to do.** If you have changed one of these scripts for any reason other than its model, ask your
assistant to show you the preview before updating. The preview names each file you have edited.

**Fixed later the same day:** the usual command now stops and asks. See the entry below, *"an update now asks
before replacing a file you edited"*.

### 2026-12-30 — a project whose switched-off capabilities are all your own decision no longer reads red forever

**Corrects:** the `v0.25.0` and `v0.26.0` entries, which both say a project whose every capability is
switched off *"reports overall red, permanently"*, and that *"no action you can take clears it."*

**What is true now (from `v0.27.0`).** Once you have decided to leave a capability off, it no longer
holds the project red. Your system names it whenever it says nothing needs you. A capability that is
off and still waiting on your decision holds the project red exactly as before.

**Also corrects:** the `v0.26.0` entry's statement that a capability asking to earn your approval back
*"is no longer offered the 'leave it off' option."* It is offered again, because the conflict that
choosing it can create is now one you can settle.

### 2026-08-23 — a capped test on your real data now needs your approval FIRST

**Corrects:** the `v0.10.1` entry of 2026-07-05, which reads *"it can now safely test it two new
ways **before you accept it** — a small, capped batch on your real data (with a proven undo path),
or a preview run that changes nothing at all."*

**What is true now.** The **preview run that changes nothing** is unchanged and still needs no
approval. The **small, capped batch on your real data** does: it writes to your real records, and
a capped batch of real writes is still real writes. It now requires the capability to be approved,
exactly as an ordinary live change does.

**What this does not change.** A capped batch is still **capped** — the limit and your per-item
approval bound it, and that bound is why it stays available at all rather than being withdrawn.
The way to earn approval is unchanged and it is the supervised undo-and-put-back run, which is the
route that was always intended to come first.

**Why the correction rather than an edit.** The original sentence was true when it was published,
and this file is the record of what your system told you. Rewriting it would remove the evidence
that the behaviour changed.

---

## 2026-12-30 — you can now finish setting up a new project, and an update now asks before replacing a file you edited (wizard tool only; no new version)

**Public-facing change:** Two fixes to the wizard tool itself.

- **Setting up a new project works from start to finish.** If you installed the wizard the way the manual describes, you could answer every question and then the last step, which creates your project, stopped with "registry not found". Your answers were saved and nothing was lost. That step now works. If this happened to you, update the wizard (`cd ~/agent-wizard`, then `git pull`), start it again the same way as before, and it picks up from your saved answers.
- **An update asks before it replaces a file you edited.** The command your assistant uses to update your system replaced start-up scripts you had edited without asking. It now stops first and changes none of your files. It lists every edited file it would replace, with the lines you changed, so you can decide. If you agree, your assistant runs the same command with `--ack` added, and your versions are backed up before they are replaced.
- **You are not asked when there is nothing to lose.** If your edit already matches what the update would install, it goes ahead.

You get this with your next update. Even if your wizard tool is older, the update refreshes the tool first, so the new one does the asking.

`Source-Meta-Commit:` `PENDING` (private build repo) · public repo commit `PENDING`

---

## 2026-12-30 — your system moves to the current Claude models, and your agents move with it (v0.28.0)

**Public-facing change:** This release is about which Claude models your system runs on.

- **Current models.** Your sessions and your hardest work use Opus 5.6, everyday work uses Sonnet 5.6, and quick jobs use Haiku 5.5. The version before this one still shipped older models.
- **Your agents now move too.** Each agent has its own start-up script that names a model. Until now an update could change the model your sessions start on, but it left every agent on the model it had the day your project was created, whatever version you updated to. From this version on, an update moves each agent to the current model for the kind of work it does.
- **This works whatever your agents are called.** Updates recognised agent files by a fixed list of names. If your agents had other names, their scripts and instructions were skipped by every update, and the update still reported that it had been applied. Updates now use the list of agents recorded in your own project, and this one brings any skipped files up to date.
- **An agent you have removed stays removed.** If you had deleted an agent's files, an update could refuse to run at all and offer you no way past it. It now leaves the agent out, says which files are missing, and carries on.
- **If you changed a model yourself, you are asked first.** The update stops, names the file, and changes nothing until you confirm by adding `--ack`. Your version is backed up before it is replaced.
- **A check now stands behind this.** A new version can no longer be published until its models have been confirmed as current within the last week.

**Before you update:** keep Claude Code itself up to date by running `claude update`. Older versions do not know these models. Some run Opus 5.6 with a much smaller working memory than it really has.

**Still open, said rather than implied closed:**

- **A scheduled job you have already set up keeps its old model.** The update corrects the scheduled command shown in `agents/cron/cron_config.md` and saves it for you to look at. It cannot change the job on your computer. Ask your assistant to update the job if you have one.
- **Your update may report "partly applied".** Your system never overwrites records or files that are yours, and it reports the update as partly applied when it leaves one alone. It names each one.
- **An agent you added yourself after setup is not covered.** Updates know the agents recorded when your project was created. Change the model in the script of any agent you added later.

This is a reliability fix (`v0.28.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.27.0`. Enforcement ceiling unchanged: build-time checks plus your own approval, never a runtime sandbox. A backup is taken before anything is written, and your data, rules, credentials, logs and approvals are not touched.

`Source-Meta-Commit:` `e8e445e` (private build repo; cut `a5d0f72`) · public repo commit `be29028`

---

## 2026-12-30 — the files an update leaves for you to look at are now safe to act on (update tool only; no new version)

**Public-facing change:** When an update keeps your version of a file, it saves the new version in a review folder. Two things about that folder were wrong.

- **The saved new version now contains only the new version.** Some of those files opened with an eight-line note inside the file itself. If you copied the file into place, the note went with it, and your system still saw the file as not matching.
- **The advice now sits beside the files, and is specific to each one.** The folder has a `READ_ME_FIRST.md` that says, for every file, whether taking the whole new version would remove or change anything of yours, and how many lines. This matters most for files holding settings you filled in: the new version of those can carry blanks where your settings are.

This arrives with the update tool itself, so you get it the next time you update; there is nothing separate to install. Folders left by earlier updates are not changed. If you have one, do not replace your file with a saved version whole: look at the `.diff` beside it, or ask your assistant to go through it with you.

`Source-Meta-Commit:` `1973f51` (private build repo) · public repo commit `3d2f533`

---

## 2026-12-30 — when you have given two opposite answers about a capability, you can now settle it, and a project where nothing needs you can say so (v0.27.0)

**Public-facing change:** This release is about your own answers: letting you settle them, and not raising an alarm over something you have already decided.

- **Two opposite answers can now be settled.** If you asked for a switched-off capability back and later decided to leave it off, or the other way round, your system noticed both and left you stuck. The command it printed to settle it could not run, and one part of its report said the matter was settled while another said it was not. You are now shown both of your answers, with their dates and your own words, and a complete command for each. You choose which one stands.
- **It never chooses for you.** Your system shows you which answer came later. It does not assume the later one is what you meant. If you answer again afterwards, the question reopens.
- **You can still change your mind after asking for something back.** Asking for a capability back used to take away the choice to leave it off. That choice stays available, and taking it asks you to confirm once.
- **Recording an answer no longer claims more than it did.** If an opposite answer is on file, or your system cannot confirm which answer stands, it now says so instead of telling you the matter is settled.
- **Your system can say that nothing needs you.** A project could read red forever over things you had already dealt with: a capability you chose to leave off, a file whose risk you accepted, or a test file with nothing found that runs it. Those no longer hold it red, and it names every one of them each time it says nothing needs you. Anything still waiting on you, and anything it cannot read, holds it red as before.
- **A stricter check before calling a test file unused.** Your system now also looks for scripts, scheduled jobs, session hooks and programs in your project that could run it.
- **Three warnings at the start of every session are gone.** Three permission rules were written in a form that is never matched. They protected nothing, and the three rules that do the protecting are unchanged.
- **A claim about your update source now matches the protection.** Your assistant's file-editing tools are blocked from changing where your updates come from. That does not cover a command run in a shell, and the guide now says so and tells you to decline one.

**Still open, said rather than implied closed:**

- **This release does not switch anything on.** The supervised test run needed to earn an approval back is still not available. If you ask for a capability back, your answer is recorded and the capability stays off.
- **The note inside an existing project's update-source file keeps its old wording,** because an update never rewrites that file. The guide beside it is updated.
- **Your system can only look for what runs a test file inside your project.** Something outside the project that runs one is not visible to it, so it reports what it found and does not promise that nothing could.
- **Your update may report "partly applied".** Your system never overwrites records or files that are yours, and it reports the update as partly applied when it leaves one alone. It names each one.

This is a safety fix (`v0.27.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.26.0`. Enforcement ceiling unchanged: build-time checks plus your own approval, never a runtime sandbox. A backup is taken before anything is written, and your data, rules, credentials, logs and approvals are not touched.

`Source-Meta-Commit:` `2d518f0` (private build repo; merge `b342aa3`) · public repo commit `951c059`

---

## 2026-12-29 — internal: one of the wizard's own self-tests no longer fails at random (no operator-facing change)

**Public-facing change:** none — this changes a test only, with no effect on what you see, what you do, or the system the wizard builds.

- One self-test builds a throwaway copy of the wizard and copies it again straight away. Newer versions of git tidy up in the background just after a save, and could remove files while that copy was still being made, so the test failed for a reason unrelated to the wizard. The test now switches that tidying off in its throwaway copy.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

`Source-Meta-Commit:` `10abf8e` (private build repo; test fix `38cbaeb`) · public repo commit `f294e05`

---

## 2026-08-23 — your system now keeps one durable record of why each capability is switched off, and works the reason out from that capability's own pause record rather than from a related item that merely mentions it (v0.26.0)

**Public-facing change:** This release is about one thing, and it decides what your system offers you. When a capability is switched off, *why* it is off matters: a capability whose code needs repair needs a different answer from one that is simply waiting for your approval again. Until now those two were recorded in separate places with nothing joining them, so your system could read one as the other.

- **The reason is now read from the capability's own pause record.** When your system switched a capability off it wrote a pause record saying so — and, where the cause was a problem found in the code, that record also captured what was found. Your system was not reading any of that. It was instead looking up the capability in your pending list and taking whichever reason it found there. That list says the capability *has* something outstanding; it never says the pause was caused by it. The two genuinely come apart, because a problem found in the code can be resolved on the list while the pause record still carries the evidence of it. Your system now reads the pause record itself.
- **Why that is a safety change and not tidying.** "Waiting for your approval" is the one reason a supervised try-out is allowed to settle — that is exactly what a try-out re-earns. "The code has a problem we found" must never be settled that way. Reading the first where the truth was the second would have let a real write to your outside system go ahead against code already known to be faulty. That is now prevented on the path your system actually uses.
- **A reason that cannot be established now holds, instead of resolving itself the convenient way.** If a pause record does not say why, your system records that it does not know — and *does not know* keeps the capability off. It will not quietly turn an unknown or a code problem into "just needs approving again", which is the one reading that would let it proceed. Nothing about this is a guess in your favour.
- **Your own decisions are recorded once, and stop being raised at you.** If you have already said you want a capability left switched off, that is now written down in one place and read from one place. You should stop being asked again about something you have answered. Relatedly, a capability that is actively asking to earn your approval back is no longer offered the "leave it off" option at the same moment — those are opposite situations and were sharing one presentation.
- **Records that protect you are harder to lose.** Records your system writes about safety and approvals are now pushed all the way to disk before being treated as written. Previously one could be reported as saved while still only in memory, so a shutdown at the wrong instant could lose it. Nothing you do changes; the protection is simply more durable.
- **A timing problem was closed.** Two things happening at once — a status check while an approval is being recorded, say — could interleave and leave a record half-written. That was reproduced rather than guessed at, and it is now prevented.
- **Your session start-up script now launches at the current model generation and the higher reasoning setting.** It had fallen two generations behind. This one matters for a reason worth stating plainly: **editing that file in your own project does not stick.** It is a delivered file, rewritten from this bundle on every update, so an update is the only way this fix can reach you.

- **An update can now reach a project that has been running for a while — and this one could not, until now.** When your system installs an update it rebuilds its delivered files and checks the result against what it recorded when those files were first written for you. Some of the material it rebuilds from used to live outside the version being installed, in a shared place that gets maintained over time. So maintaining that shared material quietly changed what your *already-installed* version rebuilt to, the check stopped matching, and the update refused — correctly, but with nothing you could do about it and no way forward named. **Each version now carries its own copy of that material and reads its own copy**, and the shared place has been put back to the state it was in when your project recorded its files. Versions released before this change read the shared place exactly as they always did. Nothing about your project changes; the update simply completes instead of stopping.

**Still open, said rather than implied closed:**

- **Your update will report "partly applied", and here that is expected rather than a failure.** One of the files your system keeps is the record of which capabilities you have accepted. That record is yours, and an update will not overwrite it. Because one file is deliberately left alone, the result is reported as *partly* applied rather than fully applied — everything else lands. Whether leaving that one file untouched has any effect you would notice has **not** been measured, which is why it is said here instead of glossed over. If you see "partly applied" on this update, that is the reason.
- **The reproducibility fix above does not cover everything it could.** Your delivered files are rebuilt partly from material that now travels with each version, and partly by the program itself. Only the material has been pinned to the version. If the program's own rebuilding logic changes in a future release, the same kind of mismatch could return. Closing that is a separate, later piece of work, and it is not done.
- **This release does not switch anything back on.** A capability that is off stays off. What changes is that the reason is now right, and the way forward you are offered follows from the right reason.
- **A capability held because its code has a problem still needs that repair.** Reading the reason correctly does not perform it.
- **The single durable record is not yet the sole authority.** For now your system still consults both it and the older pause records together, and refuses if either says a capability is held. Making the new record the only one consulted is deliberately a later release: it should not be the same update that first ships the record, so that the record has been in real use before anything depends on it alone.
- **A decision you make to leave a capability off is still an ending, not a route back.** That is unchanged from the last release.
- **A project whose every capability is switched off still reports overall red, permanently**, and no action you can take clears it. That is one status expressed twice, and the switched-off part is deliberate.
- **A pause is still recorded per kind of operation** rather than per capability, so it can hold more than the one capability that caused it. That coarseness is deliberate.

This is a safety fix (`v0.26.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.25.0`. Enforcement ceiling unchanged: build-time checks plus your own approval, never a runtime sandbox. A backup is taken before anything is written, and your data, rules, credentials, logs and approvals are not touched.

`Source-Meta-Commit:` `b3124c6` (private build repo; merge `43482ea`) · public repo commit `fe91d0f`

---

## 2026-08-17 — a capability that was switched off and waiting can now be settled instead of sitting on your list forever, and an ordinary live write can no longer wear a supervised trial's name (v0.25.0)

**Public-facing change:** This release is about two things. What a capability must provide is now written down in one place and read by one reader, and a capability that is switched off and waiting is now something you can *settle* rather than something you are stuck with.

- **The ending you did not have.** A capability that was switched off and queued for a rebuild sat on your list with no way out available to you: the step it named was to approve it again, and approving it again was the very thing the switch-off was preventing. You can now record a decision to leave it off for good. That **settles** its queue entry — the entry itself stays on file, because it is the record of why the capability is off — takes it off your project's pending list, and stops it being raised at you every session. **It does not switch the capability back on**, and this release does not pretend otherwise — the deny marker stays, visibly, and a fresh trial and a fresh approval are still what would remove it. Your decision is matched against a snapshot of what was actually authorised, so it cannot be recorded against something that changed in the meantime.
- **A pause now lifts only on proven repair.** Whether a switched-off capability may be switched back on used to ride on whether it had been approved. It now rides on every reason the switch-off *itself recorded* having been positively re-checked and found resolved. A reason that could not be evaluated, that is missing, or that could not be read keeps the capability off — a general "it compiles and looks clean" is not the test. And lifting a pause does not grant approval: the capability lands switched off *and* unapproved, with approval still the only route to live use.
- **A new check before a capability may be tried out.** Your project now also asks whether it holds a record that the capability provides the step your project calls to work out what to change. Your project **reads** that record; it does not work the answer out itself. Nothing recorded, a record that cannot be read, one that is damaged, one that no longer matches the code on disk, and one that does not mention the capability are five different answers with five different fix steps — and not one of them is treated as a pass. The record is tied to the capability's own identity, to the exact bytes of its code, and to the exact bytes of the file that runs capabilities, so **editing your capability retires its record immediately.** That is deliberate: a yes written last week about code that has since changed is worse than no yes at all. In the ordinary case the fix step is a re-run you can ask for yourself, and it does not need a newer version to exist.
- **An ordinary write can no longer wear a trial's name.** The undo-and-put-back step used to be a label, so an ordinary live write that named it was allowed through while carrying none of a supervised trial's records, limits or obligations. Naming it on an ordinary write is now refused. A permission granted for one attempt is also good for that one attempt only: it carries an identity your project mints, it is used up against a record on disk, and no ready-to-run plan reaches the ordinary executor on its own.
- **What your system says about itself is more honest.** A capability you decided to leave off is now reported separately from one that is still waiting on you, and the exact command that records such a decision is carried with it rather than composed. A decided capability is no longer quietly dropped out of the list of problems, which would have bought it an all-clear it had not earned. The refusal for a switched-off kind of operation no longer welds two facts into one sentence: it names the condition, and the way out is given where the information that makes it true actually exists — one entry for every switched-off capability, never a general remark that could be read as "nothing to do."
- **Your project's own guidance was updated to match.** Its session-start instructions and three of its skills now separate "something is waiting on you" from "something is simply off because you decided that," and say plainly that whether a switched-off capability can come back depends on *why* it is off and must be read from that capability's own entry rather than promised or ruled out in general.
- **Your existing records are not rewritten.** Nothing in this release edits a record of what your system already did.

**This release raises the minimum toolkit version, and the reason is the same split as the last one.** The reader of that compatibility record travels in this bundle; the step that **writes** the record travels with the toolkit, and nothing inside a project computes that answer for itself. An older toolkit would therefore receive the reader with nothing to read, and every capability would be refused with no record for any of them. Raising the floor is what makes an out-of-date toolkit refuse the update and say so, rather than deliver one half without the other. If your toolkit is older, update it first; nothing is written in the meantime — and that refusal is the protection working, not a fault.

**Still open, said rather than implied closed:**

- Deciding to leave a capability off is an **ending, not a route back to working.** There is still no way to make a switched-off capability runnable again, because that needs the pause to lift while approval is still absent, and that is not in this release.
- A project whose every capability is switched off reports overall **red, permanently**, and no action you can take clears it. That is one status expressed twice, and the switched-off part of it is deliberate.
- A pause is recorded per *kind of operation* rather than per capability, so it can hold more than the one capability that caused it. That coarseness is deliberate.
- A toolkit running an older Python than your own capability's code may be **unable to read that capability** and will record it as not compatible for that reason. Refusing is the safe direction, but the wording does not distinguish that cause and no instructed step clears it.

This is a safety fix (`v0.25.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.24.0`. Enforcement ceiling unchanged: build-time checks plus your own approval, never a runtime sandbox.

`Source-Meta-Commit:` `db0d4a9` (private build repo; merge `c9538fa`) · public repo commit `74f323b`

---

## 2026-08-09 — a capability whose outside system is named differently from the capability itself now works, and the count of how much of an approved run has been used can no longer be chosen by the operation being checked (v0.24.0)

**Public-facing change:** A reliability release with one fix you may have been waiting for and one you could not have seen. The first: whether your approval covers an operation is now decided from the capability's own declared identity. The second: the running count of how much of an approved run's allowance has already been set aside is no longer selected by a name the operation itself carries, and a count that cannot be trusted now stops the run instead of reading as "nothing used yet."

- **The stuck capability named as still open in the last release is fixed.** Until now, deciding whether your approval covered an operation compared the *capability's own name* against the *name of the outside system it writes to*. When those two differ — which is normal — they never matched, so the capability could be switched on correctly and still have **every** live write refused, with nothing you could do to it to make them match. Approval coverage is now decided from the capability's own declared identity instead. If you have a capability in that state, this release is what unsticks it.
- **An approval granted to one capability can no longer be used by another.** The old comparison could be satisfied by a name that was not the running capability's, so an approval — and the limit that came with it — could be picked up by something it was never granted to. That is closed on both the capability's identifier and its free-form display name.
- **A capability must now name the outside system it says it works on, and an operation naming a different one is refused.** Silence refuses too: if nothing states which outside system the running capability writes to, the write is refused rather than checked against the wrong permission. The value is taken from the capability's own declaration, never from the operation being checked — otherwise the check would be comparing something to its own answer.
- **The allowance count is no longer something an operation can split.** The running count used to be filed under a name the operation carried, so an operation naming something new got a fresh count starting at zero — a limit enforced against a number the thing being limited could choose. There is now one count per approved run, identified from that run's own verified details, and one operation moves it once.
- **A count that cannot be read now stops the run instead of reading as zero.** A stored count that is unreadable, damaged, in a format this version does not recognise, or belonging to a different run is now refused, rather than treated as "nothing has been used." A record that is simply *absent* is still the honest zero — nothing has been set aside yet. **Read this with its limit, because the limit is real:** this is the behaviour of the reader that arrives *with this version*. A project still running an earlier released version keeps that version's more permissive reader, and **there is no delivery channel capable of retroactively protecting immutable, unupdated code.** A project that never takes an update stays on the old behaviour, and nothing about this release changes that.
- **Your existing records are not rewritten.** Counts already on disk in the earlier format are left byte-for-byte untouched and are still read for history. Nothing about this release edits a record of what your system already did.
- **An update now refuses to replace your project's safety library underneath a run that is still open**, and it checks this *before* the first file is written, on both update paths. "Still open" means the run can still spend: its record is on disk, approved, budgeted, and not finished. Nothing passes on a guess — an update proceeds only on a positive finding (there is no count to carry, or the count reads cleanly in the current format); an unreadable record, an unreadable folder, or a format this version does not recognise all stop the update and name what to do about it. A run that can no longer spend is not treated as open, and the fence says so rather than claiming the run finished.
- **Health reporting now attributes a run's history from the record's own declared details** rather than by splitting a name out of the count's filing key — which, on a real project, matched neither the capability nor its name and so attributed nothing. Whether attribution resolves or not does not change any safety decision; it only changes how specifically the system can describe what it found.

**Two things the system used to say that were not true, now corrected:**

- **"Already applied under this run" now says "set aside."** The number shown counts what was *reserved* for a run, not what actually reached the outside world — and after a later refusal the reservation is deliberately left in place, because over-counting is the safe direction for a limit. Real projects have runs showing an amount set aside with nothing applied at all. The wording now matches the number.
- **The records under `security/` are NOT regenerated as the system operates.** They were described that way and they are not. They are your system's own memory of what you approved and of how much of an approved run's allowance has been used, nothing rebuilds them, and they are not in git. Deleting one, or putting an older copy of one back, hands back allowance that has already been used — and nothing in the system can tell that happened. Your project's own guidance now says this in place, says the system will never offer either as a routine tidy-up, and is honest that this is a rule the agents follow rather than a lock: nothing stops those files being changed from outside the system.

**Also added to your project's operating guidance:** a plain statement that everything it describes is code living in *your* project, so a newer release cannot reach back and change it — an improvement gets to your project only when your project's own code is refreshed, and an available update is therefore raised as its own item rather than folded into something else.

**Still open, named here rather than implied fixed:** an operation that names the system's own stand-in copy area is still treated as a copy even when it was explicitly asked to run live, and that route carries no limit and keeps no count — pre-existing, unchanged and not widened by this release; the requirement that a live run's count be kept somewhere that survives the program exiting does not extend to a bounded test against the live system, which is deliberate for the trial path and is why a trial's limit covers that one approved trial only; a bounded trial can finish through the sanctioned route leaving nothing on disk naming the capability it ran for; and the rule that an unattributable count may only be used for decisions that can never loosen anything is written down and checked by nothing today, because no current path can produce that state.

This is a reliability fix (`v0.24.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.23.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `cd6bde4` (private build repo; merge `d8b3da7`) · public repo commit `4c1724d`

---

## 2026-08-04 — you can now produce the proof that switching a capability on requires, and every state that holds something up names its own way out (v0.23.0)

**Public-facing change:** A reliability release that closes two situations you could get into and not get out of. Switching a capability on has always required a proof that it can make its change on the real system and put it back. Until now nothing you could run produced that proof — so a capability could be set up correctly and never become switchable. You can now run a single trial that produces it.

- **A trial run.** You can now run one operation, once, as a trial: a real change to your real system, made and then put straight back. Here is what a trial does. It refuses up front anything it cannot establish from what that operation's own adapter declares about itself — silence is a refusal, never a pass. It requires your approval on the command. **For an operation your system gates** — one classed as impossible to undo, as running unattended on a schedule, or as touching sensitive data, and any operation carrying no risk contract at all, which is treated as the most protected of those — a trial requires a limit on how much that operation may touch, refuses to run without one, and counts what it uses against it; that count covers this one approved trial and is not a lifetime running total. **That does not cover every operation.** In particular, one whose contract classes its changes as reversible, and which does not separately require an approved phase, is not gated here, and a trial of it enforces no limit at all. Reversible is what that setting defaults to, so it is worth knowing which classification an operation carries before leaning on a trial's limit. What the trial is about to do is written and flushed to disk *before* the change is attempted: once that record exists, an interruption at any later instant leaves a durable record that can be found again, and before it exists an interruption leaves nothing changed and no record — nothing was changed, and there is nothing to find. And it writes the proof **only** if it observed the whole round trip — the change landing, and the state coming back — and writes nothing at all otherwise. **A trial passing tells you this operation can be made and put back. It does not tell you that a later live run will be permitted.**
- **Every state that holds something up now names its own way out, in one place.** Each such state is paired with the exact instruction and the exact command that clears it — or is written down, in plain language, as deliberately needing no action. A state that is in neither list now fails the build instead of shipping silently. And a unit left needing recovery can be cleared, once the system has looked at the state that unit was actually left in rather than assuming it.
- **Acknowledging a risk is now limited to an explicit list of the states that qualify**, instead of a list of the ones that do not. A state added later therefore cannot become acknowledgeable just by not being excluded.
- **You can now mark a recorded acceptance repudiated.** If a consent record was written that you do not stand behind, saying so switches that capability back off and queues it for a fresh trial — rather than leaving live permission standing behind a record you no longer trust.
- **A job that has quietly stopped producing output becomes visible.** When a paused wrapper's guard stops a scheduled run, that moment is now recorded. (This records the guard *stopping* a run. It does not detect a guard that fails to stop one.)
- **Two new build-time checks.** One flags a file that hard-codes your own confirmation instead of asking you. The other flags a repair instruction hand-written into the surface that displays it, rather than coming from the single place those instructions are defined — which is how two surfaces came to tell you different things about the same problem.
- **One behaviour deliberately changed, and it can re-block something you had already cleared.** A recorded risk-acceptance is now honoured **only** for a file that genuinely cannot be rebuilt automatically. Before this version, such a record was honoured for *any* flagged file — including one the rebuild flow could have fixed — so recording the acceptance took that file off the blocked list and its rebuild never had to happen. That was the defect. After this upgrade a record of that second kind stops counting: the file it names goes back to being blocked and shown as needing a rebuild, **and nothing tells you that a record you made has become inert.** If a file reappears as blocked after this upgrade, that is why. Records against files that genuinely need a person are unaffected.
- **Upgrading in one step works from `v0.6.9` and later.** A system still on `v0.3.0`–`v0.6.8` cannot reach this version in a single step and must be brought to `v0.6.9` or later first.

**Stated as declared, not proven — deliberately, because the difference matters:**

- Whether an adapter's undo is safe to repeat is a **declaration the system reads**, not a property it can verify.
- Recovery may issue a write that changes nothing. Restoring a value to what it already is remains a real call to the outside service, and it is the safer outcome than leaving a change that may or may not have landed.
- The upgrade step that adds the new undo declaration to an adapter you or your assistant wrote sets it to the **safe** value, never to "yes." Only a person — or an assistant that has read the code — may change it.

**Still open, named here rather than implied fixed:** if the outside system a capability writes to is named differently from the capability's own name, that capability can be switched on and still have **every** live write refused — the check that decides whether your approval covers an operation compares the capability's own name against the name of the outside system, so the two never match and there is nothing you can do to that capability to make them match; a retrial item's next step exists on disk and in the skills but is not printed by any surface; a paused hand-rolled writer's pair of marker files has a written route out but no single command that performs it; and a wrapper's guard is recognised by what it looks like, which does not establish that it will fire.

This is a reliability fix (`v0.23.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.22.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `6736e6a` (private build repo; merge `e4bdd7c`) · public repo commit `4a0bcab`

---

## 2026-07-27 — a project named before today's rules now works, an upgrade never blames the wrong file, and its notices always name the exact file involved (v0.22.0)

**Public-facing change:** A reliability release. Your capabilities' safe, read-only access is now found by what a file actually provides instead of by what it's called, and an upgrade's own notices — what changed, which file, and what you already decided about it — are more accurate and more specific.

- **Read-only access for a capability is now found by what a file declares it provides, rather than by what the file is named.** Before this fix, that lookup expected an exact naming pattern; a project whose files were set up before that pattern existed could fail here even though everything needed was already in place. It now works correctly for that kind of project too.
- **If a capability's read-only file exists but what it declares cannot be read — for example, a registration written inside a function instead of at the top level — the message you get now names that exact file**, instead of the generic message telling you the capability itself needs to be rebuilt.
- **An upgrade's status notice now tells a test file apart from a file your system actually runs.** A test file is now told plainly that nothing in your running system uses it and there is nothing for you to do — it is no longer told, incorrectly, that its outside access was switched off and that it needs to be rebuilt.
- **That notice, and the summary printed when an upgrade finishes, now show each flagged file's full location, not just its name.** Two files that happen to share a name in different folders are no longer shown as if they were the same file.
- **When an upgrade cannot read what a file has registered, it now says so plainly and names that file**, instead of quietly pointing at a different, unrelated file as the cause. This is written into your pending-work list as its own item, so you know exactly which file needs attention and why.
- **After you record a decision to leave a flagged file exactly as it is, the notice now says plainly that this did not switch anything back on.** It only means that file stops holding up the rest of your system — nothing about it was quietly turned back on.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.22.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.21.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `9ec2a81` (private build repo; merge `5c15015`) · public repo commit `26be597`

---

## 2026-07-26 — a stuck capability's error message now names the actual fix, every upgrade honestly checks its own safety work, and a test-quality check is now correct on the Python version this wizard has you install (v0.21.0)

**Public-facing change:** A reliability fix for a misleading error message, a fix to the update tool itself so a safety check it runs can no longer be silently skipped, and a fix to a self-check on a capability's own tests.

- **When a capability of yours cannot yet look at your outside system in a safe, read-only way, the message you get now names the exact adapter that needs a read-only reader added to it**, and says plainly that rebuilding the capability will not fix this. Previously the message told you to rebuild the capability itself, which sent you in a circle: the capability was never the problem, and rebuilding it changed nothing.
- **The health check and turning a capability on now describe each blocking item honestly.** A file that genuinely needs to be rebuilt still gets that guidance. But something else recorded on the same list — for example, a safety check that itself could not finish — is now described in its own words, instead of being told, wrongly, to rebuild something that was never the writer at fault. What blocks is unchanged; only what is said about it got more honest.
- **The update tool itself now actually runs and records the safety check behind every upgrade**, closing a gap where that check — whether each of your capabilities can look at your outside system safely — could be silently skipped without anyone knowing, including you.
- **A self-check your system runs when you build or rebuild a capability — proving that capability's own tests would really catch a mistake — is now correct on Python 3.12**, the version this wizard recommends you install. Before this fix, if that capability's tests were not written in the required style, you got only a generic "your tests do not pass cleanly" message; now you always get the actionable guidance telling you to write them as the required kind of test, on every Python version this wizard supports.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.21.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.20.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `05e508e` (private build repo; merge `0d885b0`) · public repo commit `8ed7701`

---

## 2026-07-26 — a capability that must look before it proposes can now do so safely, and files that cannot be rebuilt automatically no longer leave you stuck (v0.20.0)

**Public-facing change:** A reliability fix that removes the one situation where your project could end up with no way forward.

- **A capability that needs to LOOK at your outside system before proposing changes can now do that through a safe, read-only path.** Previously there was no legitimate way for it to do so, which meant such a capability could neither be rebuilt nor switched on — and while it stayed flagged, nothing else in the project could be switched on either. The system now opens the read-only view itself and hands it to the capability, so the capability never handles a connection or a password of its own.
- **Files that are not part of your live setup no longer hold everything back.** The tests that ship alongside a capability, for example, are still listed for you, but they no longer block you from switching things on.
- **If a flagged file genuinely cannot be rebuilt automatically, the system now says so plainly instead of asking you to rebuild something that cannot be rebuilt.** That happens when the file also does something else you rely on — sending your daily email, say. You can then record that you accept the risk of leaving it as it is. Your decision is kept on file in your own words, stays visible in the health check, and is asked again the moment that file changes, so accepting a risk once never quietly covers a later change.
- **Everything that genuinely still needs fixing continues to block, exactly as before.** Nothing was loosened: a file that can be rebuilt still has to be rebuilt, and a file needing a person still blocks until you decide. The health check also still withholds the all-clear while anything at all is outstanding, even when it is no longer blocking — not blocking never means invisible.
- **Clearer rebuild guidance.** The rebuild instructions previously pointed at a tool location that never exists inside your project, described the order of rebuilding and switching back on backwards, and checked too narrow a view of your project's health. All three are corrected.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.20.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.19.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `f3e2f5c` (private build repo) · public repo commit `7e99531`

---

## 2026-07-25 — turning a capability on can no longer report a false all-clear around a hand-rolled writer that skips the safe write surface (v0.19.0)

**Public-facing change:** A reliability fix that closes a gap where a capability could be marked ready even though a hand-rolled file still wrote to your external world by a path that bypassed the safe, safety-gated write surface.

- **Turning a capability on now refuses to go live while any such bypass is still open**, and it names the exact file to rebuild — so nothing can be marked ready around an unrebuilt hand-rolled writer. Repair stays available the whole time the capability is paused.
- **Whenever a bypass like that exists anywhere in your project, the start-of-session health check and the completion check now report the whole project as not-normal / not-done and point you at the file(s) to fix** — and they fail safe (a check that can't be read is treated as blocking) rather than ever reporting a false all-clear.
- **Once you rebuild the flagged file through the safe write path, the block clears on its own** the next time the check runs — no extra step to un-stick it.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.19.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.18.0`. Enforcement ceiling unchanged.

`Source-Meta-Commit:` `db5ec28` (private build repo) · public repo commit `407154c`

---

## 2026-07-23 — safer, more reliable capability building: an always-paste-ready turn-on step, automatic third-party package handling, and clearer honesty about set-aside or duplicated capabilities (v0.18.0)

**Public-facing change:** Reliability improvements to how you build a capability, turn one on, and keep your system's records honest.

- **Turning a capability on now always gives you an exact, ready-to-paste next step when it can't work out the details on its own.** If more than one capability is waiting, it prints one complete command for each; if there's nothing to do, or the same capability was recorded twice, it says so plainly and points you at the safe way to fix it — it never asks you to edit or extend a command by hand.
- **When a capability's code needs a third-party software package, your system now resolves, pins, records, and installs it for you automatically**, the moment that code needs it and before it ever runs — you never run an install command or hand-edit a requirements file.
- **A capability that was set aside (paused) is no longer silently reused if its code has changed since**, until it has been reconciled — closing a path where stale set-aside code could quietly come back into use.
- **If the same capability is accidentally recorded twice, the start-of-session health check now tells you plainly** (it reports it, it does not act on it) so you can clean it up.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.18.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.17.0`.

`Source-Meta-Commit:` `2b94173` (private build repo) · public repo commit `28ba3f3`

---

## 2026-07-22 — honest capability health at the start of every session, and turning a capability on is now a single reliable command (v0.17.0)

**Public-facing change:** Improvements to how your system reports its own status and how you switch a capability on.

- **Your system now checks each capability's health at the start of every session and tells you plainly if one is switched off or a bulk job was interrupted.** It will not tell you everything is running normally when it isn't — the "all normal" message appears only when every capability is genuinely healthy.
- **Turning on a capability you've built or rebuilt is now a single short command**, instead of a longer, multi-line one that could break when pasted into the terminal.
- **When a batch of changes is larger than a single approval covers, your system now says so accurately** — it tells you up front that the work will take more than one approval, based on the real limit for that kind of change, rather than implying one approval covers all of it.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a reliability fix (`v0.17.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.16.0`.

`Source-Meta-Commit:` `193967f` (private build repo) · public repo commit `7847e28`

---

## 2026-07-22 — capability code can no longer reach the bulk-write engine's internals directly, and upgrades now catch more pre-existing custom code that needs migrating (v0.16.0)

**Public-facing change:** A structural safety tightening under the hood, plus a broader upgrade-time check.

- **Your system now prevents capability code from reaching the bulk-write engine's internal parts directly — it must go through the approved interface.** Any other internal import is refused rather than silently allowed, closing off a way a capability could have bypassed the safe, approved path for writing in bulk.
- **Upgrades now detect a wider range of pre-existing custom code that needs migrating to stay safe**, so code that legitimately relies on internal wiring — added before this check existed — is recognized correctly instead of being mistaken for a new violation.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a safety fix (`v0.16.0`, minor-additive, emitted-lib-only, operator-explicit as always). Foundation documents are byte-identical to `v0.15.0`.

`Source-Meta-Commit:` `e662542` (private build repo) · public repo commit `d34c42a`

---

## 2026-07-20 — safer bulk-run resume, honest capability-test proof, and a privacy-safe audit record (v0.15.0)

**Public-facing change:** Five improvements to how your system handles a large batch of changes, tests a new capability, and keeps a record of what it did.

- **If a big batch of writes gets interrupted, it now safely picks back up from exactly where it stopped**, using the one approval you already gave — it will never restart from scratch, silently skip pieces, or ask you to approve the same batch again.
- **Building a new capability now proves, as a standard check, that its own tests would actually catch a real mistake** and do not depend on unrelated leftover state from an earlier run; approving a capability also tidies up any leftover internal marker, and a naming mix-up between something you've only described and something you've actually built is now caught and reported plainly.
- **Finishing an approval that had a related pending task now also completes that task**, and a capability an update safely paused can be brought back through the same guided build-and-approve flow used for a new one.
- **You can now ask your system at any time exactly what a bulk run wrote and what is recoverable**, and a short list of routine, read-only checks no longer interrupts you for permission every time (anything that writes anywhere still always asks first).
- **A privacy-safe, saved summary of each bulk run — with no raw personal data in it — now proves what happened and that you approved it**, and a run's outcome is always described from exactly what happened, never rounded up to "done" if it wasn't.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a safety fix (`v0.15.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.14.0`.

`Source-Meta-Commit:` `4a6951f` (private build repo) · public repo commit `4cc6ca9`

---

## 2026-07-18 — your approval always matches what a capability currently does, plus a deeper self-check before a new capability's first live run (v0.14.0)

**Public-facing change:** Three additions under the hood, plus a deeper self-check before any new capability goes live.

- **Your system now checks that a capability's name, its file, and its internal record all agree with each other** before it lets you approve, run, or trust it — so a capability that was accidentally set up under a mismatched name is caught before it can cause confusion, not after.
- **If a capability's own code changes — through a rebuild, or because an earlier update retired something it depended on — your system now recognizes that its prior approval no longer applies** and asks you to re-approve it before it runs again, instead of quietly trusting an approval that no longer matches what the capability actually does.
- **Building a new capability now runs an additional, deterministic self-check before its first live trial**, catching a class of test-quality problems (tests that would not actually have caught a real mistake) before you ever see the capability run for real.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a safety fix (`v0.14.0`, minor-additive, operator-explicit as always). Foundation documents are byte-identical to `v0.13.1`.

`Source-Meta-Commit:` `46b27d8` (private build repo) · public repo commit `6bf5a55`

---

## 2026-07-15 — an upgrade won't invite you back into a capability that can't run, and applying an update always asks you first (v0.13.1)

**Public-facing change:** A safety fix around your own capabilities and around updates themselves.

- **An upgrade now also checks capabilities you added yourself.** Before, the safety check that runs during an update looked only at the parts your system shipped with. Now it also checks a capability you added — so if one of those can no longer run (for example, because an earlier update retired something it depended on), the update catches it and does not invite you back into it; instead it tells you plainly what needs fixing before you resume.
- **Applying an update always requires your own separate, explicit "yes."** Asking to see what's new, or getting a notice that an update is available, never applies anything by itself — those are information only, and they always return you to the choice of whether to apply.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a safety fix (`v0.13.1`, operator-explicit as always). Foundation documents are byte-identical to `v0.13.0`.

`Source-Meta-Commit:` `01fbba7` (private build repo) · public repo commit `5062483`

---

## 2026-07-15 — an update keeps your scripts able to run, even across a git-tracked project (toolkit fix, no version change)

**Public-facing change:** A follow-on to the July 14 "executable permission" fix. That fix restored a script's "run" permission on disk, but if your system project is tracked in git, git itself also records whether a file is executable — and the update tool wasn't updating that git-tracked record, only the file on disk. The update tool now sets both the disk permission and the git-tracked record together on every apply, so a script stays runnable through a commit, a checkout on another machine, or a fresh clone — not just in the copy already sitting on disk.

- This is a tool fix, so it carries no foundation-bundle version change; every released bundle is untouched.

`Source-Meta-Commit:` `01fbba7` (private build repo) · public repo commit `5062483`

---

## 2026-07-14 — an update no longer removes a script's ability to run (toolkit fix, no version change)

**Public-facing change:** A fix to the update tool itself (delivered via `wizard self-update`, not a bundle version). Previously, applying an update could quietly strip the "executable" permission from your system's shell scripts — so a command like `./start-session.sh` would afterward fail with "permission denied." The update tool now sets every managed file's permissions from the delivered contract on each apply — both for files it delivers and for files already on disk — so a script that should be runnable is made runnable again, even if an earlier update had stripped it.

- If your `start-session.sh` (or any system script) currently says "permission denied," updating the tool (`wizard self-update`) and then applying your next update restores it automatically — no manual fix needed.
- This is a tool fix, so it carries no foundation-bundle version change; every released bundle is untouched.

`Source-Meta-Commit:` `ee9b85c` (private build repo) · public repo commit `f7f52af`

---

## 2026-07-14 — the everyday steps around a capability are easier and more honest (v0.13.0)

**Public-facing change:** A set of operability improvements so the parts of a build you actually touch — turning a capability on, deciding what to keep, running things on a schedule, and setting up access — stay inside reach for a non-technical operator.

- **Turning a capability on just works.** The one command that records your "yes, turn it on" now loads everything it needs by itself. Before, that step could stop and ask for hand-written code; now it runs exactly as written.
- **You get help deciding, not just deleting.** When a capability sorts through a lot of items, your system now shows them grouped and de-duplicated — the clean ones, the mixed ones itemized, and the ones to review with the reason they were kept — so you can decide what to keep, and it acts on exactly the set you reviewed.
- **Scheduled jobs have a safe "check" mode.** A job that runs on a schedule can now be run in a check-only mode that plans and reports without sending or changing anything, and an unrecognized option makes it stop rather than quietly run for real.
- **A paused job tells you the truth.** When an update pauses a capability, the notice no longer promises that your summaries and alerts "keep running" unless a genuinely separate read-only path was checked to still be working — if reading and writing shared one job, it says plainly that those are paused too.
- **Access problems surface early and in plain language.** A permission that hasn't been proven is shown as "granted, not yet exercised," not "verified"; a missing permission is caught before a live trial (not during one), with one clear step to fix and a place to pick back up; and a login failure prints one plain sentence, never a wall of technical error text.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a feature addition (`v0.13.0`, operator-explicit as always). Foundation documents are byte-identical to `v0.12.0`.

`Source-Meta-Commit:` `2a762b3` (private build repo) · public repo commit `747c887`

---

## 2026-07-13 — bulk actions are now bounded and verified as a whole run (v0.12.0)

**Public-facing change:** One addition under the hood: a run-level safety envelope for bulk actions. When a capability acts on many things at once, your system now bounds and verifies the whole run — not just each single action.

- **One running ledger per run.** Everything a bulk run touches is tracked in a single persistent record, so the run's total reach is known and capped as a whole.
- **An overall ceiling on a run.** On top of the existing cap on how much a single action can touch, there is now an overall ceiling on how much one run can change — scaled to how reversible the action is (a reversible action like moving mail to Trash gets more headroom than something harder to undo).
- **It does exactly what you reviewed.** The run applies exactly the set you approved. If the plan changed after you approved it, the run stops rather than acting on something you did not see.
- **"Verified" now means checked against your real account.** When a capability is proven, and each time it runs, the change is confirmed against the actual account — not just that the code finished without error.
- **What you consent to matches what happens.** The exact sentence you approve is built from what the run will really do, so the plain-language description can never drift from the mechanism underneath it.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a feature addition (`v0.12.0`, operator-explicit as always). Foundation documents are byte-identical to `v0.11.0`.

`Source-Meta-Commit:` `551dfc8` (private build repo) · public repo commit `29d6ec1`

---

## 2026-07-11 — more building blocks for writes-back capabilities, and a paused capability is protected during an update (v0.11.0)

**Public-facing change:** Two additions under the hood. Future write-back capabilities have more proven building blocks to draw on, and if something you already had running no longer follows your system's current safety rules, an update now catches it and pauses it safely instead of breaking it or leaving it running unprotected.

- **New building blocks for writes-back capabilities.** An adapter registry enforces a cap on how many things a single write action can touch. A read-only view lets a capability be built and tested without the code that builds it ever being able to touch the credential that can write. And a clearer three-way split — the code your system trusts by default, the code a connected service's adapter runs, and the code a specific capability runs — makes it easier to see what any given piece of code is and is not allowed to do.
- **A Gmail adapter proves it out.** Label and filter actions only — never sending anything, never permanently deleting anything — added as a second real capability built on these same building blocks, alongside the original one.
- **An update now protects what you already have running.** When your system checks for and applies an update, it now also checks whether anything you already had running still follows the current safety rules. If something no longer does, that one thing is safely paused — reversibly, without changing or breaking its code — and handed to the same define → build → accept process you already use to add a new capability, rather than left running unprotected or broken outright.
- No breaking changes: everything your system could already do continues to work exactly as before, and every previously released version still installs and runs correctly.

This is a feature addition (`v0.11.0`, operator-explicit as always). Foundation documents are byte-identical to `v0.10.2`.

`Source-Meta-Commit:` `fc90e44` (private build repo) · public repo commit `5342673`

---

## 2026-07-05 — your system now picks up right where you left off (v0.10.2)

**Public-facing change:** When you come back to your system — at the start of a session or after a pause — it now leads with the step you actually left off on (including a paused or half-finished task), instead of picking an unrelated item off a date list. And when it saves where things stand, it records only the version you are on right now, never a guess like "no update expected next time" that a later check could prove wrong.

- **Picks up where you left off.** A saved next step, or a note left when you paused, is now what your system leads with when you come back — even if that step was only partway done or set aside for a while.
- **Never guesses about the future.** When your system records where things stand, it writes down only the version you are on right now. It no longer writes a prediction about what will be true next time, since that is always checked fresh anyway.
- This is a behavioral fix to two of your system's setup documents (`v0.10.2`, operator-explicit as always). Foundation documents are byte-identical to `v0.10.1`.

`Source-Meta-Commit:` `28a66ff` (private build repo) · public repo commit `6f0844d`

---

## 2026-07-05 — test a new capability safely before you accept it (v0.10.1)

**Public-facing change:** When your system is trying out a new capability that changes things outside itself, it can now safely test it two new ways before you accept it — a small, capped batch on your real data (with a proven undo path), or a preview run that changes nothing at all.

- **A small, capped test on your real data.** A capped limit and your per-item approval bound the test, so trying a new capability out never runs unchecked against everything at once.
- **A preview that changes nothing.** The system can also show you exactly what a new capability would do without writing anything at all — a true no-op preview, never a partial or simulated write.
- This is a behavioral fix to how new capabilities are tested before acceptance (`v0.10.1`, operator-explicit as always). Foundation documents are byte-identical to `v0.10.0`.

`Source-Meta-Commit:` `caa3264` (private build repo) · public repo commit `20b3561`

---

## 2026-07-05 — add a new capability to your system after it is built, with the same guardrails as the original build (v0.10.0)

**Public-facing change:** This turns on the "add a new capability" feature whose groundwork shipped earlier. When you ask your system for something outside its current plan, it no longer does it ad hoc — it defines the new capability, builds it, and records your acceptance before it goes live, with the same care and guardrails as the original build.

- **Off-plan requests are routed into a define → build → accept flow.** A new add-capability skill picks up any request outside the current plan and walks it through the same phased build-and-accept loop your system was created with, instead of acting immediately.
- **Every capability that writes outside your system is declared and risk-classified.** A machine-readable record lists each write-back capability, its risk class, and whether you have accepted it. A build-time check refuses to build a capability whose risks are not declared, and a runtime write gate refuses to run one you have not accepted.
- **You accept before it goes live.** A capability is proven on a copy or a small test batch first; only after you accept it — recorded deterministically — does it act on your real data.
- **An always-on commit-hygiene guard.** Your system keeps a clean baseline before building and commits each accepted phase as its own revertable unit, so "undo" is always real.
- Systems that never write outside themselves carry none of the write-gating. Your own files, data, rules, credentials, and logs are untouched, and a backup is taken before anything is applied.

This is a feature addition (`v0.10.0`, operator-explicit as always). Foundation documents are byte-identical to `v0.9.0`.

`Source-Meta-Commit:` `e84a357` (private build repo) · public repo commit `fadba1a`

---

## 2026-07-04 — groundwork for a coming "add a new capability" feature (no operator-facing change yet)

**Public-facing change:** None yet. This publishes the internal safety groundwork for a feature that is still being built: the ability to add a brand-new capability to your system *after* it is already built, with the same care and guardrails as the original build. The groundwork is dormant — nothing about how your system is built or operated changes, and there is no new version to apply. The feature itself, and the version that turns it on, arrive in a later update.

- Behind the scenes, the machinery that will keep a newly-added capability safe was put in place: a plain description of exactly what a new capability may and may not do; a check that refuses to run a risky action against your real data until you have accepted it (a copy or a small test batch goes first); a limit on how much an irreversible action can touch at once; and a save-your-work helper so that "undo" is always real rather than assumed.
- All of it is inactive until the feature ships. Your files, data, rules, credentials, and logs are untouched.

`Source-Meta-Commit:` `cbda1fd` (private build repo) · public repo commit `35e4fa2`

---

## 2026-06-30 — clearer setup and orientation documents (documentation only)

**Public-facing change:** The about and manual documents were rewritten to be clearer and more accurate. This is a documentation update only. Nothing changes about how a system is built or operated, and there is no new version to apply.

- **A rewritten manual** covering the three things you do yourself: installing the tools, the interview, and building your system one capability at a time. It describes what the interview is like and the kinds of things it asks about, notes that you may be offered an optional system update at the start of a session, and gives troubleshooting for the situations most likely to come up while setting up.
- **A rewritten about document** that sets expectations plainly: what this is, what it protects you from, what it asks of you, and what it cannot do yet.
- **A small accuracy fix** in the setup questions: the note about Node.js now correctly says it is only how Claude Code is delivered, not something your finished system runs on.

`Source-Meta-Commit:` `6875073` (private build repo) · public repo commit `abfefb7`

---

## 2026-06-27 — changes your system makes to data outside itself now carry an integrity contract (v0.9.0)

**Public-facing change:** When your system writes back to an outside destination, it now confirms that the write actually did what it was supposed to — through an independent check, not by re-reading its own output. New write logic is proven on a copy of your real data before it is used live, and undo is shown to restore your data before the feature is accepted.

- **Independent confirmation.** After any write to an outside destination, the system confirms the result through a separate, declared route — not by reading what it just wrote. If it cannot check independently, it says so and uses cautious wording instead of claiming success.
- **Copy-run proof before live use.** Before a new write capability is accepted, it must be run on a copy of your real data class, shown to apply and then to undo, with the restoration confirmed. A write phase is not accepted until that proof is recorded.
- **No absolute claims without evidence.** The system does not say "never," "zero," or "proven" about a new capability's effect on your data unless it checked through an independent route and the check passed. Otherwise it tells you exactly what it confirmed, in plain language.
- **Operator contradictions are taken seriously.** If you tell the system something contradicts a check it just reported as fine, it does not reassure you or explain your report away. It pulls fresh ground truth through an independent route and shows you what it finds.

This is a feature addition (`v0.9.0`, operator-explicit as always). Foundation documents are byte-identical to `v0.8.0`. Your own files, data, rules, credentials, and logs are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `84cc910` (private build repo) · public repo commit `dc6ef61` · registry `source_commit` backfilled to `84cc910` (2026-07-05 provenance housekeeping; was `pending`)

---

## 2026-06-26 — writes back to outside destinations now go through a checked, approved path (v0.8.0)

**Public-facing change:** If your system sends data back out — to a spreadsheet, a tracker, or another outside service — it now does so through a checked path instead of writing directly. This protects against malformed or unapproved writes leaving your system.

- **Values are checked before they leave.** Each value written to an external destination is validated against the set of values you allow, so an out-of-range or mistyped value is caught before it goes out, not after.
- **Significant writes are proposed and approved.** Before a significant external write happens, your system describes it to you in plain language and records your approval, with a per-write receipt — so nothing meaningful goes out unseen.
- **A build-time check flags anything trying to go around the safe path.** When you build or extend your system, a check scans for any write that bypasses the approved path and stops the step if it finds one.
- **A single audit view of who can write where.** Each agent's permitted write destinations are derived automatically and shown in one audit table.

Systems that do not write back to anything carry none of this — it is added only where it is needed. This is a feature addition (`v0.8.0`, operator-explicit as always). Your own files, data, rules, credentials, and logs are untouched; a backup is taken before anything is applied. Foundation documents are byte-identical to `v0.7.0`.

`Source-Meta-Commit:` `5984ca2` (private build repo) · public repo commit `2b69fd3`

---

## 2026-06-25 — outputs land in a predictable place, and messages are formatted right before they go out (v0.7.0)

**Public-facing change:** Your system now puts its outputs in a consistent, named location and formats them correctly for the channel — email looks like email, SMS is the right length, and significant messages get a check before they are sent.

- **A home for your outputs.** Your deliverables now go into a `deliverables/` folder with a naming convention agreed at setup, so you always know where to look for what the system produced.
- **Built-in output quality guidance.** Your system ships a maintained voice-and-style spec covering tone, technical level, formatting, and channel-specific rendering (email, SMS, digest). Your agents consult it when producing anything you will read or send — so outputs read consistently and look right in the channel they are going to.
- **Design pass before significant messages go out.** A new skill runs before any substantial outbound message — it reads your preferences, checks formatting and organization for the target channel, and returns the message ready to send rather than asking you to review a rough draft.

This is a feature addition (`v0.7.0`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied. Foundation documents are byte-identical to `v0.6.9`.

`Source-Meta-Commit:` `72b9f70` (private build repo) · public repo commit `08a4adc`

---

## 2026-06-24 — updates never trip over "command not found" (v0.6.9)

**Public-facing change:** A small reliability fix so checking for and applying an update never fails with a "command not found" message.

- **Always uses the full path.** When your system checks for or applies an update, it now always runs the update tool by its full path instead of a short name that was sometimes not recognized. The step that occasionally reported "command not found" no longer happens.
- **Optional convenience for you.** If you would like to type just `wizard` in Terminal yourself, there is now an optional one-time setup command (`wizard install-path`); it is documented in the manual and is entirely optional — the system works the same either way.

This is a small fix-only change (`v0.6.9`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied. Foundation documents are byte-identical to `v0.6.8`.

`Source-Meta-Commit:` `44638d8` (private build repo) · public repo commit `5dfd8bd`

---

## 2026-06-24 — one consistent update path (v0.6.8)

**Public-facing change:** A small consistency fix so checking for and applying an update works the same way every time.

- **One clear path.** When an update is available, your system checks it (which already tells you what's new and its recommendation), and once you approve, the assistant applies it for you. A separate preview step that the system's own instructions didn't actually use has been removed, so the flow no longer depends on which instruction the system happened to follow.

This is a small fix-only change (`v0.6.8`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `6d04776` (private build repo) · public repo commit `3ec686a` (2026-07-16 provenance housekeeping; was `pending`)

---

## 2026-06-24 — updates are smoother: you keep your choices, and the system does the typing (v0.6.7)

**Public-facing change:** When an update is available you keep the full set of choices, and once you approve one, your system runs it for you instead of asking you to type commands.

- **Your choices come back.** Even if you've asked your system to lead with a single next step, an available update still offers all four options — see what's new, remind me later, skip this version, or not now. "Remind me later" and "skip" are now remembered, so the reminder actually pauses instead of returning every session.
- **The system does the typing.** Once you approve an update, the assistant runs the update commands itself — you no longer have to paste anything into a terminal. It also resolves where the update tool lives, so the command can't fail with "command not found."

This is a small fix-only change (`v0.6.7`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `3cc28a7` (private build repo) · public repo commit `fd0d5a7` (2026-07-16 provenance housekeeping; was `pending`)

---

## 2026-06-24 — you can preview an update before applying it (v0.6.6)

**Public-facing change:** Your system now shows you a read-only preview of exactly what an update would change before anything is applied, and the apply installs exactly what you previewed.

- **Preview first, always.** When an update is available, your system runs a read-only preview that lists what would change and the recommendation — without touching anything. This preview works even when the update tool itself is behind, so it can never wrongly report there is "nothing to show."
- **You apply exactly what you previewed.** After you approve, the apply installs precisely the version you just saw. If the official source happened to move between your preview and your approval, the apply stops and re-previews rather than quietly installing something different.
- **The apply step stays simple.** The command your system runs to apply the update is kept short, so it can't break when pasted into a terminal.

This is a small fix-only change (`v0.6.6`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `a6bc510` (private build repo) · public repo commit `a7098bd` (2026-07-16 provenance housekeeping; was `pending`)

---

## 2026-06-24 — your system no longer talks you out of safe updates (v0.6.5)

**Public-facing change:** Fixes the update flow so your system stops discouraging updates that are safe to take. When you ask "what's new?", you now always get a real answer.

- **"What's new?" always has an answer.** Instead of a vague walkthrough, your system now runs the update check and tells you exactly what it found: a plain-language summary of the change, the system's own recommendation, and the one command to apply it. It reports that recommendation rather than inventing its own opinion — and it will never steer you away from a safe fix.
- **A "prerelease" label is not a warning.** Every current version — including the one you already have installed — is labeled "prerelease" while the system stabilizes. Your system will no longer treat that label, or the absence of detailed notes, as a reason to wait.
- **If your update tool is behind, it routes you to the one-step fix.** When the tool that applies updates is older than the version on offer, that is expected — not an error. Your system now sends you straight to the single refresh-and-apply step instead of stalling.

This is a small fix-only change (`v0.6.5`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `7ba1dbf` (private build repo) · public repo commit `c67e78d` (2026-07-16 provenance housekeeping; was `pending`)

---

## 2026-06-24 — the safety check no longer interrupts your ordinary edits (v0.6.4)

**Public-facing change:** Fixes a bug where your system's safety check would stop you to approve everyday edits to your own notes and documents — because plain words like "firm" or "High" were being mistaken for risky commands.

- **It now decides by what an action actually does, not by the words you write.** Editing your own files (notes, logs, drafts) never triggers an approval prompt, no matter what they say. The system still pauses — as it always has — before anything that goes out in your name or can't be undone (sending email, writing to a shared sheet, deleting files, calling an outside service).
- **Why this matters for your safety.** A check that interrupts you constantly trains you to click "approve" without reading — so when a genuinely risky action finally appears, it gets waved through too. Making the check quiet on ordinary work is what keeps your attention available for the moments that actually need it.
- **A small note added.** Your operating guide now explains in plain language why "auto" mode still pauses before sending, sharing, or deleting — that pause is intentional and can't be switched off.

This is a small fix-only change (`v0.6.4`, operator-explicit as always). Your own files and customizations are untouched; a backup is taken before anything is applied.

`Source-Meta-Commit:` `5b1213f` (private build repo) · public repo commit `e1a5263`

---

## 2026-06-23 — updating your system is now one safe step (v0.6.3)

**Public-facing change:** When you ask your system to update itself, it now does the whole thing in one safe, operator-approved step — instead of you running two separate commands.

- **One "yes" does it.** Say "update my system," review what would change, and approve. Your system then refreshes the update tool to the exact approved version and applies the update in one go (behind the scenes: `wizard self-upgrade --to <version> --apply`). You no longer have to refresh the tool first as a separate manual step.
- **You approve an exact, verified version.** Before anything is applied, your system records exactly what you approved — the precise published version, down to the specific code commit and the content fingerprints of the update — and refuses to apply anything that doesn't match. If it can't verify the update against the official source, it changes nothing and tells you the status is unknown (never a false "you're up to date").
- **Your data is always protected.** Your task lists, rules, credentials, and logs are never touched; a backup is taken first, and a file you've edited yourself is only ever updated after that backup is made.
- **Two safety details are hardened.** The record of an approved update can no longer be altered (so the "approve one thing, apply exactly that" guarantee holds even if something tries to tamper with it), and the start-of-session "an update is available" notice now checks the same trusted source as the manual check, so the two always agree.

Honest limit (unchanged): this verifies the expected official source, the version lineage, the exact commit, and the content fingerprints — it is **not** a cryptographic signature check.

This is a small additive change (`v0.6.3`, operator-explicit as always). Your own files and customizations are untouched.

`Source-Meta-Commit:` `3eacd9d` (private build repo) · public repo commit `cf1a0ac`

---

## 2026-06-22 — the approval drill now matches what your system actually does (v0.6.2)

**Public-facing change:** When your system demonstrates its one-time approval "drill" before you accept a build phase, the example it uses is now grounded in what *that phase's agents actually do* — it no longer invents an unrelated or off-topic action.

- If a phase's agents perform a real action that goes out in your name or can't be undone, the drill names *that* action.
- If a phase only reads and saves to your own files (low-risk, like a research helper), the drill now says so plainly and shows the approval prompt as a clear "if I ever were to…" example — instead of inventing an action that agent would never take.

This is a small wording/behavior fix (`v0.6.2`, applied with `wizard upgrade --to v0.6.2` — operator-explicit as always). Your own files and customizations are untouched.

`Source-Meta-Commit:` `f8ff0ba` (private build repo) · public repo commit `842845c`

---

## 2026-06-22 — your system can now check for and safely apply its own updates

**Public-facing change:** Your built system can now find out when a newer version is available and, with your explicit OK, apply it — through its own update channel, in plain language. Previously the update machinery worked but your system had no way to reach it.

- **Just ask.** Say "check for updates" (or "update my system") and your system checks and reports in plain words: an update is available (and what it would change), you're already current, or — honestly — it could not check. It will never tell you that you're up to date when it actually could not check.
- **Nothing happens without your OK.** It shows you what an update would change and what is protected, and applies only after you say yes. Your own data — task lists, rules, credentials, logs — is never touched, and a backup is made first.
- **Keeping the update tool itself current is a separate, careful step.** A guarded "update the tool" command refreshes the tool only when you ask: it verifies the update comes from the expected official source, backs the tool up first, can be undone, and only ever touches the tool — never your project. (Honest limit: this verifies the expected origin, version lineage, and integrity — it is not a cryptographic signature check.)
- **The published tool now runs as distributed.** A path issue that prevented the publicly distributed copy from running an upgrade has been fixed.
- **"Check for updates" works from inside your project.** The tool now finds the version list on its own when run from your own project folder (it previously looked in the wrong place and reported, honestly, that it could not check).
- **Your upgrade instructions stay current.** The in-system upgrade guide is refreshed automatically when you upgrade (no more stale version numbers or commands that don't exist), and a new "check for updates" skill is included.

**Operator-facing notes:**

- These additions are part of the `v0.6.1` minor release (operator-explicit; nothing updates on its own).
- Updating the tool itself is the one step that, the very first time, you start by refreshing your copy of the wizard; after that your system can guide it.

`Source-Meta-Commit:` `e0e711d` (private build repo) · public repo commit `f018c8f`

---

## 2026-06-22 — your built system can now receive operating-layer improvements through an upgrade

**Public-facing change:** Until now, an upgrade could only refresh your foundation documents (vision, approach, plan, and the like). It can now also deliver improvements to the *operating layer* of your system — the working instructions, skills, and safety routines that govern how your agents run (for example your `CLAUDE.md`, the operating-discipline doctrine, the orientation and pause skills, and the agent prompt scaffolding). An existing system no longer has to be rebuilt to pick these up.

- **Your edits are still protected.** Operating-layer files you have changed are merged with the new version where they don't overlap, and set aside for your review where they do — never silently overwritten, never with confusing merge markers (the same safety model as foundation-document upgrades).
- **Install-and-go files update cleanly.** Files you aren't expected to edit (skills, helper scripts, settings) adopt the new version directly; if you did edit one, the upgrade pauses and asks you to confirm replacing it.
- **A system built before this capability existed is brought up to date in one step** the first time it upgrades — your credentials, your progress, and your documents are left untouched.
- **Your accumulated knowledge is protected.** The files your system builds up as it runs — your rules library, your source and advisor registries, your validation and protected-workflow settings, your review queue — are now treated as yours: an upgrade never overwrites them, even when you confirm replacing other files. (Previously a confirmed upgrade could have overwritten them.)
- **What this release adds:** a startup version-check that lets your system tell you, in plain language, when an update is available (and route you to apply it); a new "health-check" skill; an addition to the operating-discipline doctrine; and a small refinement to the pause skill.

**Operator-facing notes:**

- This is a minor, additive release (`v0.6.1`). Apply it with `wizard upgrade --to v0.6.1` (it stays operator-explicit; nothing upgrades on its own).
- A detailed per-file upgrade preview ("what changes and why") is included; making your system keep its own upgrade toolkit current is a follow-on refinement in a subsequent release.

`Source-Meta-Commit:` `5cf3c79` (private build repo) · public repo commit `e1b6ecb`

---

## 2026-06-19 — your system now keeps you oriented and protects risky actions

**Public-facing change:** Your system is now clearer about where you are, and more careful before it does anything that can't be undone.

- **It always tells you the next step.** At any point you can type "what now", "I'm stuck", "what's next", "pause", or "resume", and the system tells you in plain language where things stand and the single recommended next thing to do — never a bare menu. It also will not quietly stop while it is waiting on a decision from you (such as accepting a build phase); it says exactly what to type to continue.
- **Pause and resume cleanly.** Say "pause" or "I'm stopping for the day" and the system saves a short note of where you left off, so a later session picks up exactly there.
- **Risky actions get a protective routine.** Before anything that cannot be undone — sending a message, updating live data, a payment, deleting something — the system backs up what it can, checks the real state instead of assuming, tells you the plan, asks your approval, and verifies afterward. It states a fact about your live data or permissions only if it actually checked; otherwise it says so plainly and asks you to confirm it yourself. It writes a small checkpoint before acting, and a built-in check holds the action until that checkpoint is in place.
- **It gets less wordy as it earns your trust — but never less careful.** After it has done a kind of action successfully on your real work a few times, it explains less as it goes. The safety steps (back up, check, your approval, verify) never go away, and it tells you when it starts being briefer.

**Operator-facing notes:**

- Existing built systems gain this the next time they are generated. A system already running can have it added without rebuilding.
- No foundation-document version change ships in this release.

`Source-Meta-Commit:` `dbe7ac7` (private build repo) · public repo commit `7b9cb8a`

---

## 2026-06-17 — upgrades now merge your edits with the new version automatically

**Public-facing change:** When you apply a foundation-document upgrade, the wizard now *combines* a new version's changes with your own edits automatically, as long as the two don't touch the same section. Previously, editing any part of a document meant the whole new version was set aside in the review folder for you to copy across by hand — even when the new version only added a section somewhere else.

Now, when you upgrade an editable document (such as your vision):

- **Non-overlapping changes are merged for you.** If the new version adds or changes one section and you edited a *different* section, the upgrade keeps your section and folds in the new one — in place, with no hand-copying. The result is reported as "merged."
- **Overlapping changes are still kept safe.** If your edit and the new version change the *same* section, the wizard does not guess: it keeps your version exactly as-is and saves the new version (plus a side-by-side comparison) in the `.wizard/upgrade-review/` folder for you to reconcile by hand. Your live file is never overwritten and never contains confusing merge markers.
- **It only merges documents that came from the current version.** If a document was previously set aside for review and not reconciled, the wizard keeps setting it aside (rather than risk merging against the wrong starting point) until you've brought it back in line.
- **A release can switch automatic merging off** for a large, restructuring update, in which case the new versions are saved for review instead — so a major rewrite never gets silently blended into your edits.

**Operator-facing notes:**

- Existing built systems gain this the next time they are generated; there is no action for you to take.
- No foundation-document version change ships to operators in this release (an internal test version was used to validate the upgrade path end to end).

**Source-Meta-Commit:** c6ecaaa
**Public repo commit:** adef69d

## 2026-06-16 — foundation-document upgrades are now repeatable, quieter, and clearer

**Public-facing change:** Running the brand-new upgrade ability end-to-end against a real built system surfaced three rough edges, now fixed before any of this reaches you:

- **You can keep upgrading.** Previously, the first upgrade that set any document aside for your review could leave your system unable to take the *next* upgrade at all — its self-check would refuse from then on. Upgrades are now repeatable: applying one version no longer blocks the one after it.
- **A routine update won't ask you to review documents you never touched.** A new version often bumps an internal version stamp on every document even when the words on the page are identical. The upgrade now compares the actual content, so documents whose wording hasn't changed are updated quietly in place — you're only asked to review a document when its real content changed *and* you had edited it.
- **Clearer status, no jargon.** The upgrade status line now reads `requires_operator_approval` (every upgrade needs your explicit go-ahead) instead of an internal code, and a confusing technical `WARNING:` line that could appear during setup and upgrades — listing internal field names — no longer shows up when nothing is actually wrong.

**Operator-facing notes:**

- Existing built systems pick these improvements up the next time they are generated; there is no action for you to take.
- No foundation-document version change ships to operators in this release (an internal test version was used to validate the upgrade path end to end).

**Source-Meta-Commit:** 5c5ee4e
**Public repo commit:** 3cc81f7

## 2026-06-16 — your built system can now apply foundation-document upgrades (not just detect them) (v0.5.0)

**Public-facing change:** When the wizard releases a newer version of its foundation-document set, your built system could already tell you an upgrade was available and whether you'd edited any of the managed documents — but it could not actually take the upgrade. It can now, with `wizard upgrade --to <version> --apply`. The upgrade is always something you ask for explicitly; nothing upgrades itself in the background.

The upgrade is careful with your work:

- **It never overwrites your edits.** If you've changed one of the managed documents, the upgrade does not touch your live file. Instead it places the new version (and a side-by-side comparison) in a `.wizard/upgrade-review/` folder and tells you where to look, so you can copy across anything you want to keep. Documents you haven't edited get the new version applied cleanly.
- **It checks itself before it changes anything.** Before applying, it re-creates your documents exactly as they were first built and confirms they still match — if anything is out of sync, it refuses and changes nothing. It also takes a full backup of the affected files first, and applies all the changes together or not at all.
- **It only touches the foundation documents** a new version actually changes; your agents, scripts, and other files are left alone.

To make faithful upgrade previews possible, every newly built system now also saves a small local file, `.wizard/replay-capsule.json`, holding the answers you gave during setup so the wizard can show you what a new version of each document would look like *for your system*. This file stays on your machine only (it is git-ignored by default), and the wizard refuses to write it if any of your answers look like a password or key — credentials belong in your `.env` file, never in setup answers.

**Operator-facing notes:**

- Existing built systems gain the replay-capsule file and the upgrade ability the next time they are generated; there is no action for you to take.
- No foundation-document version change ships to operators in this release (a test version was used internally to validate the upgrade path end to end).

**Source-Meta-Commit:** 0c622db
**Public repo commit:** 3d4f04e

## 2026-06-16 — clearer agent-handoff records, a name-collision guard, and honest "reserved section" wording

**Public-facing change:** Three fixes surfaced by running a real built system end to end:

- **Your coordinator now records correctly how each agent's run ended.** Previously, when an agent stopped early on purpose — because it chose to defer work, or hit its usage budget — the run could still be recorded as a plain "completed," hiding the situation from the coordinator. The record of how a run ended is now written once, by the script that ran the agent, from the agent's own report plus whether the run actually succeeded. So "deferred" and "budget reached" are no longer silently turned into "completed," and a crash is always recorded as a failure. The coordinator reads these records to decide what to do next, so the fix restores its ability to continue, escalate, or review as intended.
- **You can't accidentally name one of your helpers after a built-in control agent.** Every system has two built-in agents — an Orchestrator (the coordinator) and a QA agent. If you named one of your own helpers "Orchestrator" or "QA," the wizard now stops and asks you to choose a different name instead of silently overwriting the built-in one. Names that merely resemble these — for example "Coordinator" or "QA Reviewer" — are still allowed.
- **Two reserved sections in `technical_architecture.md` now say plainly that your system doesn't use them.** They used to carry developer-facing "deferred / will be filled in later" wording that read like an unfinished document. They now state, in plain terms, that the real information lives in `approach.md` and `execution_plan.md` (and the agents' own prompt files), that there is nothing for you or the system to add, and that the section should be left as is. The skill that builds each later phase no longer treats these reserved sections as gaps to fill.

**Operator-facing notes:**

- These are correctness and clarity fixes to the systems the wizard builds; nothing you do changes.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** bcdf105
**Public repo commit:** ffa79b3

---

## 2026-06-16 — internal cleanup (no functional change)

**Public-facing change:** Documentation-only hygiene in the wizard's own instructions file (`wizard/CLAUDE.md`): removed two internal build-tracking identifiers from the advisor-consultation rule's provenance notes while preserving the rule and its configuration guidance verbatim. No behavior change for the wizard or any system it builds.

**Operator-facing notes:**

- Nothing you do or receive changes.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 725eec7
**Public repo commit:** f12851c

---

## 2026-06-16 — you now build and run your system one capability at a time, and accept each before building the next (v0.6.0)

**Public-facing change:** The end of the wizard used to hand you a plan to build every agent first and "review each one" before the system started operating. That asked you to judge things only a builder can judge, and it never let you do the one thing that actually matters: watch the system do your real work before you commit to it. This release replaces that with a single build-and-operate loop:

- **Build one capability, run it, accept it, then build the next.** Your system is built in phases (the order is in `execution_plan.md`). For each phase, the system is brought up, run on your real work *while you watch*, and only moves forward once you say the result is right.
- **You run it against a copy first.** Until you have accepted a phase, it runs against a copy or stand-in of your real data (your live spreadsheet, email, and so on are never touched), because those actions cannot be undone. It goes live only after you accept it.
- **You see the guardrails work.** During the supervised run, the system pauses on a clearly-labelled practice action (a drill, never a real action) so you can see it stop and ask for your approval before doing anything significant.
- **You make one acceptance decision per phase.** The system's own technical checks run first, behind the scenes; then you judge the business result using a short, plain-language acceptance checklist for that phase. Your "yes" is what moves the system forward.
- **A progress ledger tracks it.** A new `build_progress.md` file records each phase's status. The system will not start the next phase until the previous one is accepted.
- **New onboarding docs.** `manual.md` is now your Operating Manual ("what you do"), and `how_your_system_works.md` explains "what the system does on its own." A reusable skill drives building each later phase, reading your own living documents each time.

**Operator-facing notes:**

- This is about how you bring your system into operation. What the agents do is unchanged; how you build up to a running system is now performable by a non-technical operator.
- Honest limit: because this is a markdown-and-Claude-Code system, the "don't start the next phase until this one is accepted" rule is a strong guided check, not an unbreakable lock. A future system type could make it a hard block.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** d1929e9
**Public repo commit:** 1096049

---

## 2026-06-15 — your system now launches and runs its agents on the first try

**Public-facing change:** The first time a built system was run for real, it could not start: the session launcher and every agent script passed command-line options the Claude CLI does not accept, so the launcher failed with an "unknown option" error and no agent could run. This release fixes the commands the wizard generates:

- **Session launcher (`start-session.sh`)** now launches cleanly and runs your session at high reasoning effort (it previously passed a setting the CLI doesn't have).
- **Agent scripts** now load each agent's instructions correctly, have the agent read your foundation documents from disk, run from your project folder so file paths resolve, and are allowed to write their working files without stopping for a prompt that no one is there to answer.
- **Each agent's permitted-write list** now covers every place its own instructions tell it to write — its task checkpoints, its handoff notes, and its error/issue logs — not just its output folder. Previously the agent would have been halted by its own safety gate the first time it tried to save a checkpoint.
- **The autonomy level in your system-config file (`project_instructions.md`)** now matches the level set everywhere else and lists, in plain language, what the system may do without asking. Previously it showed a fixed default that could disagree with your actual level, and the "may do without asking" list was blank.

**Operator-facing notes:**

- These are launch-and-run reliability fixes. What your built system *does* is unchanged — it now actually starts and runs its agents.
- The wizard's own release checks now validate every command it generates against the *real* Claude CLI (not a stand-in that accepts anything), confirm each agent's permissions cover everything its instructions require it to write, and confirm the autonomy level is consistent across all of your system's documents — so this class of "passes the wizard's checks but won't run on your machine" problem is caught before release.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 564389e
**Public repo commit:** 2c47963

---

## 2026-06-15 — the closing build prompt now points at your generated agent files

**Public-facing change:** At the very end, the wizard hands you a prompt to start building your first agent. That prompt referred to a file location the system does not actually use and described writing the agent from scratch — but the wizard now generates a complete starting prompt for every agent during the build step. The closing prompt now points at the real generated file (`agents/prompts/<agent>_prompt.md`) and frames your first session as reviewing that agent and bringing it into operation against your foundation documents, rather than authoring it from a blank file. It also creates the build-prompts folder if it is missing, and reads your agent roster from the approach document, where it is the canonical list.

**Operator-facing notes:**

- This affects only the closing handoff. Nothing about your built system changes.
- Internal cleanup also shipped in this release (documentation-comment tidy-up in the wizard's own files); no functional effect.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** a8e4803
**Public repo commit:** e1f1ac9

---

## 2026-06-15 — a reliability fix so building your project at the very end always completes

**Public-facing change:** The final step of the wizard — where it builds your whole project from your interview and writes it to disk — could stop before writing anything the first time it ran end to end on a real interview. A handful of internal setup values the build needs (your system's type, the wizard version, today's date, and whether this is an initial build or a foundation-only build) were not being supplied at that step. The wizard now supplies them automatically at build time, so the final step completes and your project is written. The same fix makes the "foundation documents only" path build correctly too — that choice is now passed explicitly when you build.

**Operator-facing notes:**

- Nothing about your built system changes. This corrects the build step itself so it does not fail at the very end; everything your interview produced is written exactly as before.
- The wizard's own build step now has an end-to-end safety check that runs a full recorded interview all the way through to a built project, so this class of last-step failure is caught before release rather than on your machine.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 3f77292
**Public repo commit:** ac0adc7

---

## 2026-06-11 — a reliability fix (and a small simplification) for how helpers that use outside systems are set up

**Public-facing change:** A fix to how the wizard records each helper (agent) during the architecture step, plus a small simplification to what it asks you. Previously, when the wizard noted that a helper works with an outside system — like keeping a spreadsheet in sync or researching from the web — it could mark that helper in a way that (a) prevented your system from being built at the very end, and (b) asked you to confirm technical capabilities ("needs network access," "needs broad file access") you had no real basis to judge. Now the wizard records only whether a helper runs on a schedule; a helper's connection to an outside system is captured once, in plain language, at the dependencies step. This removes a way the final build step could fail and drops a confusing confirmation.

**Operator-facing notes:**

- Your system behaves the same once built; this corrects an internal mismatch between the interview and the build step, and removes one question you couldn't meaningfully answer.
- The systems your helpers connect to are still captured — at the "System boundaries & external dependencies" step, where you describe each one once.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 085175a
**Public repo commit:** e52d302

---

## 2026-06-11 — clearer money limits, an MVP-and-roadmap view, and lighter reviews near the end

**Public-facing change:** A set of improvements to the final stretch of the interview (the operations and document-review steps):

- **Your spending limits are now shown to you plainly.** From the plan you told it about, the wizard works out how much of your monthly automation allowance this project may use and the point at which it flags a costly operation, and shows you a short summary ("here's how this came out from your setup; adjustable anytime") instead of asking you to approve numbers you have no basis to set. When the month's allowance runs low, the system does what you chose earlier — check with you, wait until next month, or use paid overflow up to your cap.
- **Your execution plan now spells out what comes first versus later.** A new "MVP and Roadmap Boundary" section states plainly what the system delivers first (the smallest version worth trusting), what is in scope but planned for after that (your roadmap), and what is only a possibility for later — and points to your vision document for what is out of scope entirely. The build-phase list and the first-version description are now generated from one source, so they cannot disagree.
- **The plan's work-tracking section is now accurate.** It describes the real files your system uses to track open work and to resume a task it was partway through, replacing an earlier section that referred to a "sprint plan" file the system never actually created.
- **Reviews near the end are lighter and clearer.** The "what it does on its own versus what it checks with you about first" review is now a plain walk-through with a single question, not a permissions table to audit. The technical testing and audit documents are no longer put in front of you to review — they are still generated for your built system, but since there is nothing in them a non-technical operator can meaningfully change, the wizard simply tells you in one line how your system will be tested and how often it re-checks itself against your vision.
- **A reliability fix** so the operations step always completes cleanly regardless of which spending option you chose.

**Operator-facing notes:**

- No foundation-bundle version change in this release.
- The dollar figures the system computes are shown for transparency, not for you to set — you choose the plan and the sharing / overflow behavior; the wizard does the arithmetic.

**Source-Meta-Commit:** 597f0fd
**Public repo commit:** dd3a5fa

---

## 2026-06-10 — your interview now asks about your outside systems once, in plain language

**Public-facing change:** The interview used to ask about the systems you connect to in three separate places — once for logins, once for what it checks coming in, once for what it monitors — so you described the same spreadsheet or service several times, and those lists could drift apart. Now there is a single **"System boundaries & external dependencies"** step: you describe each outside system **once** and say how your system uses it — it takes data in; your system sends out through it (a notification channel, outgoing mail, a sheet it writes back to); its health is watched; and/or it needs a login. Later steps reuse that one list instead of re-asking, and the validation checklist, the monitored-source registry, and the credentials checklist your built system ships with are all generated from it, so they stay consistent with each other. A system you depend on only to send things out (like push notifications) stays on the list even if you choose not to monitor it.

Two interview-experience improvements came with this: the dependency questions are asked in plain language (no internal jargon), and the quality-settings questions are now asked one at a time rather than all at once.

**Operator-facing notes:**

- You describe each outside system once, with the role(s) it plays; the wizard proposes the list from what you've already told it, and you confirm or adjust.
- "Don't monitor this one" narrows how the system treats it — it does not drop it from your setup.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 5929c9b
**Public repo commit:** 02ed9df

---

## 2026-06-10 — credentials: set them up after the build, with the system walking you through each one

**Public-facing change:** The credentials step of the interview is now **capture-only**. It still identifies every credential your system will need and notes what each one is (which service, what type), but it no longer creates files or asks you to paste secrets during the interview. Instead, your built system ships with secrets already protected (an empty, git-ignored `.env`) plus a **credential checklist**, and at first boot a new **credential-setup helper walks you through getting each credential one at a time** — pointing you to the provider's official instructions, telling you exactly where the value goes, verifying it where it can, and stopping to help (or drafting a request to your account admin) if a screen doesn't match or a provider needs admin access. For tricky providers (work email, Google sign-ins) it leads with the provider's current official page rather than guessing at steps that may be out of date.

Two credential-upkeep preferences you set — how many days before expiry to warn you, and how often to re-check credentials that don't expire — now actually drive the built system (previously they were collected but had no effect). The system tracks each credential's expiry and warns you ahead of time, so you never have to track it yourself.

**Operator-facing notes:**

- You now add your credential values at first-boot setup (guided, one at a time), not during the interview.
- Mid-interview, your only credential actions are confirming the credential list and two upkeep preferences.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 5929c9b
**Public repo commit:** 02ed9df

---

## 2026-06-09 — internal: corrected a leftover cost-model reference in an internal test-criteria template (no operator-facing change)

**Public-facing change:** none — an internal, build-side test-criteria template had a single leftover reference to the wizard's previous cost model (a fixed "spend ceiling") in a row about per-agent work budgets. That model was already replaced by the monthly automation-credit model, so the row's wording is now consistent. No effect on what you see, what you do, or the system the wizard builds.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 1807a57
**Public repo commit:** a13fdae

---

## 2026-06-09 — internal: derivation-guide citation correctness + test-suite hygiene (no operator-facing change)

**Public-facing change:** none — these are internal correctness and hygiene fixes with no effect on what you see, what you do, or the system the wizard builds.

- For its own records, the wizard tracks how each value in your documents is worked out and which earlier material it draws on. Two of the internal guides that direct this had described citing the wrong kind of reference for a worked-out value — a raw interview question instead of an already-worked-out field — which the wizard's own internal check would reject. That guidance is now correct and consistent across all of the guides.
- An internal test inconsistency was corrected so the wizard's full self-test suite runs in a single standard command.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 14a5816
**Public repo commit:** f1ae866

---

## 2026-06-08 — your documents stay consistent when you change an answer; you review a clean draft of each before confirming

**Public-facing change:** Two things got better about how the wizard keeps your documents right.

First, your documents are now kept consistent with each other. Your answers build on each other — your vision shapes your approach, which shapes what your helpers do. If you go back and change an earlier answer, the wizard now works out exactly what that affects later on, brings you each affected item showing what it says now and what it would become, and lets you decide each one: accept it, reword it, decide later, keep the two different on purpose, or stop. It never changes your vision or goals on its own, and it will not build your system while a change that affects how your helpers behave is left undecided. The next-to-last interview step is where any leftover changes get settled.

Second, before you confirm any document, you now reliably see a clean, readable draft of it — the actual document, opened in a viewer — instead of raw internal text or a wall of separate fields. You see the real draft and then confirm it; drafts and re-drafts are always shown the same way.

Also in this release: your approach summary and helper roster are written more completely (every part your answers support is developed, while genuinely brief answers stay brief), some architecture questions that a non-technical operator can't reasonably answer are now worked out and shown to you rather than asked, and the wizard's questions throughout are plainer, grounded in what you already told it, and free of filler and "most people prefer…" nudges.

**Operator-facing notes:**

- No operator action required; these improve the build experience and the consistency of what the wizard produces.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** f23bb3e
**Public repo commit:** 0b1a829

---

## 2026-06-07 — internal: provenance-tag correctness (no operator-facing change)

**Public-facing change:** none — this is an internal correctness fix with no effect on what you see, what you do, or the system the wizard builds. For its own records, the wizard tags how each value in your documents was produced (your own words versus something the wizard worked out for you). One derived value — your plan's included monthly automation credit — was being tagged as if you'd typed it, when the wizard actually looks it up from your plan. That internal tag is now correct.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 3e490fe
**Public repo commit:** bc38193

---

## 2026-06-07 — your vision document is written as a narrative, in your system's voice

**Public-facing change:** the vision step now produces a vision document that is genuinely *written for you* — a short narrative in your system's voice that tells the story of what your system is for, drawn from what you told the wizard — rather than your answers slotted flatly under headings. The wizard drafts it from your answers, shows you the rendered document to review, and gives you one round of changes.

- **It stays honest.** It never adds details you didn't give, keeps thin parts thin instead of padding them, and uses a list only where you genuinely have several items.
- **You review it as a document, not raw text.** When the wizard shows you the draft vision, it now opens as a file you can read in a markdown viewer, instead of scrolling raw text in the terminal.
- Your project name and core purpose are still kept exactly as you said them.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 9405e2b
**Public repo commit:** 592b72c

---

## 2026-06-07 — vision step restates your existing rules in plain words

**Public-facing change:** in the vision step, when the wizard reminds you of rules you already set, it now restates them in plain words — rather than referring to them by an internal name ("the always-ask rules") or by which earlier step they came from, which assumed you'd be holding the wizard's own labels. The example wording is plainer too.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** e145b59
**Public repo commit:** e2bad9a

---

## 2026-06-07 — notifications step builds on what you've told the wizard; shorter alert-channel name; clearer, honest email step

**Public-facing change:** the notifications step is more personal, plainer, and more honest.

- **It builds on what you already said.** Who's involved, your digest rhythm, and the "always ask me first" actions now open from your earlier answers (e.g. "you mentioned a daily summary early, easing to weekly") instead of asking from scratch.
- **Your private alert-channel name is now short enough to type on a phone** — e.g. `estate-a3f8c21d` instead of a long full-project-name string — while staying unique and recognizable.
- **The email step is honest and plain.** It no longer claims to send a test email (it doesn't yet — email sending is set up when your system is built); it simply confirms your address, without technical jargon.
- **Removed a needless nudge** ("most people find that works well").

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 08dd2d0
**Public repo commit:** 66b35af

---

## 2026-06-07 — clearer "how reversible is the work?" question; removed an inert "second assistant" question

**Public-facing change:** two refinements to the safety questions in the getting-to-know-you step.

- **The reversibility question is now concrete and factual.** Instead of an abstract "how easy is it to undo?" (which read like a preference — and was genuinely hard to answer), it now asks what's actually *true* of the work your system does: are its actions **mostly permanent, a mix, or mostly reversible** — with examples drawn from your own project — and it states plainly what your answer changes (the more permanent, the more the system checks with you before acting). You still choose directly; on this safety setting the wizard does *not* propose an answer for you.
- **Removed a question that didn't do anything yet.** A question asking whether you have a second AI assistant (ChatGPT/Gemini) for reviews has been removed: it didn't yet affect the generated system, and asking it implied the system would use that assistant. It will return — asking the details that actually matter (which assistant and plan) — in the release that builds the review feature it feeds.

**Operator-facing notes:**

- No operator action required.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** a7bc0e7
**Public repo commit:** 3a35423

---

## 2026-06-07 — spending & limits rebuilt around Claude's automation credit; clearer, more reliable "getting to know you" questions

**Public-facing change:** the **Spending and limits** step has been rebuilt to match how Claude actually bills automated work, and several questions in the **getting-to-know-you** step are clearer and more dependable.

- **The money step now matches reality.** From mid-June 2026, the work your system does on its own (scheduled/background runs) draws a **monthly "automation allowance" included with your Claude plan** — separate from your normal interactive use. The wizard now **works out all the dollar figures for you** from your plan; you just make plain choices: which plan you're on, whether this is your only system or one of a few (so it shares the allowance sensibly), and what it should do if it ever uses the allowance up — **wait** until next month, **keep helping when you're around** (no extra cost), or **keep going on its own** (which you cap, and it always warns you before spending). You set an actual dollar figure only at that one real-money point.
- **Corrected plan facts.** Plan prices and limits are now accurate across Pro / Max 5x / Max 20x / Team Standard / Team Premium, and a previous incorrect statement that Team-plan limits are shared across the team has been removed — **Team usage limits are per member.**
- **On a Team plan, turning on paid overflow needs an account admin.** If you're not the billing admin the wizard won't get stuck — it explains this and lets you pick one of the no-extra-cost options instead, noting that an admin can switch it on later.
- **Clearer "getting to know you" questions.** Plain-language wording throughout; questions now draw on what you've already told the wizard (with examples from your own project) while still letting you answer freely. The "how high-stakes is the work" question now leads with what actually matters — could a mistake be costly or hard to undo — rather than only money.
- **A reliability fix:** the short set of questions about how independently the system should act now **always runs**; previously, if you said your project handles no regulated data, the interview could skip past them.
- **The wrap-up now reflects your safety choices.** When the wizard summarizes your preferences, it acknowledges the safety settings you just made and tells you they'll be confirmed — as concrete "ask-first" rules — when it lays out the plan.

**Operator-facing notes:**

- No operator action required. As before, your system is generated into a **staging location for your review** before it becomes a live project.
- A couple of working-style inputs (whether you have a second AI assistant available, and how it could be used) are **recorded now and used in a later release** — they don't yet change a generated file.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** e5a7db2
**Public repo commit:** a7fe298

---

## 2026-05-31 — the wizard now tailors how independently your system works to YOUR preferences

**Public-facing change:** the wizard now asks a short, plain-language set of questions about **how you want to work with your system** and uses your answers to set how much the agent team does on its own versus checks with you first — instead of always falling back to the most cautious "ask me about everything" placeholder. This is the operator-facing half of the setup that earlier releases had stubbed out.

- **A few questions about working style.** Around the user-profile step, the wizard now asks: how hands-on/technical you are; how independently you want the team to act; how easy it is to undo its work; how quickly you're usually available to approve things; how risky the work is (money / regulated / safety vs. day-to-day vs. experimental); and whether you have a second AI assistant available for reviews. The wizard **proposes a sensible answer from what you've already told it** and you confirm or adjust — except the two highest-stakes questions (how risky the work is, and how reversible it is), which ask you to make an **active choice** rather than accept a silent default.
- **Your answers set the team's independence level and its act-on-its-own vs. ask-first policy.** The result is one of three levels — *ask me before each step* / *check in on the bigger moves* / *act on its own* — plus a clear policy for which kinds of work the team handles automatically and which it brings to you first.
- **It only ever gets MORE cautious, never less, than what you asked for.** High-risk work, hard-to-undo work, or a brand-new (not-yet-trusted) system make it more cautious; they can never push it past the independence you chose. Routine housekeeping (keeping documents tidy, session upkeep) always stays automatic, so it is never literally "ask before everything"; and anything touching security, your data, or irreversible actions always asks you first.
- **Less-technical operators get one extra protection:** the system won't take it upon itself to change its own working conventions without asking.
- **Honest record.** The generated system now records that its independence settings came from *your* answers (previously it shipped a provisional placeholder noting your preferences hadn't been captured yet).

**Operator-facing notes:**

- No operator action required for existing setups. As with recent releases, a generated system is produced into a **staging location for your review** before it becomes a live project; these new questions simply appear during the interview.
- Two of the working-style inputs you give — how reachable you are for approvals, and whether you have a second reviewer available — are **recorded now and used in a later release**; they don't yet change a generated file.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** 099a40b
**Public repo commit:** 02ec922

---

## 2026-05-30 — the interview now drives the generator end-to-end (one build path); scheduled runs carry their schedule; plan-type question covers all current plans

**Public-facing change:** the biggest change yet to *how* a system is built, plus two operator-visible fixes. The wizard's **live interview and its deterministic generator are now a single path.** The interview records your answers, derives the foundation-document content in logical groups, **shows you a rendered preview of each group's documents to confirm**, and at the end generates the **complete system through the one generator** in a single pass. The previous end-of-interview "close assembly" (a separate way of building the files) is **retired**. Nothing is written to your project mid-interview — the documents appear at the end, generated from exactly what you confirmed.

- **One build path, confirmed by you.** Foundation documents are no longer written piecemeal during the interview. Each logical group — your vision; your approach + agent roster; how the agents coordinate; what you approve vs. what runs on its own; testing + audit — is derived, **previewed as rendered documents for your confirmation**, and only then locked. The whole system is emitted at the end from your confirmed answers.
- **Resume + edit safety.** An interrupted interview resumes cleanly from disk. If you go back and change an earlier answer that fed a group you had already confirmed, that group is flagged and re-confirmed — so the system is never built on a superseded answer. The final generation **refuses to run** if any confirmed group has gone stale, or if a group recorded answers but was never confirmed.
- **Scheduled runs now carry their schedule.** When an agent is meant to run on a schedule, the generated cron configuration produces a real entry that wakes the **Orchestrator** on your chosen cadence **and tells it which agent's scheduled work is due** — so a scheduled run actually does that work instead of waking with no context. (Scheduled runs invoke the Orchestrator, which routes to the agent; directly scheduling a single agent remains an advanced exception.)
- **Plan-type question now covers every current plan.** The financial step lists **Pro, Max 5x ($100), Max 20x ($200), Team Standard, Team Premium, and Free**, so operators on a Team plan can select their actual plan. Budget calibration is tailored per tier — Team Standard is calibrated like Max 5x, Team Premium like Max 20x.
- **Interview guidance updated** to describe the new record → derive → confirm-by-preview → generate flow.

**Operator-facing notes:**

- No operator action required for existing setups. This is part of the in-progress generation pipeline; a generated system is produced into a **staging location for your review** before it becomes a live project.
- How document correctness is checked: by **your confirmation of the rendered previews** during the interview, plus internal checks that the documents are structurally complete and that your derived answers actually appear in them. A full automatic comparison against the old build path is not available, because that path has been retired.
- No foundation-bundle version change in this release.

**Source-Meta-Commit:** c5cb0b4
**Public repo commit:** ab7a4b1

---

## 2026-05-29 — derivation-mechanism substrate: a derived-record contract + validator + event-sourced replay (internal; no operator-facing change yet)

**Public-facing change:** internal plumbing only — no change to how a generated system looks or behaves yet. The wizard gains the substrate for a **designed, testable derivation mechanism** — the part that will turn your interview answers into the system's foundation-document fields in a repeatable, checkable way. These pieces are **not yet wired into the interview** (that integration arrives in a later release), so there is **no operator action and no behavior change** at this version.

- A **`derived-record` contract** (`wizard/foundation-bundles/v0/contracts/derived-record-contract-v1.json`): enforces the shape + provenance of a derived record — for each field, where it came from, how it was produced, whether it is an operator decision, and whether it has been confirmed — without fixing a closed list of field names.
- **Validation + replay libraries** (`wizard/scripts/lib/derived_record.py`, `derivation_replay.py`): a fail-closed validator plus an event-sourced replay-and-drift mechanism that make the derivation repeatable and let the wizard detect when a re-run would change an earlier answer.

**Operator-facing notes:**

- No operator action required. This is internal substrate; the interview step that uses it — and any operator-visible behavior — arrives in a later release.

**Source-Meta-Commit:** 864fe1b
**Public repo commit:** 60a31d1

---

## 2026-05-29 — generated systems now inherit a base operating scaffold + a curated operating-principles corpus

**Public-facing change:** the wizard's deterministic generator can now emit a complete operator-system layout — not just the foundation documents. A generated project now includes its **base operating scaffold** (the root `CLAUDE.md`, `project_instructions.md` with the resolved model-tier map, `start-session.sh`, and the operational directories `logs/` / `quality/` / `work/` / `docs/` / `security/` / `archive/`), the **agent execution layer** (the orchestrator + QA + specialist prompts and their invocation scripts), and a **curated corpus of inherited operating principles**.

- **Inherited operating principles, single-homed in `quality/rules_library.md`.** A set of operating principles (identified `OP-…`) is installed as structured Rule entries — covering change management, epistemic discipline, contract integrity, decision-making, verification, operator interaction, estimation, controls, and more. Each principle lives in exactly one place; other files (the root `CLAUDE.md`, the agent prompts, the validation-gate config, the audit log) carry a short cross-reference or enforcement pointer back to it rather than a duplicate copy.
- **A `decisions/` decision-record core.** Generated systems ship a decision-record template — with an explicit **Operator actions** field for load-bearing manual steps — plus an index, so the system records its own architectural decisions over time.
- **Model selection stays programmatic.** The generator resolves the model-tier → model mapping into `project_instructions.md` and `start-session.sh`; the operator never has to pick a model by hand.
- **Provisional authority handling, recorded honestly.** Principles that depend on the operator's authority preferences are installed under a conservative, operator-approval-first default. These authority stamps are now recorded directly in the project's `.wizard/manifest.json` (see below), so they can be revisited automatically once the operator's authority profile is captured.
- **A foundation-upgrade manifest, tracking the whole project.** Generated systems now carry a `.wizard/manifest.json` that records every file the system was set up with and its content fingerprint — not just the foundation documents, but the full operating scaffold, agent layer, and inherited principles. This lets the wizard tell which files an operator has customized and protect those edits during a future upgrade. The project also gets a `.wizard/upgrade-policy.yaml` (upgrade preferences; pinned by default), a `.wizard/upgrade-history.log` (append-only), and a `.wizard/UPGRADING.md` guide.
- **A `SESSION_STATE.md` task-state file.** Generated systems ship the current-task-state file the system updates at every session close, so a new session can resume cleanly after an interruption.
- **The foundation documents are now emitted as part of the same one-plan generation.** The six foundation documents (`vision.md`, `approach.md`, `execution_plan.md`, `technical_architecture.md`, `test_cases.md`, `audit_framework.md`) plus the operator-authored `prd.md` stub are emitted at the project root alongside the scaffold, agent layer, corpus, and upgrade scaffold — so one validated plan produces the **complete runnable system** into the staging location in a single pass. The generation is guarded: it refuses to write anything unless the worktree provenance, the source bundle, every required template, and every required document input check out first.

**Operator-facing notes:**

- No operator action required. This is part of the in-progress generation pipeline; the end-to-end generate-and-hand-off flow is still being completed, and a generated system is produced into a staging location for review before it becomes a live project.
- The installed operating principles are designed to be read at session start — the generated `CLAUDE.md` points to them and inlines the few that matter most at the start of every session.
- Foundation upgrades are **plan-only** at this version: the wizard can tell you what a newer foundation bundle would change, but applying changes automatically is not yet available (it arrives in a later release). `.wizard/UPGRADING.md` in the generated project explains how to check for updates.

**Source-Meta-Commit:** 6985d11
**Public repo commit:** a7aa5d2

---

## 2026-05-28 — foundation bundle v0.4.0: technical_architecture template refactor (single-home + cross-reference + extended-info + deferred-state rendering)

**Public-facing change:** foundation bundle releases its first major-breaking schema refactor in the v0.x prerelease series (v0.3.0 → v0.4.0). The `technical_architecture.md` template now follows a **single-home + cross-reference + extended-info + deferred-state rendering** discipline for content that crosses doc boundaries.

- **Two section-schema refactors:** `technical_architecture.agent_roster` removed (canonical home now `approach.md § Agent Roster`); `technical_architecture.permission_boundaries` removed (canonical home now `execution_plan.md § Human-in-the-Loop Map`). Two new sections added: `agent_architecture_detail` + `permission_boundary_architecture`, both with `population_status: deferred` + concrete `undefer_trigger`.
- **Cross-reference convention:** downstream sections start with an italic note containing a **live Markdown link** to the canonical home + a projection description + an extension-purpose statement + a non-duplication assertion. This is the canonical discipline going forward for any field that crosses doc boundaries.
- **Deferred-state rendering:** new sections without populated content carry a fixed deferred-state stub text directly in the template (no placeholder substitution at deferred state). When the `undefer_trigger` fires, a future minor-additive release introduces the corresponding placeholder + flips the section to `populated`.
- **No new placeholders at v0.4.0** — three placeholders REMOVED (`{{AGENT_ROSTER_ROWS}}`, `{{AUTONOMOUS_ACTIONS}}`, `{{ASKS_FIRST_ACTIONS}}`); zero added.
- **Upgrade-plan tier reporting fix:** `wizard upgrade-plan` + `wizard upgrade-check` now correctly report `tier: major-breaking` for v0.3.0 → v0.4.0 by reading the target-owned migration manifest's `class:` field instead of inferring tier from naive semver arithmetic (which would mis-classify a minor-version bump as `minor-additive`).

**Operator-facing notes:**

- No operator action required. Per the foundation-versioning pre-v1 stabilization clause, the v0.3.0 → v0.4.0 migration carries `stabilization_exemption: pre-v1-no-operator-project-dependency` — no operator project depends on v0.3.0, so no operator-project migration runbook is required.
- `wizard upgrade-plan --to v0.4.0` reports the migration as `tier: major-breaking` end-to-end.
- The two NEW deferred sections in `technical_architecture.md` will render as honest stub text describing why the content is not yet captured + when it will be. Operators should NOT author content into these sections at this version.

**Source-Meta-Commit:** d4fbf73
**Public repo commit:** 1599d9b

---

## 2026-05-28 — foundation-bundle upgrade lifecycle: plan-only CLI + drift detection + content-addressed strict-receipt provenance

**Public-facing change:** the wizard ships its first operator-facing upgrade lifecycle: two new CLI commands (`wizard upgrade-check` + `wizard upgrade --to <version> --plan-only` / `wizard upgrade-plan --to <version>`) plus a content-addressed strict-receipt provenance file emitted alongside each foundation bundle. At this release the lifecycle is **plan-only** — the CLI describes what an upgrade would do but does not apply changes. The apply path lands at the next release that ships the per-operator-project state files.

- **Two new CLI commands operationalize what the foundation-versioning policy described.**
  - `wizard upgrade-check` reads an operator project's `.wizard/manifest.json` plus the public bundle registry and reports: available newer versions, per-target upgrade tier, per-managed-file drift status, and the current standing-approval status.
  - `wizard upgrade --to <version> --plan-only` produces a written upgrade plan (planned migration steps, planned drift handling per merge strategy, planned post-validation). `wizard upgrade-plan --to <version>` is the same thing with a tidier subcommand name.
  - At this release **`--plan-only` is mandatory** on `wizard upgrade --to <version>`; calling without it produces a clear error pointing to the next release. The apply path itself ships at the release that adds operator-project state files.
- **Standing auto-approval is disabled at this release.** Every upgrade requires explicit operator approval, including clean patch-mechanical ones. The CLI reports `standing_approval_status: requires_operator_approval`. There is no path by which an upgrade applies without you deciding to apply it; profile-gated standing approval is deferred at v0 and activates in a later release per the documented rules.
- **Hash-based drift detection** runs in **non-destructive planning mode** at this release. The engine reports candidate diffs + plan actions per merge strategy (`three_way` / `operator_review` / `warn_on_drift` / `frozen`) but does not write merged content. The real merge algorithm + write semantics ship at a later release.
- **New `foundation-bundle.provenance.json` ships alongside each foundation bundle.** An 11-field content-addressed strict receipt records what was in the bundle + how it was generated, with a separate `generated_at` timestamp that is metadata-only (not in any content hash) so byte-level reproducibility holds across re-emissions. The receipt also names its own schema_version + hash_algorithm + canonicalization_version so future changes are explicit.
- **JSON sidecars** (`manifest.json` + `migration-manifest.json`) now ship alongside their YAML companions in each `wizard/foundation-bundles/<version>/` directory. The wizard's runtime CLI consumes the JSON; the YAML stays the human-facing copy. No third-party Python dependencies introduced.

**Operator-facing notes:**

- No operator action required at this release. There is no operator-project apply path yet — the upgrade CLI is plan-only.
- If you experiment with the CLI against a test operator project, expect the standing-approval status to show `requires_operator_approval`. `wizard upgrade --to <version>` requires you to choose a mode: `--plan-only` previews the change without touching any files, and `--apply` performs the upgrade (operator-explicit every time). Running it with neither flag stops with a message telling you to pick one.
- No version bump on the policy itself; this is the implementation of the previously-shipped foundation-versioning policy (minor-additive update to the implementation document).

- Source-Meta-Commit: `dafaee0`
- Public repo commit: `64448af`

---

## 2026-05-27 — clearer, more honest execution model for generated multi-agent systems (+ a session-lock fix)

**Public-facing change:** the wizard's generated markdown-agent systems now carry a clearer and more honest description of *how they run*, plus a real fix to the session lock that coordinates them.

- **Coordination model made explicit.** Every generated system has one **Orchestrator** that coordinates the work (selects from the queue, routes work, tracks session state); the **specialist agents** do the domain work. You interact with the work queue and the Claude Code session the Orchestrator runs in — not with individual agents directly. The `technical_architecture.md` template now states this up front.
- **Honest autonomy.** The `execution_plan.md` template now makes clear the system **runs when invoked** — either when you start a Claude Code session, or when a scheduled job starts the Orchestrator on a cadence you set. It is not an always-on background service and does not act while no session is open. "Operating on a cadence" means a scheduled run starts, completes its work, and exits.
- **Session-lock fix (important).** The single session lock (`maintenance_mode.md`) is now owned by the Orchestrator and lives in one place (the project root). Previously a path mismatch — plus a leftover check inside the specialist invocation script — could have caused scheduled or Orchestrator-spawned agent work to be skipped even though the system looked configured. Scheduled jobs now invoke the Orchestrator (which routes to agents); directly scheduling a single agent is an advanced exception. The agent handoff record now always includes a `stop_reason`.
- Default execution is **sequential for tasks that share files** (parallel only when write scopes are clearly separate), to avoid two agents clobbering the same file.

No schema, manifest, placeholder-key, or generated-output *structure* changes — template wording + the invocation script's session-lock handling.

**Operator-facing notes:**

- No operator action required for existing setups. If you regenerate or re-read your foundation docs, you'll see the clearer coordination + autonomy wording. The session-lock fix prevents a "configured but does nothing on schedule" failure mode.
- No version bump (clarifying wording + a corrective fix; no compatibility-affecting structural change).

- Source-Meta-Commit: `9dda645`
- Public repo commit: `8fa6702`

---

## 2026-05-27 — internal documentation hygiene (continued): remaining build-process references removed

**Public-facing change:** a follow-on to the prior hygiene pass that finishes removing short citations to the wizard's *private* build-process design records from the public files. Covered: two interview-step modules, several foundation-bundle docs (a migration manifest, a README, two section schemas, two hash baselines), one generator unit test, and eleven test fixtures. Each citation was either deleted (where the surrounding text already carried the meaning) or replaced with a plain-language description of the rule/behavior it pointed at (e.g. "the foundation-versioning policy", "the validation evidence storage convention"). The build-side reference checker that guards the public files was extended to catch the remaining identifier forms, plus a new advisory (non-blocking) review pass for the few ambiguous forms that can also be legitimate public wording. No code, schema, manifest, template, placeholder-key, or generated-output changes — wording only.

**Operator-facing notes:**

- No operator action required. Wizard behavior and every generated output are unchanged; this only finishes tidying internal references out of the public files.
- No version bump.

- Source-Meta-Commit: `719b5f9`
- Public repo commit: `d13834a`

---

## 2026-05-27 — internal documentation hygiene: removed build-process references from public files

**Public-facing change:** several public wizard files (interview-step modules, the bundle-generator script, and two foundation-bundle docs) carried short citations pointing at the wizard's *private* build-process design records — identifiers that an operator has no access to and does not need. Those citations were removed or replaced with plain-language descriptions of the rule/behavior they pointed at (e.g. "the honest-characterization rule", "the foundation-versioning policy"). No code, schema, manifest, template, placeholder-key, or generated-output changes — wording only.

**Operator-facing notes:**

- No operator action required. Wizard behavior and every generated output are unchanged; this only tidies internal references out of the public files.
- No version bump.

- Source-Meta-Commit: `77e365f`
- Public repo commit: `e506719`

---

## 2026-05-26 — stop-condition test fixture: pre-step-08 late-emergence regulated-data case

**Public-facing change:** one new test fixture is added to the stop-condition re-evaluate-loop fixture set (`test_fixtures/stop_condition_reevaluate_loop/`), covering the case where regulated-data exposure surfaces late (at the pre-architecture re-check) via an advisor the operator added, with the specific framework not yet identified — then resolves to foundation-only mode. No code, schema, manifest, template, or placeholder-key changes; test-fixture content only.

**Operator-facing notes:**

- No operator action required. This is an internal test-coverage addition; it does not change wizard behavior or any generated output.
- No version bump.

- Source-Meta-Commit: `3ad51d4`
- Public repo commit: `3d08afb`

---

## 2026-05-26 — foundation-bundle templates: lifecycle + maintenance completeness

**Public-facing change:** two of the `v0.3.0` foundation-bundle templates gain more complete coverage of system-lifecycle and maintenance topics, surfaced while walking a real-operator-generated bundle. No code, schema, manifest, or placeholder-key changes — template prose only; generated bundles continue to render from the same keys.

- **Audit-framework template:** the autonomy framing is generalized so it applies across every autonomy level rather than implying only a subset is defined; a new **Rules library** section consolidates rule definitions already used elsewhere in the wizard; and a new **System lifecycle** section adds **Maintenance** and **Upgrades** subsections so an operator-facing bundle documents how the system is kept healthy and how it is upgraded over time.
- **Test-cases template:** an introductory note now makes explicit that some test cases reference mechanisms defined in the broader foundation documents (not all mechanisms are defined inside the test file itself), and a new **Test maintenance** section covers how the test suite is maintained and evolved as the system changes.

**Operator-facing notes:**

- No operator action required. These are template-content improvements; operator projects generated from earlier template states are unaffected unless regenerated.
- No version bump (the templates remain part of the `v0.3.0` prerelease bundle); no generator or schema change.

- Source-Meta-Commit: `a6f00c5`
- Public repo commit: `b6c28d4`

---

## 2026-05-22 — foundation-bundle generator first real-operator generation event (structural anonymization)

**Public-facing change:** the wizard distribution exercises the foundation-bundle generator pipeline against real-operator content for the first time. The release ships no code changes to the generator itself (the pipeline is unchanged from the prior `2026-05-22` internal first-generation event); what changes is the addition of a durable real-operator-content fixture under the wizard's test directory, exercising the same generator against operator answers from an actual real-world project rather than synthetic placeholders.

**Honest characterization.** This is a real-operator-content first-capture milestone, NOT operator-fit validation, NOT arms-length operator review, and NOT a stability commitment for v1.0.0 promotion. The operator for this capture is the wizard's primary author (operator role and build-session lead role collapse in this release); arms-length operator validation remains forthcoming.

**Privacy discipline.** All identifying entities in the real-operator content (entity identifiers across multiple categories — people, organizations, accounts, dates, amounts, locations, contact information) are captured using STABLE PLACEHOLDER LABELS rather than real values. The committed fixture preserves the operator content's STRUCTURAL SHAPE (scope / agents / orchestration / autonomy / phases) verbatim while keeping all third-party identifying information out of the distributed artifact. A real-label-to-placeholder mapping file lives on the operator's local disk outside any distributed repository. Operators using the wizard for sensitive content can adopt the same structural-anonymization discipline.

**Operator-facing notes:**

- The same generator pipeline (`wizard/scripts/generate_bundle.py` + `wizard/scripts/lib/generator.py`) is exercised; no version bump, no API change.
- The wizard's `wizard-proposes-user-confirms` operating principle (per `wizard/CLAUDE.md` rule 5) is exercised at both the derivation surface (operator answers → Claude proposes derived content → operator confirms/adjusts) and the review surface (operator reviews generated documents → Claude proposes per-document verdict + surprises → operator confirms/adjusts). Both surfaces are bootstrap-grade (Claude-facilitated, ad-hoc); designed-mechanism implementation of the interview surface is forthcoming in a later release.
- No operator action required at this release. Operator projects produced via earlier paths continue to be unaffected.

- Source-Meta-Commit: `ca22c00`
- Public repo commit: `5f2fe67`

---

## 2026-05-22 — foundation-bundle generator pipeline + first internal generation event

**Public-facing change:** the wizard distribution now includes a foundation-bundle generator pipeline. A new library at `wizard/scripts/lib/generator.py` and a new CLI at `wizard/scripts/generate_bundle.py` together emit an operator-project bundle from a source foundation bundle plus a set of operator inputs supplied as JSON. The first internal generation event used the existing `v0.3.0` prerelease bundle as the source and synthetic placeholder inputs; the run produced seven foundation documents (`vision.md`, `prd.md` as a schema-only stub, `approach.md`, `execution_plan.md`, `technical_architecture.md`, `test_cases.md`, `audit_framework.md`) plus an operator manifest at `.wizard/manifest.yaml` carrying the foundation-bundle version, the source bundle's published commit, and the wizard generator code identity at emission time.

**Honest characterization.** This release is an INTERNAL first-fire milestone. The synthetic inputs do not represent a real operator system, and this release does not constitute operator-fit validation, known-tester recruitment, or a stability commitment. v1.0.0 promotion remains deferred until interview-driven generation and additional shape support (markdown agents, other system shapes) land in subsequent releases.

**Operator-facing notes:**

- The generator is stdlib-only — no Python package installation is required on the operator side to run it.
- The generator emits its operator manifest as deterministic text with a tight field set: `foundation_bundle_version`, `source_commit`, `generator_version`, and a per-file `files:` map carrying `managed:` / `base_hash:` / `current_hash_last_seen:` / `local_modifications:` / `merge_strategy:` per file. Package-side fields stay in the foundation-bundle's own `manifest.yaml`; the operator manifest is deliberately disjoint so downstream validators can detect operator vs. package context unambiguously.
- The wizard generator code identity is recorded automatically at generation time. The generator refuses to emit when the wizard build state is not clean, so the recorded identity always points to a published wizard state. A `--permissive-dirty` flag exists for development use and should not be used to produce v1.0.0+ bundles.
- The `prd.md` template ships as a schema-only stub at this prerelease: the operator authors content for the four canonical sections (Vision Link, Persona / JTBD, Functional Requirements, Non-Functional Requirements) per the section schema shipped at `wizard/foundation-bundles/v0.3.0/schemas/section-schema.yaml`. A full `prd.md` template is deferred to a future release when interview-driven PRD authoring lands.

No operator action required at this release. Operator projects produced via earlier paths continue to be unaffected.

- Source-Meta-Commit: `c37067f`
- Public repo commit: `6de09d7`

---

## 2026-05-21 — foundation-bundle-v0.3.0 prerelease package

**Public-facing change:** first concrete per-version foundation-bundle package activated at `wizard/foundation-bundles/v0.3.0/` with `status: prerelease` in the public registry. The package is self-contained: own `schemas/section-schema.yaml`, `templates/` (six foundation-doc `.md` files: vision, approach, technical_architecture, execution_plan, test_cases, audit_framework), `baselines/` (six per-template hash baselines), `manifest.yaml`, and `migration-manifest.yaml`. Section schema content is unchanged from the prior `v0/` schema-layer state — the package is a new layout/addressability layer over the same schema, not a schema revision.

The wizard's foundation-bundle layout convention is also updated in this release: per-version package directories (`v0.3.0/`, eventually `v1.0.0/`) may exist for pre-v1 prerelease packages as well as stable v1.0.0+ releases, decoupling directory layout from v1.0.0 stability commitment. The `v0/` schema-layer canonical directory continues to track rolling schema migration history. v1.0.0 promotion remains the explicit stability-commitment trigger and is deferred until the wizard's foundation-bundle generator + generator-version-identity mechanism are wired in subsequent releases.

No operator action required at this prerelease — the package is a structural prerelease ahead of the wizard's foundation-bundle generation pipeline going live. Operator projects continue to be unaffected.

- Source-Meta-Commit: `15757c5`
- Public repo commit: `eb3ce61`

---

## 2026-05-20 — Templates root + docs _index.md inventory updates (operator-impact minimal)

**Public-facing change:** two `_index.md` template-inventory files brought current. Specifically: `wizard/templates/root/_index.md` now lists `wizard_feedback.md` (template was already in the directory; the inventory pointer was just stale); `wizard/templates/docs/_index.md` now lists `how_your_system_works.md` (same shape — template existed, inventory was stale). No template content changed; no behavior change for operators running the wizard. This release accompanies build-side standup of operating-doc template variant/readiness policy (build-side governance work; not exposed in this distribution beyond the inventory fixes named above).

- Source-Meta-Commit: `ef84afd`
- Public repo commit: `c919e8a`

---

## 2026-05-20 — Distribution boundary v1 + cumulative interview content updates (since 2026-05-04)

**Public-facing change:** the wizard distribution now ships with cleaner internal language across the interview flow and supporting modules. Build-side provenance references (slice IDs, issue identifiers, internal governance paths) have been removed from operator-facing content; where references were load-bearing for semantic clarity, neutral version IDs (e.g., `foundation-bundle-v0.1`) replace them. This release also adds:

- A new `foundation-bundles/v0/` directory with the canonical `schemas/section-schema.yaml` (machine-readable section schema for the seven foundation doc types, with shape-extension metadata), `migration_manifest.yaml` (target-owned migration manifest stub), `baselines/<template>.hash.yaml` (per-template drift-detection hashes), and `README.md` describing the directory.
- A new `handoff_contracts/shape_detection_v0.md` defining the shape-detection handoff structure that downstream wizard surfaces consume.
- A new `shape_detection.md` canonical implementation spec for the shape-detection module (probe inventory, confidence rubric, lifecycle phases, stop conditions, control matrix).
- New interview helper modules: `_foundation_only_mode_gate.md`, `_pre_step_05_recheck.md`, `_pre_step_08_recheck.md`, `_stop_condition_reevaluate_loop.md`.
- A new `registry/` directory with `foundation-bundles.json` (version index) + README.
- A new `scripts/` directory with `bundle_hash.py` (hash-baseline tool for foundation-bundle drift detection) + supporting library.
- A new `templates/documents/` directory with the foundation-doc templates the wizard uses to generate operator-project artifacts.
- A new `test_fixtures/` directory with synthetic fixtures the wizard's internal validation surfaces exercise (operator-relevant for understanding the foundation-only-mode behavior + stop-condition reevaluate loop).
- Source-Meta-Commit: `9d6299f`
- Public repo commit: `247a264`

This release covers cumulative changes since the prior subtree publication at `2d28da0` (2026-05-19). The intervening build-side work that materialized in this distribution was substantial; the operator-facing summary above focuses on what changes for someone running the wizard.

---

## 2026-05-04 — v0 license + IP posture ratified

**Public-facing change:** added `LICENSE` (MIT, copyright 2026 Mark Tobias), `GENERATED_OUTPUTS.md` (operator's free-use grant for wizard-generated project content), and this `CHANGES.md` (canonical public release-notes + provenance manifest). Closes the prior "all rights reserved" default state for the public repository.

- Source-Meta-Commit: `7703dd7`
- Public repo commit: `bfc327e`

---

## Provenance discipline

- Every change to `wizard/` that reaches the public repo via `git subtree push` should be recorded above.
- The canonical authority is this file; commit messages may copy the same information but never replace it.
- For substantial structural changes, include a public-facing summary only. Do not reference private build-project governance, review records, or local paths.
- This file lives inside the public subtree. Its content is public-readable; treat all entries accordingly.
