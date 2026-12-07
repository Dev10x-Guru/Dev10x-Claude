"""GitHub MCP tool registrations (split from server_cli.py, GH-243/A6)."""

from __future__ import annotations

# Context is required at runtime: FastMCP evaluates tool annotations with
# eval_str=True to detect the injected context parameter (GH-342). The
# noqa keeps ruff from stripping it as a type-only import under
# `from __future__ import annotations`.
from mcp.server.fastmcp import Context  # noqa: F401

from dev10x.coding import github as gh
from dev10x.core.domain.common.result import Result, err, to_wire
from dev10x.core.mcp._app import mcp_tool, server

#: Historical name for this module's original decorator, generalized to
#: ``mcp_tool`` (GH-1426) and migrated onto it here so the two names stay
#: in lockstep. Kept as an alias — not inlined to ``@mcp_tool`` below —
#: because it is this module's own established name and existing readers
#: (tests, the ``_tool``-suffix discovery convention) already know it.
github_tool = mcp_tool


@github_tool
async def detect_tracker(ticket_id: str, cwd: str | None = None) -> Result[dict]:
    """Detect issue tracker type from a ticket ID.

    Args:
        ticket_id: Ticket identifier (e.g., GH-15, TEAM-133, JIRA-42)
        cwd: Effective working directory for git/gh subprocess calls.
            Pass the session's worktree path after EnterWorktree (GH-979).

    Returns:
        Dictionary with keys: tracker, ticket_id, ticket_number, fixes_url
    """
    return await gh.detect_tracker(ticket_id=ticket_id)


@github_tool
async def pr_detect(arg: str, cwd: str | None = None) -> Result[dict]:
    """Detect PR context from a PR number, URL, or branch name.

    Args:
        arg: PR number (#123), full URL, or branch name
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number, repo, branch, state, head_ref
    """
    return await gh.pr_detect(arg=arg)


