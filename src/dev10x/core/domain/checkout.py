"""Which checkout a write wrapper acted on, and whether it has work (GH-2045)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from dev10x.core.domain import git_context
from dev10x.core.domain.git_context import GIT_TIMEOUT_SECONDS, GitContext

# Same order as detect-base-branch.sh: the first one origin carries is the base.
BASE_BRANCH_NAMES = ("develop", "development", "main", "master", "trunk")

_GIT_FAILURES = (
    subprocess.CalledProcessError,
    subprocess.TimeoutExpired,
    OSError,
    ValueError,
)


@dataclass(frozen=True)
class ResolvedCheckout:
    cwd: str | None
    branch: str

    def as_payload(self) -> dict[str, str | None]:
        return {"cwd": self.cwd, "branch": self.branch}


def new_git_context() -> GitContext:
    # Looked up on the module so a patch of git_context.GitContext reaches it.
    return git_context.GitContext()


def resolve_checkout(*, context: GitContext) -> ResolvedCheckout:
    return ResolvedCheckout(
        cwd=context.toplevel,
        branch=str(context.branch),
    )


def commits_ahead(
    *,
    context: GitContext,
    head: str,
    base_branch: str | None,
) -> int | None:
    candidates = (base_branch.removeprefix("origin/"),) if base_branch else BASE_BRANCH_NAMES
    for candidate in candidates:
        try:
            count = context.run(
                "rev-list",
                "--count",
                f"origin/{candidate}..{head}",
                timeout=GIT_TIMEOUT_SECONDS,
            )
            return int(count)
        except _GIT_FAILURES:
            continue
    return None
