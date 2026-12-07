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
from tests.fakers.git_origin import FEATURE_BRANCH, commit_file, make_clone_on_empty_feature


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    return make_clone_on_empty_feature(root=tmp_path)


class TestResolveCheckout:
    def test_names_the_toplevel_and_branch(self, clone: Path) -> None:
        checkout = resolve_checkout(context=GitContext(cwd=str(clone)))

        assert checkout == ResolvedCheckout(
            cwd=str(clone.resolve()),
            branch=FEATURE_BRANCH,
        )

    def test_outside_a_repo_the_cwd_is_none(self, tmp_path: Path) -> None:
        checkout = resolve_checkout(context=GitContext(cwd=str(tmp_path)))

        assert checkout.cwd is None

    def test_payload_carries_cwd_and_branch(self) -> None:
        checkout = ResolvedCheckout(cwd="/wt", branch="feature")

        assert checkout.as_payload() == {"cwd": "/wt", "branch": "feature"}


class TestCommitsAhead:
    def test_an_empty_branch_is_zero_ahead(self, clone: Path) -> None:
        count = commits_ahead(
            context=GitContext(cwd=str(clone)),
            head=FEATURE_BRANCH,
            base_branch=None,
        )

        assert count == 0

    def test_counts_commits_past_the_detected_base(self, clone: Path) -> None:
        commit_file(repo=clone, name="one.txt")
        commit_file(repo=clone, name="two.txt")

        count = commits_ahead(
            context=GitContext(cwd=str(clone)),
            head=FEATURE_BRANCH,
            base_branch=None,
        )

        assert count == 2

    @pytest.mark.parametrize("base_branch", ["main", "origin/main"])
    def test_an_explicit_base_is_measured_against_origin(self, base_branch: str) -> None:
        context = MagicMock()
        context.run.return_value = "3"

        count = commits_ahead(context=context, head="feature", base_branch=base_branch)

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
            head=FEATURE_BRANCH,
            base_branch="no-such-base",
        )

        assert count is None
