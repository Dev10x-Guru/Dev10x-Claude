"""Git MCP tool registrations (split from server_cli.py, GH-243/A6)."""

from __future__ import annotations

# Context is required at runtime: FastMCP evaluates tool annotations with
# eval_str=True to detect the injected context parameter (GH-342). The
# noqa keeps ruff from stripping it as a type-only import under
# `from __future__ import annotations`.
from mcp.server.fastmcp import Context  # noqa: F401

from dev10x.core.domain.common.result import Result, to_wire
from dev10x.core.mcp._app import mcp_tool, server


@mcp_tool
async def push_safe(
    args: list[str],
    protected_branches: list[str] | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Safely push git branches, blocking --force to protected branches.

    Args:
        args: Arguments to pass to git push (e.g., ["origin", "branch-name"])
        protected_branches: Branch names (glob patterns allowed, e.g.
            ``release/*``) whose force-push is blocked. Omit it: the
            project's durable ``protected_branches`` pref in
            ``~/.config/Dev10x/friction.yaml`` applies, and failing that
            ``git-push-safe.sh``'s own default set — ``main master develop
            development staging trunk``. A list passed here REPLACES that
            set rather than adding to it (GH-1031).
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: success (bool), branch, remote, blocked_reason (if blocked),
        and on success checkout (cwd, branch, commits_ahead) naming the
        checkout the call resolved. A zero-ahead push is reported, not
        refused (GH-2045).

    Success semantics (GH-152):
        An empty dict `{}` IS a successful push — the underlying
        `git push` script may emit no key/value output on a clean
        fast-forward. Callers MUST NOT interpret `{}` as failure
        and MUST NOT fall back to raw `git push` (which is
        hook-blocked). To verify the remote actually received the
        push, run `git ls-remote --heads origin <branch>` and
        compare against the local HEAD SHA. A real failure
        returns `{"error": "<message>"}` — branch on the `error`
        key, not on emptiness.
    """
    from dev10x.coding import git as git_tools

    return await git_tools.push_safe(args=args, protected_branches=protected_branches)


@server.tool()
async def rebase_groom(
    seq_path: str,
    base_ref: str,
    cwd: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Rebase and groom commits using an interactive sequence file.

    Args:
        seq_path: Path to git rebase sequence file
        base_ref: Base ref to rebase onto (e.g., develop, main)
        cwd: Effective working directory (GH-979).
        ctx: FastMCP context injected automatically — do not pass (GH-342).

    Returns:
        Dictionary with keys: success (bool), commits_rewritten (int)
    """
    from dev10x.coding import git as git_tools
    from dev10x.core.subprocess_utils import use_cwd

    if ctx is not None:
        await ctx.report_progress(
            progress=0, total=100, message=f"Starting rebase-groom onto {base_ref}"
        )
        await ctx.info(f"rebase_groom: rebasing onto {base_ref} using {seq_path}")

    with use_cwd(cwd):
        result = to_wire(await git_tools.rebase_groom(seq_path=seq_path, base_ref=base_ref))

    if ctx is not None:
        if "error" in result:
            await ctx.report_progress(
                progress=100, total=100, message=f"rebase-groom failed: {result['error']}"
            )
            await ctx.log(level="error", message=f"rebase_groom: {result['error']}")
        else:
            rewritten = result.get("commits_rewritten", "?")
            await ctx.report_progress(
                progress=100,
                total=100,
                message=f"rebase-groom done: {rewritten} commits rewritten",
            )
            await ctx.info(f"rebase_groom: complete — {rewritten} commits rewritten")

    return result


@server.tool()
async def create_worktree(
    branch: str,
    base: str | None = None,
    path: str | None = None,
    cwd: str | None = None,
) -> dict:
    """Create a new git worktree.

    Args:
        branch: Branch name for the worktree
        base: Base ref to create from (default: develop)
        path: Worktree path (default: ../.worktrees/{project}-NN)
        cwd: Effective working directory (GH-979). The new worktree
            is added relative to this repo.

    Returns:
        Dictionary with keys: worktree_path, branch, created (bool)
    """
    from dev10x.coding import git as git_tools
    from dev10x.core.subprocess_utils import use_cwd

    with use_cwd(cwd):
        result = to_wire(await git_tools.create_worktree(branch=branch, base=base, path=path))

    _seed_worktree_defaults(result)
    return result


def _seed_worktree_defaults(result: dict) -> None:
    """Pre-seed curated safe defaults into a freshly created worktree (GH-602).

    Best-effort: a seeding failure must never fail worktree creation, but it
    is recorded under ``seed_error`` (not silently swallowed) so the caller
    can see why the new worktree did not get its defaults.
    """
    from pathlib import Path

    worktree_path = result.get("worktree_path")
    if "error" in result or not worktree_path:
        return

    from dev10x.core.domain.common.result import SuccessResult
    from dev10x.core.skills.permission import update_paths as paths_mod

    try:
        config_path = paths_mod.find_config()
        if not isinstance(config_path, SuccessResult):
            return
        config = paths_mod.load_effective_config(config_path.value).config
        seeded = paths_mod.seed_worktree(worktree_root=Path(worktree_path), config=config)
        if isinstance(seeded, SuccessResult):
            result["seeded_permissions"] = seeded.value["added"]
        else:
            result["seed_error"] = seeded.error
    except OSError as error:
        result["seed_error"] = str(error)


@server.tool()
async def mass_rewrite(
    config_path: str,
    cwd: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Rewrite multiple commit messages in one unattended rebase pass.

    Args:
        config_path: Path to JSON config file with rewrite instructions.
        cwd: Effective working directory (GH-979).
        ctx: FastMCP context injected automatically — do not pass (GH-342).

    Returns:
        Dictionary with keys: success (bool), output (str), error (str if failed)
    """
    from dev10x.coding import git as git_tools
    from dev10x.core.subprocess_utils import use_cwd

    if ctx is not None:
        await ctx.report_progress(progress=0, total=100, message="Starting mass-rewrite")
        await ctx.info(f"mass_rewrite: running unattended rebase from {config_path}")

    with use_cwd(cwd):
        result = to_wire(await git_tools.mass_rewrite(config_path=config_path))

    if ctx is not None:
        if "error" in result:
            await ctx.report_progress(
                progress=100, total=100, message=f"mass-rewrite failed: {result['error']}"
            )
            await ctx.log(level="error", message=f"mass_rewrite: {result['error']}")
        else:
            await ctx.report_progress(progress=100, total=100, message="mass-rewrite complete")
            await ctx.info("mass_rewrite: all commits rewritten successfully")

    return result


@mcp_tool
async def start_split_rebase(
    commit_hash: str,
    base_branch: str = "develop",
    cwd: str | None = None,
) -> Result[dict]:
    """Start an interactive rebase to split a commit.

    Args:
        commit_hash: The commit hash to split
        base_branch: Base branch for the rebase (default: develop)
        cwd: Effective working directory (GH-979).

    Returns:
        Dictionary with keys: success (bool), output (str), error (str if failed)
    """
    from dev10x.coding import git as git_tools

    return await git_tools.start_split_rebase(commit_hash=commit_hash, base_branch=base_branch)


@mcp_tool
async def next_worktree_name(base_dir: str | None = None, cwd: str | None = None) -> Result[dict]:
    """Calculate the next available worktree path.

    Args:
        base_dir: Override worktrees parent directory (default: ../.worktrees)
        cwd: Effective working directory (GH-979). The .worktrees parent
            is computed relative to this repo when base_dir is omitted.

    Returns:
        Dictionary with keys: path (str)
    """
    from dev10x.coding import git as git_tools

    return await git_tools.next_worktree_name(base_dir=base_dir)


@mcp_tool
async def find_fixup_target(base: str | None = None, cwd: str | None = None) -> Result[dict]:
    """Resolve the commit a staged change should be a fixup! for (GH-1777).

    Blames every staged hunk against ``base..HEAD`` and reports the branch
    commit that owns it. Read-only: it inspects the index and history and
    changes neither.

    Args:
        base: Base branch ref (default: auto-detect develop/main/master,
            qualified to ``origin/<base>`` when that ref exists).
        cwd: Effective working directory (GH-979) — the checkout whose
            staged changes are resolved. Must be absolute.

    Returns:
        Dictionary with ``status`` — ``single`` (``target``, ``subject``,
        ``hunks``), ``multi`` (``owners``, one per owning commit, to split
        into one fixup each), ``out_of_branch`` (``fallback_target`` when
        every hunk blames to base history) or ``no_staged`` — plus
        ``base`` and ``orphan_hunks``. A failure returns ``{"error": ...}``.
    """
    from dev10x.coding import git as git_tools

    return await git_tools.find_fixup_target(base=base)


@mcp_tool
async def worktree_prune_candidates(
    base: str = "develop",
    paths: list[str] | None = None,
    cwd: str | None = None,
) -> Result[dict]:
    """Classify every worktree of this repo as remove, ask or keep (GH-1930).

    Read-only: it runs ``git worktree list``, per-worktree ``git status`` /
    ``rev-list`` / ``merge-base``, ``gh pr list --head`` per branch and
    ``herdr worktree list`` when herdr is installed, and changes nothing.

    Args:
        base: Base branch; qualified to ``origin/<base>`` when that ref exists.
        paths: Re-classify only these absolute worktree paths — the re-read a
            caller makes right before removing one. Paths no longer listed by
            git come back under ``not_found``.
        cwd: Effective working directory (GH-979) — any checkout of the repo.

    Returns:
        ``worktrees`` (one entry per worktree: ``path``, ``branch``,
        ``class`` remove/ask/keep, ``reason``, ``dirty_paths``,
        ``mirror_paths``, ``force_required``, ``unpushed_commits``,
        ``ahead_of_base``, ``merged_by``, ``pull_request``, ``open_workspace_id``,
        ``last_commit_at``), the ``remove`` / ``ask`` / ``keep`` path lists,
        ``not_found``, ``base`` and ``herdr`` (absent / read / error: ...).
    """
    from dev10x.coding.git import worktree_prune

    return await worktree_prune.worktree_prune_candidates(base=base, paths=paths)


@mcp_tool
async def setup_aliases() -> Result[dict]:
    """Set up global git aliases for branch comparison operations.

    Returns:
        Dictionary with keys: success (bool), output (str)
    """
    from dev10x.coding import git as git_tools

    return await git_tools.setup_aliases()