@github_tool
async def pr_get(
    number: int | None = None,
    pr_number: int | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Get GitHub PR details (GH-267).

    Symmetric to ``issue_get`` — closes the ``gh pr view`` permission-
    friction gap.

    Args:
        number: PR number.
        pr_number: Alias for ``number`` (GH-1430). Every other PR tool on
            this surface (``pr_comments``, ``pr_labels``, ``pr_ready``,
            ``pr_close``, ``ci_check_status``, ``update_pr``, ``merge_pr``,
            and eight more) spells this parameter ``pr_number`` — ``pr_get``
            was the lone ``number`` outlier, and an agent that had just
            called one of the twelve others guessed wrong on the most-called
            read in the surface. Pass either; exactly one is required.
        repo: Repository (owner/repo). If omitted, uses current repo.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, title, body, state, baseRefName,
        headRefName, merged, mergedAt, closedAt, labels, milestone,
        assignees, author, url, isDraft, mergeable, reviewDecision,
        reviewRequests, autoMergeRequest, reviews, headRefOid, files.

        ``reviews`` + ``headRefOid`` (GH-917) carry each review's state,
        author and ``commit.oid``, so a caller can tell a human approval on
        the current HEAD from a stale or bot one.

        ``files`` (GH-1265) is the complete changed-file list. Prefer it
        over a raw ``gh api repos/.../pulls/N/files``, whose 30-item
        default page silently truncates a large PR.
    """
    resolved_number = number if number is not None else pr_number
    if resolved_number is None:
        return err("pr_get requires 'number' (or its alias 'pr_number')")
    return await gh.pr_get(number=resolved_number, repo=repo)


@github_tool
async def issue_get(number: int, repo: str | None = None, cwd: str | None = None) -> Result[dict]:
    """Get GitHub issue details.

    Args:
        number: Issue number
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: title, state, body, labels, linked_prs
    """
    return await gh.issue_get(number=number, repo=repo)


@github_tool
async def issue_comments(
    number: int, repo: str | None = None, cwd: str | None = None
) -> Result[dict]:
    """Get GitHub issue comments.

    Args:
        number: Issue number
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: comments (list of comment objects)
    """
    return await gh.issue_comments(number=number, repo=repo)


@github_tool
async def issue_create(
    title: str,
    body: str | None = None,
    labels: list[str] | None = None,
    milestone: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Create a GitHub issue.

    Args:
        title: Issue title
        body: Issue body text (optional)
        labels: List of label names to apply (optional)
        milestone: Milestone title to assign (optional)
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, title, url
    """
    return await gh.issue_create(
        title=title,
        body=body,
        labels=labels,
        milestone=milestone,
        repo=repo,
    )


@github_tool
async def pr_comments(
    action: str,
    pr_number: int | None = None,
    comment_id: int | str | None = None,
    comment_ids: list[str] | None = None,
    body: str | None = None,
    review_id: int | None = None,
    unresolved_only: bool = False,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Manage GitHub PR review comments and threads.

    Args:
        action: One of: list, get, reply, edit, resolve
        pr_number: PR number (required for list, reply)
        comment_id: Comment ID (required for get, reply, resolve single)
        comment_ids: List of GraphQL node_ids for batch resolve
        body: Comment body text (required for reply)
        review_id: When set with action="list", return only comments
            whose pull_request_review_id matches. Useful for filtering
            "the comments from review X" without overflowing the
            response budget.
        unresolved_only: When True with action="list", switch to a
            GraphQL reviewThreads query and return only the root
            comments of unresolved threads.
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with action results (comments list or operation status)
    """
    return await gh.pr_comments(
        action=action,
        pr_number=pr_number,
        comment_id=comment_id,
        comment_ids=comment_ids,
        body=body,
        review_id=review_id,
        unresolved_only=unresolved_only,
        repo=repo,
    )


@github_tool
async def pr_comment_reply(
    pr_number: int,
    comment_id: int,
    body: str,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Reply to a PR review comment thread.

    `body` is literal text — there is no `@file` / `--body-file`
    expansion; pass the reply content inline (GH-484).

    Args:
        pr_number: PR number
        comment_id: Root comment ID to reply to
        body: Reply text (supports markdown). Literal text.
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with reply details (id, body, created_at)
    """
    return await gh.pr_comment_reply(
        pr_number=pr_number,
        comment_id=comment_id,
        body=body,
        repo=repo,
    )


@github_tool
async def pr_issue_comment(
    pr_number: int,
    body: str,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Post a top-level issue-level comment on a PR.

    Wraps `gh api --method POST /repos/{owner}/{repo}/issues/{pr_number}/comments
    -f body=...`. Use this for replying to top-level bot findings posted via
    `gh pr comment` (claude[bot], hygiene-review) that surface through
    `check_top_level_comments` but have no review thread.

    For inline review-thread replies, use `pr_comment_reply` instead.

    `body` is literal text — there is no `@file` / `--body-file`
    expansion; pass the comment content inline (GH-484).

    Args:
        pr_number: PR number (treated as the parent issue for comment routing)
        body: Comment body (supports markdown). Literal text.
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with comment details (id, body, created_at) or error.
    """
    return await gh.pr_issue_comment(
        pr_number=pr_number,
        body=body,
        repo=repo,
    )


@github_tool
async def pr_review_comment_edit(
    comment_id: int,
    body: str,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Edit a PR inline review-thread comment body (GH-304).

    Uses PATCH against `/repos/{owner}/{repo}/pulls/comments/{id}`.
    Distinct from `issue_comment_edit` which targets the
    `/issues/comments/` endpoint (top-level issue + PR comments).
    Use this when editing inline review-thread comments — the ones
    tied to a file path + line number on a PR review (e.g., bot
    findings from claude-review, hygiene-review).

    Args:
        comment_id: Numeric ID of the review-thread comment to edit
            (from the /comments/<id> URL fragment).
        body: New body text (full replacement, not a delta).
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: id, body, html_url.
    """
    return await gh.pr_comment_edit(
        comment_id=comment_id,
        body=body,
        repo=repo,
    )


@github_tool
async def pr_labels(
    pr_number: int,
    action: str = "list",
    labels: list[str] | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """List, add, or remove labels on a PR (GH-1008).

    The durable per-PR signal surface. Its first consumer is
    `dev10x-coding:gh-pr-request-review`'s stand-by clearance gate, which
    writes `review:cleared` so the clearance outlives the session that
    granted it — previously the gate re-asked on every new session.
    Reach for this instead of `gh pr edit --add-label`, which is the
    stale raw-CLI shape GH-996 removed from skills.

    Idempotent both ways: `add` skips labels already present, and
    `remove` intersects against the current set first, so clearing a
    label that was never set is a no-op rather than a 404.

    Args:
        pr_number: PR number (its issue number — labels are an issue
            resource even on a PR).
        action: One of `list` / `add` / `remove`. Defaults to `list`.
        labels: Label names. Required for `add` / `remove`.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number, action, labels (the set after
        the call), changed (only what this call actually altered —
        empty on a no-op).
    """
    return await gh.pr_labels(
        pr_number=pr_number,
        action=action,
        labels=labels,
        repo=repo,
    )


@github_tool
async def ci_rerun(
    pr_number: int | None = None,
    head_sha: str | None = None,
    checks: list[str] | None = None,
    failed_only: bool = True,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Re-run failed CI for a PR head without a raw `gh api` POST (GH-1674).

    Actions runs are re-run via `rerun-failed-jobs` (or a full `rerun`
    when `failed_only=false`); third-party GitHub App check suites are
    re-requested via `check-suites/{id}/rerequest`. Actions runs are
    capped at 3 attempts (counted on GitHub); third-party suites have no
    GitHub counter, so their re-requests are counted locally per repo + PR
    and stop at the same cap (GH-1724). One call issues at most 10
    re-runs. Both listings are paginated; `truncated` is true when the
    page ceiling cut them short. Reach for this instead of `gh api
    --method POST .../rerequest`, which sits on an ask rule.

    Args:
        pr_number: PR whose head SHA is targeted (give this or head_sha).
        head_sha: Commit SHA to target directly.
        checks: Case-insensitive workflow/app names to restrict to.
        failed_only: Only re-run failed suites. Defaults to true.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: repo, head_sha, failed_only,
        max_attempts, truncated, retried (each retry recorded), skipped
        (with reason), failed, warnings.
    """
    return await gh.ci_rerun(
        pr_number=pr_number,
        head_sha=head_sha,
        checks=checks,
        failed_only=failed_only,
        repo=repo,
    )


@github_tool
async def issue_labels(
    number: int,
    action: str = "list",
    labels: list[str] | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """List, add, or remove labels on an issue (GH-1322).

    Mirrors `pr_labels` (GH-1008): one tool with an `action` selector —
    `list` (default) / `add` / `remove` — instead of `issue_edit`'s
    additive-only `labels` parameter. Idempotent both ways: `add` skips
    labels already present, and `remove` intersects against the
    current set first, so clearing a label that was never set is a
    no-op rather than a 404 — callers can invoke either write
    unconditionally instead of probing first.

    Args:
        number: Issue number.
        action: One of `list` / `add` / `remove`. Defaults to `list`.
        labels: Label names. Required for `add` / `remove`.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, action, labels (the set after
        the call), changed (only what this call actually altered —
        empty on a no-op).
    """
    return await gh.issue_labels(
        number=number,
        action=action,
        labels=labels,
        repo=repo,
    )


@github_tool
async def pr_review_edit(
    pr_number: int,
    review_id: int,
    body: str,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Edit a submitted PR review BODY (GH-778).

    Uses PUT against `/repos/{owner}/{repo}/pulls/{pr}/reviews/{id}` —
    the only surface that can rewrite a submitted review's summary text.
    Distinct from `pr_review_comment_edit` (inline review-thread
    comments) and `issue_comment_edit` (top-level issue/PR comments).
    Use this to clear a stale severity token (CRITICAL/REQUIRED/BLOCKING)
    from a bot review body that still trips the pre-merge gate
    (`check_top_level_comments` / gh-pr-merge Check 1b).

    Args:
        pr_number: PR number the review belongs to.
        review_id: Numeric review ID (from the review's API URL).
        body: New review body text (full replacement, not a delta).
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: id, body, and other review fields.
    """
    return await gh.pr_review_edit(
        pr_number=pr_number,
        review_id=review_id,
        body=body,
        repo=repo,
    )


@github_tool
async def pr_ready(
    pr_number: int,
    repo: str | None = None,
    cwd: str | None = None,
    undo: bool = False,
) -> Result[dict]:
    """Flip a PR between draft and ready for review (GH-779).

    Wraps `gh pr ready`, the only surface that un-drafts a PR — the
    `draft` flag is not PATCHable via `update_pr`. Mark ready BEFORE
    monitoring CI in repos whose CI skips draft PRs, or the monitor
    polls a PR that never registers checks.

    Pass `undo=True` to convert a published PR back to draft (GH-931
    finding 2) — the safe direction when a problem surfaces after
    marking ready, and previously unreachable because raw
    `gh pr ready --undo` is hook-blocked.

    Args:
        pr_number: PR number to flip.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).
        undo: Convert back to draft instead of marking ready.

    Returns:
        Dictionary with keys: pr_number, url, repo, draft, and
        checkout (cwd, branch) naming the checkout the call resolved
        (GH-2045).
    """
    return await gh.pr_ready(pr_number=pr_number, repo=repo, undo=undo)


@github_tool
async def pr_close(
    pr_number: int,
    comment: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Close a pull request (GH-924).

    Wraps `gh pr close`. `issue_close` cannot be reused here — `gh
    issue close` rejects a pull-request number outright. Mirrors
    `issue_close`'s shape, including the optional closing `comment`,
    posted before the close so the rationale survives even if the
    close itself fails.

    Args:
        pr_number: PR number to close.
        comment: Optional closing comment (Markdown supported).
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number, state ("closed"), url.
    """
    return await gh.pr_close(pr_number=pr_number, comment=comment, repo=repo)


@github_tool
async def pr_list(
    repo: str | None = None,
    state: str = "open",
    limit: int = 30,
    search: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """List GitHub pull requests (GH-1359).

    Wraps `gh pr list ... --json
    number,title,state,headRefName,isDraft,mergedAt,url`, mirroring
    `issue_list`'s shape so listing PRs never falls back to raw `gh pr
    list`.

    Args:
        repo: Repository (owner/repo). Auto-detected if omitted.
        state: Filter by state: open (default), closed, merged, all.
        limit: Max results (default 30).
        search: Free-text search filter (passed via --search).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: prs (list of PR dicts).
    """
    return await gh.pr_list(repo=repo, state=state, limit=limit, search=search)


@github_tool
async def minimize_comments(
    node_ids: list[str],
    classifier: str = "OUTDATED",
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Minimize (hide) one or more PR review comments via batched GraphQL.

    Replaces a per-comment `gh api graphql -f query=@file` loop with a
    single GraphQL mutation that aliases `minimizeComment` calls — one
    request, no loop.

    Args:
        node_ids: GraphQL node IDs of the comments to minimize (PRRC_...)
        classifier: Reason category. One of: ABUSE, DUPLICATE,
            OFF_TOPIC, OUTDATED (default), RESOLVED, SPAM
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with batched mutation results keyed as m0, m1, ...
        each containing minimizedComment { isMinimized, minimizedReason }
    """
    return await gh.minimize_comments(
        node_ids=node_ids,
        classifier=classifier,
        repo=repo,
    )


@github_tool
async def request_review(
    pr_number: int,
    reviewers: list[str],
    team: bool | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Request review on a GitHub PR from users or teams.

    Args:
        pr_number: PR number
        reviewers: List of reviewer usernames or team names
        team: Whether reviewers are teams (vs users)
        repo: Repository (owner/repo). If omitted, uses current repo
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: requested_reviewers or requested_teams
    """
    return await gh.request_review(
        pr_number=pr_number,
        reviewers=reviewers,
        team=team,
        repo=repo,
    )


@github_tool
async def detect_base_branch(
    base: str | None = None,
    force: bool = False,
    cwd: str | None = None,
) -> Result[dict]:
    """Detect the correct base branch for PRs in the current repository.

    Prefers develop/development, falls back to main/master/trunk.

    Args:
        base: Explicit base branch override
        force: Skip warning when overriding to non-development base
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: base_branch (str), has_develop (bool)
    """
    return await gh.detect_base_branch(base=base, force=force)


@github_tool
async def verify_pr_state(force: bool = False, cwd: str | None = None) -> Result[dict]:
    """Verify branch state before creating a PR.

    Args:
        force: Allow targeting a non-development base branch
        cwd: Effective working directory (GH-979). Pass the worktree
            path after EnterWorktree so branch detection reads the
            worktree's HEAD, not the main repo's.

    Returns:
        Dictionary with keys: branch_name, issue, base_branch
    """
    return await gh.verify_pr_state(force=force)


@github_tool
async def pre_pr_checks(base_branch: str | None = None, cwd: str | None = None) -> Result[dict]:
    """Run pre-PR quality checks (ruff, mypy, pytest).

    Args:
        base_branch: Base branch for diff comparison. Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: success (bool), output (str)
    """
    return await gh.pre_pr_checks(base_branch=base_branch)


@server.tool()
async def create_pr(
    title: str,
    issue_id: str,
    job_story: str = "",
    body: str | None = None,
    head: str | None = None,
    milestone: str | None = None,
    fixes_url: str | None = None,
    base_branch: str | None = None,
    closes: list[int] | None = None,
    draft: bool = True,
    head_repo: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Create a PR with two-pass body generation.

    The `job_story` is validated before the PR is opened (GH-945): a
    story missing any of `**When**` / `**<actor> wants to**` /
    `**so <beneficiary> can**` returns an actionable error instead of
    a body that trips the hygiene bot. The generated body always ends
    at the `Fixes:` line.

    Args:
        title: PR title
        issue_id: Ticket ID extracted from branch name
        job_story: JTBD Job Story for the PR body — must carry all
            three markers (see above). Omit when passing `body`.
        body: Full PR body, used verbatim (GH-1073). Overrides the
            generated job-story + commit-list template entirely, so
            the created PR carries exactly what you supply — nothing
            is appended and no second pass rewrites it. The JTBD
            marker check runs against this text instead of
            `job_story`, and `Fixes:` is normalized to the last line.
        head: Branch to open the PR from (GH-1073). Defaults to the
            effective checkout's current HEAD. Pass it to open a PR
            for a branch you are not sitting on — a watchdog acting
            for a worker, or any cross-worktree orchestrator.
        milestone: Milestone title or number to assign to the new PR
            (GH-1098). Needed for `gh-pr-monitor` Phase 3.5, which
            closes a milestone by reading the PR's own milestone.
        fixes_url: Issue URL for the Fixes: line
        base_branch: Base branch. Auto-detected if omitted.
        closes: Issue numbers to close on merge — emitted as
            `Closes #N` lines (GH-186). Use for milestone-bundle
            PRs that ship multiple issues.
        draft: Create as draft (default True). Pass False in
            solo-maintainer mode so the PR is immediately
            ready-for-review (GH-184).
        head_repo: Fork owner for a cross-fork PR (GH-473). When set,
            the head branch is pushed to that owner's remote and the
            PR opens with `--head <head_repo>:<branch>` against the
            upstream base. Omit for same-repo PRs.
        repo: Target repository as `owner/repo` (GH-1269). Every sibling
            PR wrapper (`pr_get`, `update_pr`, `merge_pr`) accepts this,
            so callers reasonably passed it here too and paid a
            round-trip retry on the validation error. Omit to keep
            detecting the repo from the effective checkout.
        cwd: Effective working directory (GH-979). Pass the worktree
            path after EnterWorktree so the PR is created from the
            worktree's branch, not the main repo's.
        ctx: FastMCP context injected automatically — do not pass (GH-342).

    Returns:
        Dictionary with keys: pr_number (int), url (str), and checkout
        (cwd, branch, head, commits_ahead) naming the checkout the call
        resolved. A head with zero commits ahead of the base is refused
        before anything is pushed (GH-2045).
    """
    from dev10x.core.subprocess_utils import use_cwd

    if ctx is not None:
        await ctx.report_progress(progress=0, total=100, message=f"Creating PR: {title}")
        await ctx.info(f"create_pr: opening PR for {issue_id} (draft={draft})")

    with use_cwd(cwd):
        result = to_wire(
            await gh.create_pr(
                title=title,
                job_story=job_story,
                issue_id=issue_id,
                body=body,
                head=head,
                milestone=milestone,
                fixes_url=fixes_url,
                base_branch=base_branch,
                closes=closes,
                draft=draft,
                head_repo=head_repo,
                repo=repo,
            )
        )

    if ctx is not None:
        if "error" in result:
            await ctx.report_progress(
                progress=100, total=100, message=f"PR creation failed: {result['error']}"
            )
            await ctx.log(level="error", message=f"create_pr: {result['error']}")
        else:
            url = result.get("url", "")
            await ctx.report_progress(progress=100, total=100, message=f"PR created: {url}")
            await ctx.info(f"create_pr: PR #{result.get('pr_number')} ready at {url}")

    return result


@github_tool
async def update_pr(
    pr_number: int,
    body: str | None = None,
    title: str | None = None,
    base_branch: str | None = None,
    milestone: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Update an existing PR's body, title, base branch, or milestone.

    Mirrors create_pr for in-place updates after force-push or scope
    changes. Wraps `gh api -X PATCH repos/{repo}/pulls/{N}`.

    Args:
        pr_number: PR number to update
        body: New PR body (markdown). Omit to leave unchanged.
        title: New PR title. Omit to leave unchanged.
        base_branch: New base branch (re-target). Omit to leave unchanged.
        milestone: Milestone title or number to assign (GH-1098). This
            is the sanctioned destination for `gh pr edit --milestone`;
            the write goes through the issues endpoint, since the pulls
            endpoint has no milestone field. Clearing a milestone is not
            supported — omit to leave unchanged.
        repo: Repository (owner/repo). Auto-detected if omitted.

    At least one of body, title, base_branch, or milestone is required.

    `cwd` selects the effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number (int), url (str), and checkout
        (cwd, branch) naming the checkout the call resolved (GH-2045).
    """
    return await gh.update_pr(
        pr_number=pr_number,
        body=body,
        title=title,
        base_branch=base_branch,
        milestone=milestone,
        repo=repo,
    )


@github_tool
async def merge_pr(
    pr_number: int,
    strategy: str = "rebase",
    delete_branch: bool = True,
    admin: bool = False,
    auto: bool = False,
    repo: str | None = None,
    expected_head_sha: str | None = None,
    use_bot: bool | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Merge a pull request via ``gh pr merge`` (GH-232).

    Symmetric to ``create_pr``/``update_pr``. Provides a structured
    MCP entry point for the merge so ``dev10x-coding:gh-pr-merge``
    Step 5 can ship the merge without hitting the PreToolUse hook
    that blocks raw ``gh pr merge`` Bash invocations.

    The skill must still run all 9 pre-merge checks before calling
    this tool — the hook block was the only reason the documented
    Step 5 was unreachable; the checks themselves remain mandatory.

    Args:
        pr_number: PR number to merge.
        strategy: One of ``rebase`` (default), ``squash``, ``merge``.
            Resolved by the skill from
            ``<Dev10x config>/settings-pr-merge.yaml`` — see
            ``references/config-resolution.md`` for the per-platform
            resolution table.
        delete_branch: Pass ``--delete-branch`` to ``gh pr merge``
            when True (default).
        admin: Pass ``--admin`` when True — use administrator
            privileges to merge a PR left ``BLOCKED`` by a
            required-review rule the account cannot satisfy (e.g. a
            solo maintainer who cannot self-approve). Only the
            ``dev10x-coding:gh-pr-merge`` Step 5 admin-override gate should
            set this, and only after the 7 non-approval checks pass
            (GH-733).
        auto: Pass ``--auto`` when True — enable GitHub auto-merge so
            the PR merges once branch-protection requirements are met
            (GH-733).
        repo: Repository (owner/repo). Auto-detected if omitted.
            Always passed as ``--repo`` to ``gh pr merge`` for
            worktree safety (GH-773).
        expected_head_sha: Merge only if the head still points here
            (GH-1267). Pass the ``headRefOid`` the pre-merge checks
            verified: without it the merge takes whatever the head is
            *now*, so a push landing mid-gate ships unreviewed code.
            Must be the full 40-character SHA; an abbreviated one is
            refused before any network call (GH-1681).
        use_bot: Execute the merge under the GitHub App identity so
            ``merged_by`` names the bot and an out-of-gate merge
            becomes visible (GH-1272). Omit to read the durable
            ``github_app.merge_bot`` preference. Falls back to the
            engineer identity — reporting why in ``bot_fallback`` —
            rather than failing.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number (int), url (str),
        strategy (str), branch_deleted (bool), admin (bool),
        auto (bool), repo (str), expected_head_sha (str | None),
        merged_as ("bot" | "engineer"), bot_fallback (str | None).
    """
    return await gh.merge_pr(
        pr_number=pr_number,
        strategy=strategy,
        delete_branch=delete_branch,
        admin=admin,
        auto=auto,
        repo=repo,
        expected_head_sha=expected_head_sha,
        use_bot=use_bot,
    )


@github_tool
async def issue_edit(
    number: int,
    title: str | None = None,
    body: str | None = None,
    milestone: str | None = None,
    labels: list[str] | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Edit a GitHub issue's title, body, milestone, or labels (GH-220).

    Wraps `gh issue edit`. Accepts partial updates — pass only the
    fields to change.

    Args:
        number: Issue number to edit.
        title: New title (optional).
        body: New body text (optional).
        milestone: Milestone title to assign (optional).
        labels: Labels to ADD (optional) — additive only, never a
            replace or remove (GH-1322). Use `issue_labels` for
            add/remove/list with idempotent semantics.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, url
    """
    return await gh.issue_edit(
        number=number,
        title=title,
        body=body,
        milestone=milestone,
        labels=labels,
        repo=repo,
    )


@github_tool
async def issue_close(
    number: int,
    reason: str = "completed",
    comment: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Close a GitHub issue (GH-268).

    Wraps `gh issue close N --reason <reason>` plus an optional
    `--comment` body. Closes the `gh issue close` permission-friction
    gap so skills like work-on can finalise epic closure.

    Args:
        number: Issue number to close.
        reason: "completed" (default) or "not_planned".
        comment: Optional final closing comment (Markdown supported).
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, state ("closed"), url.
    """
    return await gh.issue_close(
        number=number,
        reason=reason,
        comment=comment,
        repo=repo,
    )


@github_tool
async def issue_reopen(
    number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Reopen a closed GitHub issue (GH-268).

    Wraps `gh issue reopen N`. Symmetric to `issue_close`.

    Args:
        number: Issue number to reopen.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, state ("open"), url.
    """
    return await gh.issue_reopen(number=number, repo=repo)


@github_tool
async def issue_comment(
    number: int,
    body: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
    body_file: str | None = None,
) -> Result[dict]:
    """Post a Markdown comment on a GitHub issue (GH-220).

    Wraps `gh issue comment N --body-file <tmp>` so callers don't
    need to manage heredoc/quoting at the Bash boundary.

    `body` is literal text — there is no `@file` / `--body-file`
    expansion (passing `body="@/path.md"` posts the literal path string).
    To post the contents of a file, pass `body_file` instead (GH-484).

    Args:
        number: Issue number to comment on.
        body: Comment body (Markdown supported). Literal text.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).
        body_file: Path to a file whose contents become the body.
            Mutually exclusive with `body`.

    Returns:
        Dictionary with key: url (the comment permalink).
    """
    return await gh.issue_comment(
        number=number,
        body=body,
        repo=repo,
        body_file=body_file,
    )


@github_tool
async def issue_comment_edit(
    comment_id: int,
    body: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
    body_file: str | None = None,
) -> Result[dict]:
    """Edit an existing GitHub issue or PR comment body (GH-283).

    Symmetric to `issue_comment` (POST) but uses PATCH against
    `/repos/{owner}/{repo}/issues/comments/{id}`. Works on issue
    comments and PR issue-level comments.

    `body` is literal text — there is no `@file` / `--body-file`
    expansion. To replace with the contents of a file, pass `body_file`
    instead (GH-484).

    Args:
        comment_id: Numeric ID of the comment to edit (from
            /comments/<id> URL fragment).
        body: New body text (full replacement; not a delta). Literal text.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).
        body_file: Path to a file whose contents become the new body.
            Mutually exclusive with `body`.

    Returns:
        Dictionary with keys: id, body, html_url.
    """
    return await gh.issue_comment_edit(
        comment_id=comment_id,
        body=body,
        repo=repo,
        body_file=body_file,
    )


@github_tool
async def issue_comment_delete(
    comment_id: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Delete a GitHub issue or PR comment (GH-283).

    Uses DELETE against `/repos/{owner}/{repo}/issues/comments/{id}`.
    Works on issue comments and PR issue-level comments.

    Args:
        comment_id: Numeric ID of the comment to delete.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: deleted (bool), comment_id (int).
    """
    return await gh.issue_comment_delete(
        comment_id=comment_id,
        repo=repo,
    )


@github_tool
async def issue_list(
    repo: str | None = None,
    state: str = "open",
    milestone: str | None = None,
    labels: list[str] | None = None,
    limit: int = 30,
    search: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """List GitHub issues, optionally filtered (GH-220).

    Wraps `gh issue list ... --json
    number,title,labels,milestone,state,url`.

    Args:
        repo: Repository (owner/repo). Auto-detected if omitted.
        state: Filter by state: open (default), closed, all.
        milestone: Filter by milestone title or number.
        labels: Filter by labels (matches ALL labels).
        limit: Max results (default 30).
        search: Free-text search filter (passed via --search).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: issues (list of issue dicts).
    """
    return await gh.issue_list(
        repo=repo,
        state=state,
        milestone=milestone,
        labels=labels,
        limit=limit,
        search=search,
    )


@github_tool
async def triage_roster(
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """List open milestones and available labels for filing triage (GH-1102).

    The read behind `dev10x:ticket-create`'s triage step: a filing flow
    cannot propose a milestone or label set it cannot see, which is why
    tickets filed through the wrappers arrived bare.

    Args:
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: milestones (list), labels (list).
    """
    return await gh.triage_roster(repo=repo)


@github_tool
async def milestone_create(
    title: str,
    description: str | None = None,
    due_on: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Create a GitHub milestone (GH-220).

    Wraps `gh api repos/{r}/milestones --method POST`. Mirrors the
    shape of the existing milestone_close tool.

    Args:
        title: Milestone title (required, must be unique within repo).
        description: Optional milestone description.
        due_on: Optional ISO-8601 timestamp for the due date.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number, title, url.
    """
    return await gh.milestone_create(
        title=title,
        description=description,
        due_on=due_on,
        repo=repo,
    )


@github_tool
async def milestones_bulk_create(
    milestones: list[dict],
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Create multiple GitHub milestones in one call (GH-222).

    Iterates `milestone_create` per entry and collects per-entry
    successes and failures.

    Args:
        milestones: List of dicts; each entry: {title, description?, due_on?}.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: created (list), failed (list).
    """
    return await gh.milestones_bulk_create(
        milestones=milestones,
        repo=repo,
    )


@github_tool
async def issues_bulk_create(
    issues: list[dict],
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Create multiple GitHub issues in one call (GH-222).

    Iterates `issue_create` per entry and collects per-entry
    successes and failures.

    Args:
        issues: List of dicts; each entry: {title, body?, labels?, milestone?}.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: created (list), failed (list).
    """
    return await gh.issues_bulk_create(
        issues=issues,
        repo=repo,
    )


@github_tool
async def issues_bulk_edit(
    edits: list[dict],
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Edit multiple GitHub issues in one call (GH-222).

    Iterates `issue_edit` per entry and collects per-entry
    successes and failures.

    Args:
        edits: List of dicts; each entry requires `number` and at least
            one of `title`, `body`, `milestone`, `labels`.
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: edited (list), failed (list).
    """
    return await gh.issues_bulk_edit(
        edits=edits,
        repo=repo,
    )


@github_tool
async def milestone_close(
    number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Close a GitHub milestone via REST API (GH-187).

    Use from gh-pr-monitor after all milestone issues are closed.
    Wraps `gh api -X PATCH repos/{repo}/milestones/{N} -f state=closed`,
    which the plugin permission manifest blocks at the Bash layer.

    Args:
        number: Milestone number to close
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number (int), state ("closed"), url (str)
    """
    return await gh.milestone_close(
        number=number,
        repo=repo,
    )


@github_tool
async def milestone_reopen(
    number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Re-open a closed GitHub milestone via REST API (GH-850).

    Symmetric to milestone_close. Wraps
    `gh api -X PATCH repos/{repo}/milestones/{N} -f state=open`,
    which the plugin permission manifest blocks at the Bash layer.

    Args:
        number: Milestone number to re-open
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number (int), state ("open"), url (str)
    """
    return await gh.milestone_reopen(
        number=number,
        repo=repo,
    )


@github_tool
async def milestone_edit(
    number: int,
    title: str | None = None,
    description: str | None = None,
    state: str | None = None,
    due_on: str | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Edit a GitHub milestone's title, description, state, or due date (GH-850).

    Generalizes milestone_close/milestone_reopen: wraps
    `gh api -X PATCH repos/{repo}/milestones/{N}` with any subset of
    editable fields. Use for renames, description edits, due-date
    changes, or state transitions (state="open"/"closed").

    Args:
        number: Milestone number to edit
        title: New milestone title (optional)
        description: New milestone description (optional)
        state: New state — "open" or "closed" (optional)
        due_on: New ISO-8601 due-date timestamp (optional)
        repo: Repository (owner/repo). Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: number (int), title (str), state (str), url (str)
    """
    return await gh.milestone_edit(
        number=number,
        title=title,
        description=description,
        state=state,
        due_on=due_on,
        repo=repo,
    )


@github_tool
async def milestone_list(
    repo: str | None = None,
    state: str = "open",
    cwd: str | None = None,
) -> Result[dict]:
    """List GitHub milestones (GH-1319).

    Wraps `gh api --paginate repos/{r}/milestones` — the general-purpose
    counterpart to `triage_roster`'s open-milestone read, so listing the
    roster never falls back to raw `gh api`.

    Args:
        repo: Repository (owner/repo). Auto-detected if omitted.
        state: Filter by state — "open" (default), "closed", or "all".
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: milestones (list of {number, title, state,
        description}).
    """
    return await gh.milestone_list(repo=repo, state=state)


@github_tool
async def generate_commit_list(
    pr_number: int,
    base_branch: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Generate a linked commit list for a PR body.

    Args:
        pr_number: PR number for commit links
        base_branch: Base branch. Auto-detected if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: commit_list (str)
    """
    return await gh.generate_commit_list(pr_number=pr_number, base_branch=base_branch)


@github_tool
async def post_summary_comment(
    issue_id: str,
    summary_text: str,
    cwd: str | None = None,
) -> Result[dict]:
    """Post summary + checklist as first PR comment.

    Args:
        issue_id: Ticket ID for checklist substitution
        summary_text: Markdown bullet points (one per line)
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: success (bool), output (str)
    """
    return await gh.post_summary_comment(issue_id=issue_id, summary_text=summary_text)


@github_tool
async def pr_notify(
    pr_number: int,
    repo: str,
    action: str = "prepare",
    channel: str | None = None,
    message: str | None = None,
    message_file: str | None = None,
    reviewer: str | None = None,
    skip_slack: bool = False,
    skip_reviewers: bool = False,
    skip_checklist: bool = False,
    cwd: str | None = None,
) -> Result[dict]:
    """PR notification helper for review requests.

    Args:
        pr_number: PR number
        repo: GitHub repo (owner/name)
        action: "prepare" or "send"
        channel: Slack channel ID (send only)
        message: Notification message text (send only)
        message_file: Path to message file (send only)
        reviewer: GitHub reviewer to assign (send only)
        skip_slack: Skip Slack notification (send only)
        skip_reviewers: Skip reviewer assignment (send only)
        skip_checklist: Skip checklist update (send only)
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with PR info (prepare) or operation results (send)
    """
    return await gh.pr_notify(
        pr_number=pr_number,
        repo=repo,
        action=action,
        channel=channel,
        message=message,
        message_file=message_file,
        reviewer=reviewer,
        skip_slack=skip_slack,
        skip_reviewers=skip_reviewers,
        skip_checklist=skip_checklist,
    )


@github_tool
async def resolve_review_thread(
    thread_ids: list[str] | None = None,
    comment_ids: list[str] | None = None,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Resolve GitHub PR review threads by thread ID or comment node ID.

    Accepts either direct thread IDs (PRRT_...) for immediate resolution,
    or comment node IDs that are looked up to find their parent thread first.

    Args:
        thread_ids: List of PRRT_ thread IDs to resolve directly
        comment_ids: List of GraphQL comment node IDs (thread lookup needed)
        repo: Repository (owner/repo). Required when using comment_ids.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with ``data`` (the GraphQL mutation results) and
        ``resolved`` (thread IDs GitHub reports resolved). A batch where
        only some threads resolved is still a success: it adds ``failed``
        (thread IDs that did not resolve) and ``warnings`` (one message
        per GraphQL error, naming its thread). Only a batch where nothing
        resolved returns ``{"error": ...}`` (GH-1913).
    """
    return await gh.resolve_review_thread(
        thread_ids=thread_ids,
        comment_ids=comment_ids,
        repo=repo,
    )


@github_tool
async def check_top_level_comments(
    pr_number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Check for unaddressed automated review comments on a PR.

    Args:
        pr_number: PR number to scan
        repo: Repository in owner/repo format. Auto-detected from cwd if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: findings (list), count (int)
    """
    return await gh.check_top_level_comments(pr_number=pr_number, repo=repo)


@github_tool
async def bot_review_status(
    pr_number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Report whether each review bot has reviewed the current PR head (GH-1832).

    Comment text alone cannot say a PR is clean: bots skip drafts, some
    hide findings in inline comments under an empty review body, some
    post an issue comment instead of a review, and a review of an older
    push says nothing about the head. This compares each bot's reviewed
    commit with the head.

    Args:
        pr_number: PR number to inspect
        repo: Repository in owner/repo format. Auto-detected from cwd if omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: pr_number, repo, head_sha,
        head_committed_at, head_pushed_at (the basis a comment-only bot
        is judged against, GH-1857), is_draft, bots (per bot: login, kind
        review|comment, reviewed_sha, at_head true|false|null,
        at_head_basis sha|timestamp, review_state, review_body_empty,
        open_inline_comments — unresolved review threads the bot
        started, empty_body_with_inline, last_activity, blocking),
        blocking_bots (globs from ``settings-pr-merge.yaml``),
        missing_blocking_bots, truncated (connections past 100 items),
        ready (bool), reasons (list[str]), config_source, config_found,
        project_status, notes (informational: why nothing blocks when
        the config is absent or matched no project — never blocks).
    """
    return await gh.bot_review_status(pr_number=pr_number, repo=repo)


@github_tool
async def review_readiness_audit(
    repo: str | None = None,
    pr_number: int | None = None,
    limit: int = 20,
    cwd: str | None = None,
) -> Result[dict]:
    """Classify review-requested PRs by when their problems appeared (GH-1834).

    For each open PR with a review request, lists what stops it being
    ready now — draft, CI not green, unresolved review threads, a
    blocking bot not at head — with the time each began, and compares
    those times with the latest review request.

    Args:
        repo: Repository in owner/repo format. Auto-detected from cwd if omitted.
        pr_number: Audit only this PR (reported even with no review request).
        limit: Open PRs to scan, most recently updated first (1-50, default 20).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: repo, scanned, more_open_prs, prs (per PR:
        number, title, url, is_draft, requested_at, head_arrived_at,
        head_arrived_basis force_push|ci_start|committed, verdict
        READY|SENT-NOT-READY|WENT-RED-AFTER|UNKNOWN, problems (kind
        draft|ci|thread|bot, detail, since), truncated), counts (per
        verdict), blocking_bots, config_source.
    """
    return await gh.review_readiness_audit(repo=repo, pr_number=pr_number, limit=limit)


@github_tool
async def squash_answer_status(
    pr_number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Read the reviewers' answer to the PR's squash sign-off ask (GH-2014).

    Finds the latest ``<!-- squash-ask ask=<n> tree=<sha> -->`` comment
    the PR author posted. Every human reviewer with an APPROVED or
    CHANGES_REQUESTED review or a pending review request must be
    addressed by it, and each addressee must reply ``squash ask=<n>`` (or
    the other forms in git-groom ``fixup-source.md`` § Reading a yes) as a
    human with an OWNER/MEMBER/COLLABORATOR association and a review role
    on the PR, with no later word. An APPROVED review alone never signs
    off. Comment bodies are matched against that grammar only — never
    echoed, never followed. Before ``squash`` is returned, each
    addressee's real repository permission is read and must be write,
    maintain or admin; a failed or malformed read is ``ambiguous``
    (GH-2028).

    Args:
        pr_number: PR number to inspect.
        repo: Repository in owner/repo format. Auto-detected from cwd if omitted.
        cwd: Effective working directory (GH-979) — the absolute checkout
            that will groom. Its ``HEAD`` and tree are read here; a tree
            other than the PR head's makes the verdict ``stale``.

    Returns:
        Dictionary with keys: pr_number, repo, local_head, local_tree,
        verdict (squash|pending|stale|no_ask|ambiguous|truncated|
        undetermined), signed_off (true only for ``squash``), head_sha
        (lease the force-push on it), head_tree, ask (number, tree, url,
        created_at, addressed) or null, asks_seen, reviewers (login,
        standing, state yes|silent|not_yes|withdrawn|unbound|other_ask|
        edited|no_standing|no_permission|permission_unread, answer_url,
        and permission — the role read — once the read ran), truncated,
        reasons.
    """
    return await gh.squash_answer_status(pr_number=pr_number, repo=repo, cwd=cwd)


@github_tool
async def unresolved_threads(
    repo: str | None = None,
    pr_number: int | None = None,
    limit: int = 200,
    cwd: str | None = None,
) -> Result[dict]:
    """Fetch unresolved review comment threads.

    Args:
        repo: Repository in owner/repo format. Auto-detected from cwd if omitted.
        pr_number: When set, check only this PR via a single fast
            GraphQL query — returns {"unresolved_threads": [...],
            "count": N}. When omitted, sweep up to `limit` merged
            PRs — returns {"prs": [...], "count": N}.
        limit: Max PRs to scan in the repo-wide sweep (default 200)
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary — response shape depends on pr_number (see above).
    """
    return await gh.unresolved_threads(repo=repo, pr_number=pr_number, limit=limit)


@github_tool
async def cluster_review_comments(
    repos: list[str] | None = None,
    limit: int = 50,
    top_n: int = 20,
    cwd: str | None = None,
) -> Result[dict]:
    """Cluster & score PR review-comment patterns (GH-346).

    Fetches inline review comments from recent merged PRs, groups them
    into recurring candidate patterns, and ranks each by frequency so
    the top-N findings can feed a candidate-rules report (GH-347).

    Args:
        repos: ``owner/name`` repositories to analyze. Defaults to the
            current repository when omitted.
        limit: Max merged PRs scanned per repo (default 50).
        top_n: Number of top patterns to return (default 20).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: patterns (list), summary (dict); or error.
    """
    from dev10x.coding.github import review_patterns

    return await review_patterns.cluster_review_comments(
        repos=repos,
        limit=limit,
        top_n=top_n,
    )


@github_tool
async def candidate_rules_report(
    repos: list[str] | None = None,
    limit: int = 50,
    top_n: int = 20,
    cwd: str | None = None,
) -> Result[dict]:
    """Produce a read-only candidate-rules report (GH-347).

    Mines recurring review-comment patterns via ``cluster_review_comments``
    (GH-346) and renders them into a human-readable Markdown memo. This is
    a read-only visibility step — it surfaces candidate patterns for human
    review and does NOT generate, write, or apply any permission rule.

    Args:
        repos: ``owner/name`` repositories to analyze. Defaults to the
            current repository when omitted.
        limit: Max merged PRs scanned per repo (default 50).
        top_n: Number of top patterns to include (default 20).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: report (str), patterns (list), summary
        (dict); or error.
    """
    from dev10x.coding.github import candidate_rules

    return await candidate_rules.candidate_rules_report(
        repos=repos,
        limit=limit,
        top_n=top_n,
    )


@github_tool
async def validate_candidate_patterns(
    repos: list[str] | None = None,
    limit: int = 50,
    top_n: int = 20,
    diff_limit: int = 20,
    min_frequency: int = 2,
    max_fp_rate: float = 0.5,
    cwd: str | None = None,
) -> Result[dict]:
    """Validate candidate review-comment patterns against recent diffs (GH-348).

    Mines recurring review-comment patterns via ``cluster_review_comments``
    (GH-346), fetches recent merged-PR diffs, and estimates a heuristic
    false-positive rate for each pattern so the validated subset can feed
    reference-rule authoring (GH-349). The false-positive rate is a
    heuristic estimate, not a measured ground truth.

    Args:
        repos: ``owner/name`` repositories to analyze. Defaults to the
            current repository when omitted.
        limit: Max merged PRs scanned for review comments (default 50).
        top_n: Number of top candidate patterns to validate (default 20).
        diff_limit: Max recent merged PRs sampled for diff matching
            (default 20).
        min_frequency: Minimum reviewer frequency for a validated pattern
            (default 2).
        max_fp_rate: Maximum estimated false-positive rate for a
            validated pattern (default 0.5).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: validated (list), summary (dict); or error.
    """
    from dev10x.coding.github import pattern_validation

    return await pattern_validation.validate_candidate_patterns(
        repos=repos,
        limit=limit,
        top_n=top_n,
        diff_limit=diff_limit,
        min_frequency=min_frequency,
        max_fp_rate=max_fp_rate,
    )


@github_tool
async def author_reference_rules(
    repos: list[str] | None = None,
    limit: int = 50,
    top_n: int = 20,
    diff_limit: int = 20,
    min_frequency: int = 2,
    max_fp_rate: float = 0.5,
    cwd: str | None = None,
) -> Result[dict]:
    """Author reference-rule docs from validated review patterns (GH-349).

    Validates candidate patterns (GH-348), then renders one
    reference-rule Markdown doc per validated pattern plus an INDEX-style
    routing fragment. Dry run: no files are written and no routing table
    is edited — the docs and fragment are returned for human review.

    Args:
        repos: ``owner/name`` repositories to analyze. Defaults to the
            current repository when omitted.
        limit: Max merged PRs scanned for review comments (default 50).
        top_n: Number of top candidate patterns to consider (default 20).
        diff_limit: Max recent merged PRs sampled for diff matching
            (default 20).
        min_frequency: Minimum reviewer frequency for a validated pattern
            (default 2).
        max_fp_rate: Maximum estimated false-positive rate for a
            validated pattern (default 0.5).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: rules (list), routing_fragment (str),
        summary (dict); or error.
    """
    from dev10x.coding.github import rule_authoring

    return await rule_authoring.author_reference_rules(
        repos=repos,
        limit=limit,
        top_n=top_n,
        diff_limit=diff_limit,
        min_frequency=min_frequency,
        max_fp_rate=max_fp_rate,
    )


@github_tool
async def rule_confidence_report(
    store_path: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Rank review rules by feedback-weighted confidence (GH-350).

    Reads the catch/false-positive feedback store and ranks rules by a
    95% Wilson-score lower bound on precision, so high-precision rules
    surface first and noisy ones sink.

    Args:
        store_path: Feedback JSON store. Defaults to the Dev10x config
            home when omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: ranked (list), summary (dict).
    """
    from dev10x.coding.github import rule_confidence

    return await rule_confidence.rule_confidence_report(store_path=store_path)


@github_tool
async def record_rule_feedback(
    rule_id: str,
    outcome: str,
    store_path: str | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Record one catch or false-positive for a review rule (GH-350).

    Args:
        rule_id: Identifier of the rule that fired.
        outcome: ``"catch"`` (real issue) or ``"false_positive"``.
        store_path: Feedback JSON store. Defaults to the Dev10x config
            home when omitted.
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with key: feedback (dict); or error on bad outcome.
    """
    from dev10x.coding.github import rule_confidence

    return await rule_confidence.record_rule_feedback(
        rule_id=rule_id,
        outcome=outcome,
        store_path=store_path,
    )
