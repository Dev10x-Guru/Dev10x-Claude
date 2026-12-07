# MCP Tool Caveats — Node Tests, Issues, Push, Review Threads

Behavioural caveats moved out of `.claude/rules/mcp-tools.md`
§ Canonical Parameter Shapes (GH-1606): `run_node_tests`,
`create_pr(closes=…)`, `issue_create` / `issue_close`, `push_safe`,
the write wrappers' `checkout` payload, `unresolved_threads` and
`bot_review_status`.

- `run_node_tests` detects its runner when `runner` is omitted (GH-1683):
  `vitest.config.*` → vitest; `jest.config.*` or a `jest` key in
  `package.json` → jest; a `test` script → the lockfile's package manager;
  otherwise jest.
  The payload's `runner` reports what actually ran.
  A non-zero exit of the default `test` script with no executed test is an
  `ErrorResult` with `verdict: "no_tests_ran"` — a run that executed
  nothing must not look clean.
  Parsed test failures and a failing named script stay ordinary results.

- `create_pr(closes=[...])` is NON-CLOSING (GH-958). The parameter
  emits `Closes #N` lines into the PR body *above* the `Fixes:`
  trailer, and GitHub's auto-close automation never fires on them on a
  merge to `develop` — only the `Fixes:` trailer auto-closes its issue.
  Treat `closes=` as informational cross-referencing: for a
  milestone-bundle PR, close every non-`Fixes:` issue manually with
  `issue_close` after the merge, and verify each one rather than
  assuming the bundle self-closed.

- `issue_create` / `issues_bulk_create` accept `milestone` and
  `labels`, and filing is expected to POPULATE them (GH-1102). Reach
  them through `dev10x-scoping:ticket-create`, whose Step 4 reads the live
  roster via `triage_roster` and proposes a milestone plus label set;
  calling `issue_create` bare is what left 11 of 16 open issues
  unmilestoned and 10 of 13 unlabeled in the 2026-08-30 sweep. When no
  milestone fits confidently, the skill files `needs-triage` rather
  than nothing, so strays stay findable with one query. `triage_roster`
  is read-only and returns `{"milestones": [...], "labels": [...]}` —
  open milestones only.

- `issue_close` called with a pull-request number fails loud with
  `"N is a pull request; use pr_close"` instead of surfacing the raw
  `gh issue close` rejection (GH-924) — reach for `pr_close` instead
  of retrying `issue_close` with a different `reason`/`comment`.
- `push_safe` failure returns `{"pushed": false, "blocked_reason":
  "push_failed"}` with no further diagnostic; a successful push may
  return `{}` — treat any non-`error` payload without
  `"pushed": false` as success.

- **Which checkout did the write act on (GH-2045)?** Without `cwd=` a
  wrapper resolves the MCP server's own directory, which for a subagent
  is its dispatcher's checkout. `create_pr`, `update_pr`, `pr_ready`
  and `push_safe` return a `checkout` object on success: `cwd` (the
  resolved toplevel, or `null` outside a repo) and `branch` (its HEAD).
  Compare it with the worktree you meant before reporting success.
  `create_pr` and `push_safe` add `commits_ahead`: the head's commits
  past `origin/<base>`, or `null` when no base ref could be read.
  `create_pr` also adds `head`, the branch it measured and opened
  (`head=` when given, else `branch`). Other tools return no
  `checkout`, so `cwd=` is their only guard.

- `create_pr` refuses a head with zero commits ahead of the base
  (GH-2045) before anything is pushed. The error names the resolved
  directory and the head, and carries the same `cwd`, `branch`,
  `head` and `commits_ahead: 0`. The base is `base_branch=` when given
  (a leading `origin/` is accepted), else the first of `develop`,
  `development`, `main`, `master`, `trunk` on origin, as
  `detect-base-branch.sh` picks it. The guard fails open: only an
  exact zero refuses, and an unreadable count (`null`, e.g. no
  `origin/<base>` ref) does not. `push_safe` only reports the count:
  a zero-ahead push is how a new branch is first published.

- `push_safe` protection resolves in three tiers (GH-1031): a
  non-empty `protected_branches` argument, else the durable
  `protected_branches` key in the matching `projects[]` entry of
  `~/.config/Dev10x/friction.yaml`, else the script default
  `main master develop development staging trunk`. Each tier
  REPLACES the one below rather than adding to it. A plain push is
  always allowed and `--force` is blocked on a protected branch;
  `--force-with-lease` is allowed on any branch, but a protected
  target is fetched first and refused as `base_behind_remote` unless
  the remote tip is already an ancestor of the pushed ref (GH-1270) —
  a lease alone compares against the local remote-tracking ref, so a
  stale one leases cleanly and drops every merge landed since. Prefer
  the durable pref over a per-call list: an
  unattended agent never passes one, which is when an unprotected
  force-push costs the most. Three docs previously stated three
  different defaults ("main, develop", "main master", and the real
  six) — `tests/git/test_git.py` now pins the documented list to the
  shell script so that drift cannot recur.
- `unresolved_threads` runs in two modes: with `pr_number` it issues
  a single per-PR `reviewThreads` GraphQL query (sub-2s, returns
  `{"unresolved_threads": [...], "count": N}`); without it, it sweeps
  up to `limit` merged PRs (slower — one subprocess pair per PR —
  returns `{"prs": [...], "count": N}`). For a single-PR check always
  pass `pr_number` (GH-710).
- `bot_review_status` (GH-1832): `ready` and `reasons` cover only the
  bots matched by `blocking_bots` in `settings-pr-merge.yaml`. With
  none configured nothing can block, so `ready: true` does not mean
  any bot reviewed the head — check `blocking_bots` is non-empty.
  `config_found: false`, or any `notes` entry, says the empty list
  was not a stated choice — no file, no `blocking_bots:` key, or a
  `projects:` list that matched nothing with no default (GH-1857).
  An explicit `blocking_bots: []` is a choice and gets no note;
  `notes` never blocks.
  `at_head` is `true`, `false` or `null`; read `null` ("cannot tell")
  as not at head. For a `kind: comment` bot (it posted an issue
  comment, not a review) `at_head_basis` is `timestamp`: it spoke
  no earlier than `head_pushed_at`, which is weaker than a SHA match.
  `head_pushed_at` is the latest of the head commit's date, a
  force-push onto the head, and the head's first check suite
  (GH-1857); a plain push with no CI falls back to the commit date,
  so an old commit pushed late can still read as reviewed.
  `open_inline_comments` counts unresolved review threads the bot
  started, not individual comments.
