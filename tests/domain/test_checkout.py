"""Which checkout a write wrapper acted on, and whether it has work (GH-2045)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from dev10x.core.domain.checkout import (
    ResolvedCheckout,
    commits_ahead,
    resolve_checkout,
)
from dev10x.core.domain.git_context import GitContext


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=30)


def _commit(*, repo: Path, name: str) -> None:
    (repo / name).write_text(name)
    _git("add", name, cwd=repo)
    _git("commit", "-m", name, cwd=repo)


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git("init", "--bare", "--initial-branch=develop", str(origin), cwd=tmp_path)
    _git("clone", str(origin), str(work), cwd=tmp_path)
    _git("config", "user.email", "t@example.com", cwd=work)
    _git("config", "user.name", "t", cwd=work)
    _git("checkout", "-b", "develop", cwd=work)
    _commit(repo=work, name="base.txt")
    _git("push", "-u", "origin", "develop", cwd=work)
    _git("checkout", "-b", "janusz/GH-2045/feature", cwd=work)
    return work


class TestResolveCheckout:
    def test_names_the_toplevel_and_branch(self, clone: Path) -> None:
        checkout = resolve_checkout(context=GitContext(cwd=str(clone)))

        assert checkout == ResolvedCheckout(
            cwd=str(clone.resolve()),
            branch="janusz/GH-2045/feature",
        )

    def test_outside_a_repo_degrades_to_unknown(self, tmp_path: Path) -> None:
        checkout = resolve_checkout(context=GitContext(cwd=str(tmp_path)))

        assert checkout.cwd == "unknown"

    def test_payload_carries_cwd_and_branch(self) -> None:
        checkout = ResolvedCheckout(cwd="/wt", branch="feature")

        assert checkout.as_payload() == {"cwd": "/wt", "branch": "feature"}


class TestCommitsAhead:
    def test_an_empty_branch_is_zero_ahead(self, clone: Path) -> None:
        count = commits_ahead(
            context=GitContext(cwd=str(clone)),
            head="janusz/GH-2045/feature",
            base_branch=None,
        )

        assert count == 0

    def test_counts_commits_past_the_detected_base(self, clone: Path) -> None:
        _commit(repo=clone, name="one.txt")
        _commit(repo=clone, name="two.txt")

        count = commits_ahead(
            context=GitContext(cwd=str(clone)),
            head="janusz/GH-2045/feature",
            base_branch=None,
        )

        assert count == 2

    def test_an_explicit_base_is_used_as_given(self, clone: Path) -> None:
        context = MagicMock()
        context.run.return_value = "3"

        count = commits_ahead(context=context, head="feature", base_branch="main")

        assert count == 3
        context.run.assert_called_once()
        assert "origin/main..feature" in context.run.call_args.args

    def test_falls_through_to_the_first_existing_base(self) -> None:
        context = MagicMock()
        context.run.side_effect = [
            subprocess.CalledProcessError(returncode=128, cmd=["git"]),
            subprocess.CalledProcessError(returncode=128, cmd=["git"]),
            "5",
        ]

        count = commits_ahead(context=context, head="feature", base_branch=None)

        assert count == 5
        assert "origin/main..feature" in context.run.call_args.args

    def test_no_resolvable_base_is_undetermined(self, clone: Path) -> None:
        count = commits_ahead(
            context=GitContext(cwd=str(clone)),
            head="janusz/GH-2045/feature",
            base_branch="no-such-base",
        )

        assert count is None
