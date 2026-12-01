# Git Branch History Grooming (Instructions)

## Overview

This skill helps restructure, polish, and clean up git commit history in the current branch before merging. Use it to create atomic, well-organized commits that tell a clear story.

**Guiding Principle:** When rewriting commit titles, shift the perspective from what changed in the code to what it enables for the user. Describe the user-facing outcome, not the implementation detail. E.g., `Enable automatic terminal discovery` not `Add DEVICES_READ to Square OAuth scopes`.

**When to use this skill:**
- After receiving review feedback that requires changes across multiple commits
- When commits have become messy during development
- Before creating a PR to ensure clean history
- When CI blocks merge due to fixup commits

> **[OVERRIDE DETECTED]** — ~1100 lines against the 200-line budget
> (GH-1705). History rewriting is the one workflow where a skipped
> guard loses commits: the Phase 0 open-thread refusal, the remote
> base resolution, the Strategy B tag → pin → ancestor-check → soft
> reset sequence and the force-push-with-lease rules are interleaved
> with the strategies they protect, and a reader of one strategy needs
> the guard beside it. **Split plan:** move § Common Scenarios,
> § Best Practices, § Commit Message Conventions and § Troubleshooting
> (~290 lines, the file's tail from § Common Scenarios on) to
> `references/` first; if the file
> still passes ~800 lines, split Strategies A–E into one reference
> file each and keep the Phase 0–2 decision flow inline.

## Orchestration

This skill follows `references/task-orchestration.md` patterns.
Read that file for full context on auto-advance and batched
decision queues.

**Auto-advance:** Complete each phase and immediately start the
next — no checkpoints the resolver did not ask for. Never pause
between phases to ask "should I continue?".

**REQUIRED: Create tasks before ANY work.** Execute these
`TaskCreate` calls at startup:

1. `TaskCreate(subject="Analyze commit history", activeForm="Analyzing commits")`
2. `TaskCreate(subject="Choose restructuring strategy", activeForm="Choosing strategy")`
3. `TaskCreate(subject="Execute restructure", activeForm="Restructuring commits")`
4. `TaskCreate(subject="Push and update PR references", activeForm="Pushing changes")`

Set dependencies: strategy blocked by analysis, execute blocked
by strategy, push blocked by execute.

**Nested-mode exemption:** When invoked as a nested skill within
a parent orchestrator (e.g., via `Skill()` from `dev10x-coding:work-on`),
startup task creation is optional — at most 1 summary task. See
`references/task-orchestration.md` § Delegated Invocation Exception.

**Scope of nested-mode exemption:** The exemption covers only
`TaskCreate` calls (task tracking overhead). It does NOT exempt
`REQUIRED: AskUserQuestion` decision gates — the Phase 2
strategy selection gate must still fire even in nested mode,
because the parent cannot predict which grooming strategy is
appropriate. The parent's "Full shipping pipeline" selection
establishes *intent to groom*, not *which strategy to use*.

**NEVER auto-select a grooming strategy on your own judgement.**
Call `mcp__plugin_dev10x_cli__resolve_gate(gate="history_rewrite",
context={"provably_safe": <true for fast-exit, a `fixup!`/`squash!`
autosquash, or a message-only mass rewrite; false when the only
viable path is a Full restructure or an interactive reorder>})` and
branch on `effect`. `provably_safe` is the one key the
`history_rewrite` toggle reads (`auto-advance-if-safe`); a
`destructive` flag alone leaves it at its `False` default, so a
fixup-only groom resolved to `ask` on every autonomous session
(GH-1656).
On `ask` you MUST present the `AskUserQuestion` gate for strategy
selection — even when invoked from a parent orchestrator that has
chosen "Full shipping pipeline". Auto-selecting autosquash because
it is "Recommended" is a gate bypass: the recommendation is a
default hint for the user, not permission to skip the gate.
Anti-pattern (GH-458): agent ran `git autosquash-develop` without
presenting the strategy gate in nested mode.

**The resolver wins over nested mode (GH-591).** GH-458 (never
auto-select, even nested) and GH-530 (an autonomous posture
auto-selects silently) only conflict if read as peers — they are
not. The resolved `effect` is the deciding axis, and nesting never
re-imposes a gate the resolver auto-advanced. Do NOT read
`friction_level`, `active_modes`, or any session file to second-
guess it. The `history_rewrite` floor does the carve-out for you:
an `auto-advance` covers only deterministic, non-destructive
strategies (fast-exit, autosquash of `fixup!` commits, message-only
mass rewrite) passed as `provably_safe: true`, and passing
`provably_safe: false` returns `ask` — a
history-destroying operation with no deterministic answer is the
one case the supervisor confirms however autonomous the session is.
See Phase 2 for the auto-select rules.

## Workflow

### Phase 0 Precondition: Refuse a background rebase onto a new base with open threads (GH-68, Fix E)

Rebasing a PR onto a new base while review threads are open rewrites
every SHA the replies link and moves the code under the reviewers'
anchors. Reviewers who are mid-conversation expect the branch they
are reading to stay on its base until they resolve their threads.

**Scope (GH-2008).** This precondition covers only a **rebase onto a
new base** (conflict resolution, a re-sync onto a moved base). A
**fixup squash** is never refused here on open threads: which fixups
may be squashed is a question of their source, answered in Phase 0a,
which keeps every human-round fixup — including any fixup touching a
line an open thread is anchored on — and lets Phase 4 re-point the
replies. Refusing the squash on PR state alone left
`dev10x-coding:gh-pr-monitor` with no route for a fixup-only
history-lint failure. `references/fixup-source.md` records this as the
one PR-state exception.

**Hard rule:** When git-groom is invoked **as a nested skill from
`dev10x-coding:gh-pr-monitor`** (or any other background agent) to
rebase onto a new base, refuse if any unresolved review thread
exists. The supervisor's main session may still rebase under their
direct control — only agent-initiated rebasing is blocked. A run whose
only job is squashing fixups skips to Phase 0a.

**Detection:**

1. Determine the invocation context. The parent skill MUST pass
   `invoker={parent-skill-name}` in the args (e.g.,
   `invoker=dev10x-coding:gh-pr-monitor`). Absent any `invoker=` arg,
   assume the invocation is supervisor-driven and skip this
   precondition.

2. If the run's only job is squashing fixups — no rebase onto a new
   base, no reorder, no reword, which is every run
   `dev10x-coding:gh-pr-monitor` starts for a history-lint failure or
   its Phase 2.6 — skip steps 3-4 and go straight to Phase 0a.
   Phase 0a, not the thread count, decides what may be squashed.

3. Otherwise, if `invoker` matches `dev10x-coding:gh-pr-monitor` or
   another background-agent skill, fetch the PR and count unresolved
   threads via MCP tools:

   - `mcp__plugin_dev10x_cli__pr_detect()` → returns `pr_number`
     (skip the precondition if no open PR exists — there are
     no permalinks to break)
   - `mcp__plugin_dev10x_cli__pr_comments(action="list",
     pr_number=N, unresolved_only=True)` → returns the root
     comments of every unresolved thread; the count is the
     length of the returned `comments` list

4. If the count is greater than zero, refuse the rebase:

   ```
   BLOCKED: groom-refused-open-threads <count>

   git-groom refused: {count} unresolved review threads exist on
   this PR. Rebasing onto a new base now would move every SHA the
   thread replies link and the code under the reviewers' anchors.

   Open threads mean a reviewer is mid-conversation. Wait for
   thread resolution before rebasing, or invoke git-groom from
   the supervisor's main session (without
   `invoker=dev10x-coding:gh-pr-monitor`) if you explicitly want to
   override. Squashing fixups is not refused: it runs Phase 0a.
   ```

   Exit non-zero. Do NOT continue to Phase 1.

5. If zero unresolved threads OR `invoker` indicates supervisor
   session, proceed to Phase 0a normally.

### Phase 0a: Fixup Source Guard (GH-2008)

Fixups alone are not a sign that a human is mid-review: the review
loop, CI fixes and bot-comment fixes make them too.
Classify every `fixup!` / `squash!` on the branch as agent-owned or
human-round with the one rule in
[`references/fixup-source.md`](references/fixup-source.md) — an author
comment on a human thread holds a commit link to it, or (fail-safe) it
touches a line an unresolved human thread is anchored on.

1. **No human-round fixup** → continue; every fixup is squashable.
2. **Human-round fixups, signed off** (that file § Sign-off check:
   `squash_answer_status` returned `verdict: squash`, or, attended,
   the supervisor is that round's reviewer and said yes in this
   session; an `APPROVED` review alone is not a sign-off) → continue;
   squash them all. On the tool path, push with
   `push_safe(args=["--force-with-lease=<branch>:<head_sha>", "origin",
   "<branch>"])` using the tool's reported `head_sha`, so a push that
   landed after the read is never overwritten.
3. **Human-round fixups, no sign-off** → squash only the agent-owned
   ones (that file § Squashing only agent-owned fixups) and keep the
   human-round ones as `pick`.
   With no agent-owned fixup to squash, make no rewrite.
   Either way print
   `Groom kept <n> human-round fixups: awaiting <reviewer> sign-off`.
   Under a parent, the caller runs the sign-off ask. Invoked
   standalone (no parent plan owns a Groom step), run that file §
   Asking the human to sign off yourself, then stop.

**The kept set binds every later phase.** Phase 2's auto-select, the
strategy gate's **Fixup** option and Strategy A all read it: with a
kept human-round fixup, "Fixup" means the `rebase_groom` sequence from
that file, never `git autosquash-develop` or `--autosquash`, which
squash every `fixup!` they find.

This guard replaces any caller-side deferral: an orchestrator never
parks the groom step on PR state, it invokes this skill, which reads
the source and still resolves the `history_rewrite` gate.

### Phase 0b Precondition: Pre-merge Spec Drift Check (GH-173)

Before squashing or rewriting commit history, verify the
canonical spec at `docs/specs/<TICKET-ID>.md` still matches the
code on the branch. Grooming locks in whatever shape the branch
has — if behavioural drift exists, the merge would land code
that contradicts the spec, and every future agent generating
from that spec would silently regenerate the wrong behaviour.

**No-op rule.** If `docs/specs/<TICKET-ID>.md` does not exist,
skip this phase silently. Projects that haven't adopted SPDD
scoping continue as before.

**Check:**

1. Extract `<TICKET-ID>` from the branch name.
2. **Presence** — `Read(file_path="docs/specs/<TICKET-ID>.md")`. A
   "File does not exist" result is the no-op signal: skip this phase
   silently. Use `Glob(pattern="docs/specs/*.md")` instead when the
   ticket ID is not yet resolved and you need to see whether the
   project uses SPDD specs at all.
3. **Drift** — only when step 2 found the file, call
   `detect_drift(spec_path=..., project_root=...)` from
   `dev10x.core.spec` and branch on `report.has_behavioural`:
   behavioural drift fails closed (below); structural drift warns.

Do NOT probe for the spec with `ls docs/specs/` or `python3 -c
"...Path.exists()"` (GH-997). Both are steered elsewhere by the
command-skill map — `ls` into `Read`/`Glob`, `python3 -c` into a
`~/.claude/tools/` script — so a literal reading of a
`spec_path.exists()` snippet costs a rejected call before the phase
even starts. `Read`/`Glob` return the presence answer directly, which
is the only signal the no-op rule needs.

**Fail-close on behavioural drift.** Print the same `BLOCKED:`
contract used in Phase 0:

```
BLOCKED: groom-refused-spec-drift behavioural

git-groom refused: spec drift detected at
docs/specs/{TICKET-ID}.md. Behavioural drift means the code
no longer matches the spec's Requirements / Acceptance Criteria
/ Safeguards sections. Squashing pre-merge would lock the
contradiction into history.

Run `dev10x-scoping:spec-update` to fix the spec first (Golden Rule:
fix the prompt, then regenerate), then re-invoke git-groom.

To override (rare — only when the spec is intentionally being
retired with this merge), pass `--skip-spec-check` explicitly.
```

Exit non-zero. Do NOT continue to Phase 1.

**Warn on structural drift.** Allow the groom to continue, but
surface a warning that `dev10x-scoping:spec-sync` should run before the
next session:

```
WARNING: structural spec drift detected at
docs/specs/{TICKET-ID}.md. The Architecture / Implementation
Steps sections describe a different code shape. Consider running
`dev10x-scoping:spec-sync` after this merge so the next agent generating
from this spec gets the right file layout.
```

This precondition uses the shared `dev10x.core.spec.drift_detector`
module so `gh-pr-respond` and `git-groom` agree byte-for-byte
on what counts as drift.

### Phase 1: Analyze Current State

Analysis is read-only and belongs to **this skill** — see the note on
work-on's never-self-assess rule at the end of this phase.

**Primary path — always anchor on `origin/<base>` (GH-486, GH-997):**

```bash
# Identify the base commit for rebasing (fork-point against the remote)
git merge-base --fork-point origin/develop HEAD

# View commits in current branch (relative to the remote base)
git log --oneline origin/develop..HEAD

# See what files changed in each commit
git log --oneline --stat origin/develop..HEAD
```

**Rename-first candidates (GH-1629).** Also list commits that move
files *and* edit them — they review as a delete plus an add:

```bash
git log -M30% --name-status --format='--- %h %s' origin/develop..HEAD
```

Any `R<nnn>` line with `nnn < 100` is a candidate; `R100` is already a
pure rename. Report them in the analysis summary. Detection rules and
the uncommitted-work caveat are in
[`references/rename-first-split.md`](references/rename-first-split.md).

These shapes are declared in this skill's `allowed-tools`
(`Bash(git log:*)`, `Bash(git merge-base:*)`), so they run without
per-call approval. Substitute the detected base for `develop` —
resolve it via `mcp__plugin_dev10x_cli__detect_base_branch` rather
than assuming.

**Why `origin/<base>` and not the bare local ref:** local `develop`
lags `origin/develop` after rebase-merge, long-lived feature work, or
worktrees sharing an outdated ref — anchoring on it mis-computes the
commit range. The bare `git log --oneline develop..HEAD` /
`git merge-base develop HEAD` forms are a **fallback only** for when
the remote is unreachable; when you use them, say so and treat the
range as provisional.

For the rebase itself (Phase 3+), pass the **bare** branch name to
`mcp__plugin_dev10x_cli__rebase_groom` — it qualifies the name to the
`origin/<base>` remote-tracking ref automatically and reports a
`base_notice` when the local ref lags. `rebase_groom` requires a
sequence file, so it is the execution wrapper, not a read-only
analysis tool; the commands above remain the analysis path.

**SHA Staleness Warning:** Record SHAs at analysis time only for planning.
Before writing any execution scripts (message files, sequence editor),
always re-run `git log --oneline <base>..HEAD` to get the current SHAs.
Any commit (rebase, amend, reset) changes all descendant SHAs. Using
analysis-time SHAs in execution scripts will silently target wrong commits.

**This phase does not violate work-on's never-self-assess rule
(GH-997).** `dev10x-coding:work-on` forbids the *orchestrator* from inspecting
commit history to predict whether grooming is needed — before or after
delegating. That prohibition is scoped to the caller, outside this
skill. Phase 1 is the groom's own first step, and the strategy decision
it feeds belongs to Phase 2's gate. An agent that delegated correctly
is not breaking the rule by running these commands here.

### Phase 2: Choose Strategy

After analysis, queue the strategy decision in task metadata.
If no other tasks are running, present immediately. Otherwise
the orchestrator batches it with other pending decisions.

Mark the phase transition: `TaskUpdate(taskId=strategy_task, status="pending", metadata={"decision_needed": "Which restructuring strategy?", "options": ["Fixup", "Full restructure", "Mass rewrite", "Interactive rebase"]})`

**At strict/guided level:**

**REQUIRED: Call `AskUserQuestion`** (do NOT use plain text, call spec: [ask-restructuring-strategy.md](./tool-calls/ask-restructuring-strategy.md)).

The "Recommended" marker is **conditional on fixup presence** — fixup
commits are the discriminator between the two common requests:

- Fixup (Recommended when `fixup!`/`squash!` commits exist) — Small
  targeted fixes applied to specific commits
- Full restructure (Recommended when no fixups exist) — Reset all
  commits, rebuild from scratch as atomic layer/component commits
- Mass rewrite — Non-interactive message rewrite from JSON
- Interactive rebase — Full manual control over commit order
- Rename-first split (Recommended when candidates exist) — offered only when
  Phase 1 found rename-first candidates; splits each into a pure
  rename commit and the edit commit (Strategy E)

Rationale: if fixups exist, the user almost always wants them applied;
if there are no fixups, a "full restructure" is the probable request.
Rename-first candidates take the recommendation over Full restructure:
a move-plus-edit commit is the specific shape a reviewer pays for.

**At adaptive level (GH-530):**

Auto-select strategy based on commit analysis. **Fixup presence is the
primary discriminator** — if fixups exist, apply them; if there are no
fixups, a full restructure is the probable request:

- Single clean commit, no fixups, message OK → **fast exit**
  with "Nothing to groom" (GH-776). This keeps the decision
  within the groom skill rather than the orchestrator.
- **Fixup commits present → auto-select "Fixup" and apply them.**
  The presence of `fixup!`/`squash!` commits is the strongest signal
  the user wants targeted squashing, not a rebuild. "Apply" covers
  only the fixups Phase 0a left squashable: with a kept human-round
  fixup, run the `rebase_groom` sequence, never plain autosquash.
- **Rename-first candidates present → auto-select "Rename-first
  split" (GH-1629)**, after the Fixup pass when fixups also exist.
  It is deterministic and content-preserving — the tree-equality
  post-condition proves it — so pass `destructive: false`.
- No fixups, only message issues → auto-select "Mass rewrite"
- Mixed structural issues → auto-select "Fixup" (safest default)
- **No fixups and structural reorganization is needed → "Full
  restructure" is the probable request.** Because that path is
  destructive (soft reset + rebuild), do NOT auto-execute it — fire
  the strategy `AskUserQuestion` gate with Full restructure as the
  recommended option (see the destructive-ambiguity carve-out below).
- No `AskUserQuestion` call — execution continues uninterrupted
  (except the destructive Full-restructure case above)

**Applies even when nested (GH-591).** The nested-mode rule does
not re-impose a gate the resolver auto-advanced (see the
gate-resolution note near the top of this file). Every bullet above
is deterministic and non-destructive, so auto-selecting them
honors both GH-458 (no silent destructive rewrites) and GH-530
(no AFK prompts).

**Carve-out — destructive ambiguity still gates (GH-591).** If
commit analysis cannot resolve to one of the deterministic options
above and the only viable path is a destructive Full restructure
(soft reset + rebuild) or an interactive reorder, pass
`provably_safe: false` to `resolve_gate` and fire the strategy
`AskUserQuestion` gate on the `ask` it returns. A
history-destroying operation with no deterministic answer is the
one case the supervisor must confirm however autonomous the
session is.

See `references/friction-levels.md` for the universal model.

After selection, update the execute task description with the
chosen strategy and auto-advance into Phase 3.

### Phase 2b: Target-Shape Gate (Full Restructure only)

When Strategy B (Full Restructure) is selected, agree the target
shape with the supervisor BEFORE running `git reset --soft <base>`
— the gate captures five axes (final location, layer-per-commit,
tests-with-subject, ticket/PR-boundary split, repository/DAL
extraction) and names the atomicity criterion the rebuild must
satisfy. See [`references/target-shape-gate.md`](references/target-shape-gate.md)
for the full gate spec and the `AskUserQuestion` call. This phase
does not apply to Strategies A, C, or D.

### Phase 2c: Backup Tag (REQUIRED before soft reset)

Immediately before `git reset --soft <base>` in Strategy B, create
`git tag -f groom-backup-<branch-slug> HEAD` so the pre-rebuild tree
is recoverable by name. See
[`references/tree-reconstruction.md`](references/tree-reconstruction.md)
for the tagging convention and the tree-equality assertion this tag
enables at the end of Phase 3.

### Phase 3 Precondition: Stash Guard

Before any rebase operation, check for unstaged changes that
would cause `git rebase` to fail:

```bash
git status --porcelain
```

If unstaged changes exist (e.g., lock files, generated files),
set them aside under a tag only this run knows. The stash stack is
shared by every worktree and session of the repo, so a bare
`git stash pop` can restore another session's entry (GH-1703):

1. Stash with a unique tag:
   `git stash push -u -m groom-guard-<branch-slug>-<timestamp>`
2. Capture this entry's SHA: `git stash list --format='%H %gs'`,
   and take the line whose subject ends with the tag
3. Run the rebase strategy
4. Restore by SHA, never by position: `git stash apply <sha>`
5. Drop the entry: re-list with `git stash list --format='%gd %gs'`,
   find the tag's current `stash@{n}`, then `git stash drop stash@{n}`

Never `git stash pop` or a bare `git stash` here.

This prevents the common failure: `error: cannot rebase: You
have unstaged changes.` — which halts the entire groom pipeline.

#### Strategy A: Fixup Commits (for small targeted changes)

Use when making small fixes to specific commits.

**Phase 0a decides the tool (GH-2008).** `git autosquash-develop` is
allowed only when Phase 0a kept no human-round fixup. When it kept
one, build the sequence file by hand — `fixup` for each squashable
commit, moved under its target; `pick` for each kept human-round
`fixup!` — and run it through `mcp__plugin_dev10x_cli__rebase_groom`
(see `references/fixup-source.md` § Squashing only agent-owned fixups).

```bash
# Create a fixup commit targeting a specific commit
git add <files>
git commit --fixup=<target-commit-sha>

# Simple autosquash — ONLY when Phase 0a kept no human-round fixup:
git autosquash-develop

# Custom sequence (reordering, message rewrites, splits):
# 1. Create unique seq file: /tmp/Dev10x/bin/mktmp.sh git rebase-seq .txt
# 2. Write sequence to the returned path
# 3. Run: ${CLAUDE_PLUGIN_ROOT}/skills/git/scripts/git-rebase-groom.sh <path> develop
```

**Key insight:** For pure autosquash (squashing fixup commits into their targets) — and only when Phase 0a kept no human-round fixup — use `git autosquash-develop` — an alias that wraps `GIT_SEQUENCE_EDITOR=true git rebase -i --autosquash $(git merge-base develop HEAD)` internally, avoiding env-prefix and subshell permission friction. The rebase script (`git-rebase-groom.sh`) replaces the todo with your sequence file, so commits not listed in the file are dropped. Only use the script when you need custom sequence control.

#### Strategy B: Full Restructure (for major reorganization)

Use when commits need complete reorganization. The target-shape gate
(Phase 2b) and backup tag (Phase 2c) MUST both complete before the
soft reset below runs:

**Pin the reset target once, as a SHA (GH-1683).**
The target is the branch's fork point, `git merge-base origin/<base> HEAD`,
recorded as a literal SHA and reused for every later step.
Never reset onto the branch ref itself (`origin/<base>`, `develop`):
when the base has advanced past the fork point, `reset --soft` keeps
HEAD's tree, so the rebuilt commit silently reverts every base-branch
PR merged since — and the tree-equality check cannot see it, because
the tree never changed.

```bash
# Phase 2c: tag the pre-rebuild tip first
git tag -f groom-backup-<branch-slug> HEAD

# Pin the target: copy the printed SHA, use it literally below
git merge-base origin/<base> HEAD

# Precondition: the target must be an ancestor of HEAD (abort otherwise)
git merge-base --is-ancestor <target-sha> HEAD

# Record the branch's own file set (files its own commits touch)
git log --format= --name-only --no-merges <target-sha>..groom-backup-<branch-slug>

# Soft reset to the pinned SHA, keeping all changes staged
git reset --soft <target-sha>

# Post-reset check: staged paths must equal the file set above
git diff --cached --name-only <target-sha>
```

Any staged path absent from the branch's own file set means the
target is not the fork point — base-branch work (or a merge from the
base) sits between the target and the tip.
Abort and restore with `git reset --hard groom-backup-<branch-slug>`;
do not rebuild on top of it.

**Execute the rebuild via the documented plumbing recipe**, not ad
hoc `git commit -m` calls — see
[`references/tree-reconstruction.md`](references/tree-reconstruction.md)
for the full non-interactive `git reset HEAD` → `git add -f` →
`git write-tree` → `git commit-tree ... -F <msgfile>` loop, its
partition-completeness check, and the required tree-equality
assertion (`git diff groom-backup-<branch-slug> HEAD`) before Phase
3's force-push.

##### Granularity & cohesion

A "full restructure" decomposes the branch — it does **not** collapse it.
**"Full restructure" ≠ squash-to-one.**
Squash-to-one is the *Fixup* strategy's outcome (Strategy A), not a full
restructure; producing a single commit here is the opposite of what was
asked.

When rebuilding the atomic commits, make each one:

1. **Small — the smaller the better, up to a point.**
   Commit-per-class is *too* granular.
   The unit is a coherent layer/component, not a single file or symbol.
2. **Separated by architectural layer and component.**
   Each layer gets its own commit, ordered bottom-up by dependency so
   each commit builds on the ones before it.
3. **Highly cohesive — tests and fakers ship in the SAME commit as the
   production code they cover.**
   A commit carries its own verification; do not split tests or fakers
   into a separate "add tests" commit.
4. **Autonomous.**
   Each commit should build / typecheck / test in isolation and in
   dependency order.
   Pre-commit stashing of unstaged files already gives a good isolation
   signal — staging whole files per layer means each commit's hooks run
   standalone.

**Layer → commit example** (from a Square payments terminal branch,
ordered bottom-up):

| # | Commit (layer / component)              | Example modules                              |
|---|-----------------------------------------|----------------------------------------------|
| 1 | API facade / client adapters            | `payments.square.client.*`                   |
| 2 | service adapter / aggregator + its DTO  | `payments.square.terminal` + `dto`           |
| 3 | transport / GraphQL layer               | `payments.api.queries`                       |

**Re-run Phase 4 for every rewritten SHA.** A multi-commit split orphans
more PR permalinks than a single squash does — each new commit boundary
is a new SHA — so the PR-reference refresh in Phase 4 (Update PR
References) must run for *all* rewritten commits, not just the tip.

#### Strategy D: Non-Interactive Mass Rewrite (for bulk message updates)

Use when rewriting many commit messages without structural changes (no
splits, squashes, or file renames beyond what the commits already have).
Fully automatable — no interactive editor required.

Create the config file with `mcp__plugin_dev10x_cli__mktmp`
(`namespace="git"`, `prefix="groom-config"`, `ext=".json"`) and write
the config to the returned path.

**Primary (MCP tool):** Call `mcp__plugin_dev10x_cli__mass_rewrite`
with `config_path=<config-path>` and `cwd=<absolute worktree path>`.
It runs unattended and never prompts for approval.
A conflict returns `conflict: true` with `conflicted_files`.

**Fallback (script):** Only when the MCP server is unavailable:
```bash
/tmp/Dev10x/bin/mktmp.sh git groom-config .json
${CLAUDE_PLUGIN_ROOT}/skills/git-groom/scripts/mass-rewrite.py <config-path>
```
Either path creates its own isolated workdir under `/tmp/Dev10x/git/`.

Config format:
```json
{
  "base": "develop",
  "commits": {
    "abc1234": "New outcome-focused message",
    "def5678": {
      "message": "New message with file renames",
      "renames": [["old/path/file.md", "new/path/file.md"]]
    }
  }
}
```

The script validates SHAs against the current log before doing anything,
prints a preview of all commits (marking which will be rewritten), then
runs the full rebase unattended. See the script docstring for details.

**Manual steps (reference / fallback):** The script implements the
following steps — useful to understand internals or when the script
cannot be used.

**Step 1:** Re-check current SHAs (never use analysis-time SHAs):
```bash
git log --oneline $(git merge-base develop HEAD)..HEAD
```

**Step 2:** Create an isolated workdir for this groom session:
```bash
/tmp/Dev10x/bin/mktmp.sh -d git groom
```
Store the returned path as `$WORKDIR`.

**Step 3:** Write one message file per commit to rewrite using the Write tool:

```
Write $WORKDIR/msgs/<7-char-sha>:
Enable user login with HMAC session auth
```

Repeat for each commit needing a new message. The Write tool creates
parent directories as needed.

**Step 4:** Write the complete rebase sequence using the Write tool:

```bash
/tmp/Dev10x/bin/mktmp.sh git rebase-seq .txt
```

Write to the returned path:
```
pick <oldest-sha> First commit
exec git commit --amend -F $WORKDIR/msgs/<oldest-sha-short>
pick <sha> Second commit with git mv
exec git mv old/path new/path && git commit --amend -F $WORKDIR/msgs/<sha-short>
pick <newest-sha> Third commit (no rewrite needed)
```

Oldest commit at top.

**Step 5:** Run the non-interactive rebase:
```bash
${CLAUDE_PLUGIN_ROOT}/skills/git/scripts/git-rebase-groom.sh <seq-path> develop
```

`GIT_EDITOR="true"` suppresses the commit message editor for `--amend`
so the rebase runs fully unattended.

#### Strategy E: Rename-First Split (for file moves, GH-1629)

Use when Phase 1 reported rename-first candidates. Each candidate
commit becomes two: a 🚚 rename commit with zero content change (it
reviews as `R100` entries), then the original commit's edits with its
original message. Runs unattended through `git-rebase-groom.sh` with
two `exec` lines per candidate — `git mv` + commit on the parent tree,
then `git read-tree -u --reset <C>` + `git commit -C <C>`.

Backup tag first, verify each rename commit lists only `R100`
entries, and finish with the tree-equality post-condition. The
sequence-file recipe, rename commit title rules, and when not to
split are in
[`references/rename-first-split.md`](references/rename-first-split.md).

#### Strategy C: Interactive Rebase (for reordering/editing)

Use when you need to reorder, edit messages, or split commits:

```bash
git rebase -i <base-commit>
```

Commands in interactive rebase:
- `pick` - keep commit as-is
- `reword` - change commit message
- `edit` - stop to amend the commit
- `squash` - meld into previous commit (keep message)
- `fixup` - meld into previous commit (discard message)
- `drop` - remove commit

### Conflict Resolution During Rebase

When any rebase strategy encounters conflicts, resolve them
inline before falling back to abort + Strategy B:

1. Run `git diff --name-only --diff-filter=U` to list conflicted files
2. For each conflicted file:
   a. Read the file with the Read tool
   b. Identify conflict markers and determine the correct resolution
   c. Edit the file to remove markers and apply the resolution
   d. Stage: `git add <file>`
3. Continue: `git rebase --continue`
4. If conflicts recur, repeat (max 3 rounds)
5. If resolution fails after 3 rounds or conflicts are too complex,
   abort and fall back to Strategy B (soft reset)

**Keeping a pick that became empty (GH-1680).**
When the resolution leaves the pick with no changes (the base already
carries them), a plain `git rebase --continue` **drops the commit
silently** — verified on git 2.53, with no prompt and no warning.
To keep it (e.g. its message records intent the history needs):

1. Take `<sha>` from the `Could not apply <sha>...` line
2. Get a path from `mcp__plugin_dev10x_cli__mktmp(namespace="git")`,
   read the message with `git log -1 --format=%B <sha>`, and Write it
   there
3. `git commit --allow-empty -F <that path>` — commits on the detached
   rebase HEAD with the original title and body
4. `git rebase --continue` — the kept commit stays in the history and
   the remaining picks apply on top

Never `git rebase --skip` for this — it drops the pick the same way.

**MCP tool callers:** When `rebase_groom` or `mass_rewrite` returns
`{"conflict": true}`, the rebase is paused — not aborted. Use the
`conflicted_files` list to resolve, then run `git rebase --continue`
via Bash. Do NOT call `git rebase --abort` unless resolution fails.

### Phase 3: Push Changes

Mark phase transition: `TaskUpdate(taskId=execute_task, status="completed")` then `TaskUpdate(taskId=push_task, status="in_progress")`

**REQUIRED for Strategies B and E — tree-equality assertion before
the force-push.** Run `git diff groom-backup-<branch-slug> HEAD` and
confirm it is empty before continuing. A non-empty diff means the
rebuild changed content, not just commit boundaries — roll back with
`git reset --hard groom-backup-<branch-slug>` and re-run the
reconstruction loop instead of pushing. See
[`references/tree-reconstruction.md`](references/tree-reconstruction.md)
§ "Tree-Equality Post-Condition".

Push through the MCP wrapper, which applies the protected-branch
guard and refuses a lease against a stale base (GH-1703):

```
mcp__plugin_dev10x_cli__push_safe(
    args=["--force-with-lease", "origin", "<branch>"])
```

Treat any payload without `"pushed": false` or an `error` key as
success, then confirm the remote tip moved: `git log -1 --format=%H
origin/<branch>` must equal `git log -1 --format=%H HEAD` (a write
is a request, not a receipt).

**Important:** `--force-with-lease` fails if someone else pushed to the branch, preventing accidental overwrites.

**CI invalidation warning:** Force push triggers new CI runs on
the new HEAD. All previous CI results become invalid. The calling
skill (e.g., `dev10x-coding:work-on`) MUST re-monitor CI after grooming
completes — do not declare CI green based on pre-groom results.

**REQUIRED — re-ready a PR the push drafted (GH-958, GH-1731).** A
force-push resets a published PR to draft, and `pr-draft-on-push.yml`
drafts it on any push; a draft gets no CI. When an open PR exists,
read `isDraft` with `mcp__plugin_dev10x_cli__pr_get` before the push
and again after it. If it was ready before and is a draft now, call
`mcp__plugin_dev10x_cli__pr_ready(pr_number=<n>)` and confirm
`isDraft: false` from its payload. A PR that was already a draft stays
one. Full rule: `.claude/rules/mcp-tools.md` § `pr_ready` after a push.

**REQUIRED — clear a stale review clearance (GH-1008).** A force-push
invalidates a human sign-off for the same reason it invalidates CI:
the commits the supervisor read are no longer the commits under
review. When an open PR exists, drop the durable clearance label after
the push:

```
mcp__plugin_dev10x_cli__pr_labels(pr_number=<n>, action="remove",
                                  labels=["review:cleared"])
```

The call is idempotent — on a PR that was never cleared it is a no-op,
so run it unconditionally rather than probing first. Leaving the label
in place would let `dev10x-coding:gh-pr-request-review` skip its stand-by
clearance gate on rewritten history, silently inheriting a sign-off
for commits nobody reviewed.

### Phase 4: Update PR References (MANDATORY)

**Hard rule:** After force-pushing groomed history, this phase
MUST execute when an open PR exists for the branch. PR body and
summary comment contain stale commit hashes that confuse
reviewers and break permalink traceability. Skipping this phase
leaves stale SHAs in the PR body — detected as PARTIALLY_COMPLIANT
in session 0aa83b83.

**Anti-pattern:** Marking Phase 4 as "optional" or skipping it
because "the PR will be updated later" — the groom skill owns
the full rewrite lifecycle including reference updates.

1. Detect the PR: `mcp__plugin_dev10x_cli__pr_detect()` returns
   `pr_number`; read its `state` with
   `mcp__plugin_dev10x_cli__pr_get(number=<n>)` (GH-1703)
   - If no PR or PR is closed/merged → skip Phase 4, mark done
   - If PR is open → proceed with updates
2. Get the new commit hash(es): `git log --oneline develop..HEAD`
   and record the mapping `old_sha → new_sha` for each commit that
   was rewritten (read it from the pre-rebase reflog snapshot
   captured in Phase 3). A commit that survived as a `pick` maps to
   its own new SHA; only a fixup that was actually squashed maps to
   the commit it was squashed into (GH-2008). A human-round fixup
   kept by Phase 0a is a `pick`, so its reply keeps pointing at that
   fixup — the marker the next groom reads.
3. Update the PR body commit links with new hashes via the
   `mcp__plugin_dev10x_cli__update_pr` MCP tool (auto-permitted under
   `mcp__plugin_dev10x_cli__*`; pass the rebuilt body string):
   ```
   mcp__plugin_dev10x_cli__update_pr(pr_number=<N>, body=<rebuilt_body>)
   ```
4. Update the summary comment (first comment by the author) with new hashes.
5. **Rewrite permalinks in review-thread replies (GH-68, Fix F).**
   The PR body and summary comment are not the only surfaces
   that hold commit permalinks — replies inside review threads
   reference SHAs too (e.g., `Fixed in <permalink>`). After a
   force-push those replies point at orphaned SHAs and 404.

   For each rewritten commit, list every thread comment that
   contains the old SHA and replace it with the new SHA.

   List the thread comments via the MCP tool:

   - `mcp__plugin_dev10x_cli__pr_comments(action="list",
     pr_number=N)` → returns all review-thread comments with
     `id`, `body`, etc. Filter the returned list to those whose
     body matches `/commits?/[0-9a-f]{7,40}` (case-insensitive) —
     both the `/pull/N/commits/<sha>` form and the bare
     `/commit/<sha>` permalink `gh-pr-fixup` posts.

   For each match, substitute `old_sha → new_sha` in the body —
   the full SHA, and any short form of it (7+ leading characters,
   as in a `` [`abc1234`] `` link label), replaced by the same
   length prefix of the new SHA; never match a prefix of an
   unrelated hash — and patch the comment body via the MCP
   tool — never a raw REST PATCH call:

   ```
   mcp__plugin_dev10x_cli__pr_review_comment_edit(
       comment_id=<id>, body=<rewritten_body>, repo="<owner>/<repo>")
   ```

   Top-level PR comments live on a different REST endpoint
   (`/repos/$OWNER/$REPO/issues/comments/$id`) and have their own
   wrapper — `mcp__plugin_dev10x_cli__issue_comment_edit`. Walk
   both surfaces, each through its own tool. This mirrors the
   guidance already stated in `dev10x-coding:gh-pr-respond`
   § Post-Groom SHA Refresh.

   If a SHA is referenced but does not appear in the
   `old_sha → new_sha` map, leave it untouched (it predates the
   groom and is still reachable) and log a warning.

6. If the PR body has a Job Story, preserve it unchanged.

After completing, mark all tasks done: `TaskUpdate(taskId=push_task, status="completed")`

## Common Scenarios

### Scenario 1: Review Comments Need Fixes

```bash
# Make the fix
vim file.py

# Create fixup targeting the original commit
git add file.py
git commit --fixup=$(git log --oneline | grep "original message" | cut -d' ' -f1)

# Squash before pushing — ONLY when Phase 0a kept no human-round
# fixup; otherwise use the rebase_groom sequence from Phase 0a
git rebase -i --autosquash $(git merge-base develop HEAD)

# Push
git push --force-with-lease
```

### Scenario 2: CI Blocks Fixup Commits

Many repos have CI checks that block merging if fixup commits exist:

```bash
# Squash all fixup commits — ONLY when Phase 0a kept no human-round
# fixup; otherwise use the rebase_groom sequence from Phase 0a
git rebase -i --autosquash $(git merge-base develop HEAD)

# The editor opens with fixup commits already positioned - just save and exit
git push --force-with-lease
```

### Scenario 3: Split One Commit Into Two

```bash
git rebase -i <base>
# Mark the commit as 'edit'
# When rebase stops:
git reset HEAD^           # Undo the commit, keep changes
git add -p                # Stage first logical change
git commit -m "First part"
git add .                 # Stage remaining changes
git commit -m "Second part"
git rebase --continue
```

### Scenario 4: Combine Multiple Commits

```bash
git rebase -i <base>
# Keep first commit as 'pick'
# Change subsequent commits to 'squash' or 'fixup'
# Save and edit the combined commit message
```

## Best Practices

1. **Atomic commits**: Each commit should represent one logical change
2. **Meaningful messages**: Follow project conventions (gitmoji, ticket refs, etc.)
3. **Test before pushing**: Ensure each commit in history passes CI individually
4. **Communicate**: If others are working on the branch, coordinate before force pushing
5. **Backup first**: Create a backup branch before complex rewrites:
   ```bash
   git branch backup-before-rewrite
   ```

## Commit Message Conventions

Follow project standards. Common patterns:
- Gitmoji: `PAY-123 Add new feature`
- Conventional: `feat(payments): add new feature [PAY-123]`

Limit title to 72 characters. Add body for complex changes.

**Reuse git-commit's line-length validation.** Any hand-written or
amended message during a groom (e.g. a Strategy B rebuild, or a
`reword` in Strategy C) MUST pass the same ≤72-char title/body-line
check that `dev10x-coding:git-commit` applies before staging. Skipping it
lets a groom introduce a history-lint failure that only surfaces
in CI, after the force-push.

## Troubleshooting

### Rebase Conflicts

When a rebase hits merge conflicts, the groom skill is responsible
for resolving them rather than aborting and asking the user.

**Detection:** Scripts output `CONFLICT_DETECTED` with structured
info (conflicted files, rebase HEAD). MCP tools return
`{"conflict": true, "conflicted_files": [...]}`.

**Resolution loop:**

1. Read each conflicted file with the Read tool
2. Examine the conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`)
3. Resolve by choosing the correct version or merging both sides
4. Write the resolved file with the Edit tool (remove all markers)
5. Stage resolved files: `git add <file>`
6. Continue: `git rebase --continue`
7. If new conflicts arise, repeat from step 1

If a resolution leaves the pick empty, `--continue` drops it silently;
see "Keeping a pick that became empty" under § Conflict Resolution.

**When to abort instead of resolving:**
- Conflicts span 5+ files with complex semantic changes
- The conflict indicates a fundamental structural divergence
  that requires the user's domain knowledge to resolve
- After 3 resolution rounds with recurring conflicts

In abort cases, run `git rebase --abort` and fall back to
Strategy B, including its pinned-SHA reset target and file-set
check (GH-1683):

```bash
git rebase --abort
# then follow Strategy B: tag, pin <target-sha>, check, reset --soft
```

### Autosquash Fails on Cross-Commit Fixups

When a fixup commit modifies files that span multiple original commits
(e.g., service layer in commit A and mutation layer in commit B),
`--autosquash` places the fixup after one target but before the other.
This causes conflicts because the later commit's files don't exist yet
at that point in history.

**Symptom:** Rebase conflict immediately after autosquash reorders commits.

**Fix:** Abort and use Strategy B (soft reset onto the pinned
fork-point SHA) instead:

```bash
git rebase --abort
# then follow Strategy B: tag, pin <target-sha>, check, reset --soft
```

*Why?* Example: a fixup touching both `service.py` (commit 1)
and `mutations.py` (commit 3) failed autosquash. Strategy B resolved
it in one pass.

### exec Steps Leaving Staged Changes Halt Rebase

When using `exec` lines in an interactive rebase todo, each `exec` command
runs in the repo's working tree with the index from the previous step.
If an `exec git mv` stages a rename but does not commit it, the next
`exec` command (or the next `pick`) finds the index dirty and rebase halts:

```
error: cannot rebase: Your index contains uncommitted changes.
```

**Symptom:** Rebase stops mid-run on a commit that involves `git mv`.

**Fix:** Chain all operations for a single commit into **one `exec` line**
using `&&` so the index is clean before the next `pick`:

```
exec git mv old/path/A new/path/A && git mv old/path/B new/path/B && git commit --amend -F $WORKDIR/msgs/<sha>
```

Never use separate `exec git mv` lines for the same commit amendment.

### GIT_SEQUENCE_EDITOR file must be oldest-first

`git rebase -i` expects commits listed **oldest at the top, newest at the
bottom** — the opposite of `git log` default output (newest first).

**Symptom:** Immediate modify/delete conflict on files added in later commits
(e.g., `package.json deleted in HEAD and modified in <sha>`).

**Fix:** Reverse `git log` order when building the sequence file:

```bash
git log --oneline <base>..HEAD | tac  # tac reverses line order
```

Verify: the **first line** of the sequence file must be the **oldest** commit SHA.

### Stale SHAs in multi-pass rebases

After each rebase pass all commit SHAs change. A sequence file written before
pass 1 contains stale SHAs that will silently pick the wrong commits in pass 2.

**Symptom:** A commit gets the wrong message (e.g., Makefile commit gets the
Docker commit's name because the stale SHA pointed elsewhere).

**Fix:** Always run `git log --oneline <base>..HEAD` after each rebase pass
and use the fresh SHAs when writing the next sequence file.

### git-rebase-groom.sh Drops Commits on Autosquash

`git-rebase-groom.sh` uses a custom `GIT_SEQUENCE_EDITOR` that
replaces the rebase todo with the contents of
`$GROOM_SEQ_FILE`. If the sequence file
doesn't list ALL commits, the missing ones are dropped.

**Symptom:** After running `git-rebase-groom.sh`, only a subset
of commits remain in history.

**Fix:** For simple autosquash (no custom reordering), and only when
Phase 0a kept no human-round fixup, skip the script entirely:

```bash
git autosquash-develop
```

Use `git-rebase-groom.sh` only when you need custom sequence
control (message rewrites, splits, reordering).

### Files Excluded by Global ~/.gitignore in Soft Reset

When using Strategy B (soft reset + recommit), files tracked in the
original branch may be ignored by the user's global `~/.gitignore`
(e.g. `.nvmrc`, `.DS_Store`). `git add <file>` silently skips them,
causing the commit to be incomplete.

**Symptom:** Script exits with error mid-run; a commit is missing
expected files that appear in the backup but not in the new history.

**Diagnose:**
```bash
git check-ignore -v <file>   # shows which gitignore rule is blocking
```

**Fix:** Use `git add -f` to force-add the file:
```bash
git add -f apps/web/.nvmrc
```

Add the `-f` flag to every `git add` call in the recommit script
for files that are in the global gitignore.

### `$()` Subshells Cause Permission Friction

When calling skill scripts, never wrap arguments in `$()` subshells:

```bash
# BAD — $() changes the effective command prefix, breaking allow rules
BASE=$(git merge-base develop HEAD)
${CLAUDE_PLUGIN_ROOT}/skills/git/scripts/git-rebase-groom.sh "$BASE"

# GOOD — pass branch name directly, script resolves merge-base internally
${CLAUDE_PLUGIN_ROOT}/skills/git/scripts/git-rebase-groom.sh develop
```

**Symptom:** Every invocation prompts for permission even though the
script path matches an existing `Bash(~/.claude/skills:*)` allow rule.

**Why?** `settings.local.json` allow rules match the command prefix.
`BASE=$(git merge-base develop HEAD) && script` has prefix `BASE=...`,
not `~/.claude/skills/...`. Even a standalone `git merge-base` before
the script is unnecessary friction — the script accepts branch names.

*Source:* Prior sessions: 3 consecutive user corrections to eliminate
`$()` from the grooming workflow.

### Recover from Bad Rewrite

```bash
# Find the previous HEAD position
git reflog

# Reset to before the rewrite
git reset --hard HEAD@{n}
```

## Integration with Other Skills

### dev10x-coding:git-commit-split

When the user asks to split a specific commit mid-session (e.g. "Split
<sha>"), invoke the `dev10x-coding:git-commit-split` skill rather than handling it inline.
`dev10x-coding:git-commit-split` provides the canonical workflow with dependency-order
guidance and commit message conventions.

```
User: "Split 835fc34"
-> Invoke Skill(dev10x-coding:git-commit-split) before proceeding
```

## Integration with PR Workflow

1. Create fixup commits as you address review comments
2. Reply to each comment with "Fixed in commit <sha>"
3. Before final push, squash the fixups Phase 0a allows:
   `git rebase -i --autosquash` only when it kept no human-round
   fixup, else its `rebase_groom` sequence
4. Force push to trigger fresh CI run
5. CI should now pass (no fixup commits blocking merge)
