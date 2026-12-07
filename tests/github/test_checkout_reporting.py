"""GH-2045: a write wrapper says which checkout it acted on.

A subagent that called `create_pr` without `cwd` resolved its
dispatcher's checkout, pushed that empty branch to origin and only then
failed. `create_pr` now refuses a zero-ahead head before pushing, and
every write wrapper reports the resolved checkout so a caller can spot
the mismatch before it reports success.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dev10x.coding import github as gh
from dev10x.coding.git import push_safe
from dev10x.core.domain.common.result import ErrorResult, SuccessResult, ok
from dev10x.core.github import _gateway as gateway
from dev10x.core.subprocess_utils import use_cwd
from tests.fakers.git_origin import FEATURE_BRANCH, make_clone_on_empty_feature

_JOB_STORY = (
    "**When** a crew worker opens a PR, **the foreman wants** it to come "
    "from the worker's checkout, **so the supervisor can** trust the branch."
)
_BODY = f"{_JOB_STORY}\n\nFixes: #2045"


def _completed(*, stdout: str = "{}") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


@pytest.fixture
def git_context() -> Iterator[MagicMock]:
    with patch("dev10x.core.domain.git_context.GitContext") as mock_ctx:
        mock_ctx.return_value.toplevel = "/work/dispatcher"
        mock_ctx.return_value.branch = "janusz/GH-8/gchat-pubsub"
        mock_ctx.return_value.run.return_value = "2"
        yield mock_ctx.return_value


@pytest.fixture
def script() -> Iterator[AsyncMock]:
    with patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock) as mock:
        mock.return_value = _completed(stdout="https://github.com/o/r/pull/7\n7")
        yield mock


@pytest.fixture
def readback() -> Iterator[AsyncMock]:
    with patch("dev10x.coding.github.pulls.pr_get", new_callable=AsyncMock) as mock:
        mock.return_value = ok({"body": _BODY, "isDraft": False})
        yield mock


@pytest.fixture
def resolved_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    from dev10x.core.domain.common.repository_ref import RepositoryRef

    async def fake_resolve(_repo: str | None) -> object:
        return ok(RepositoryRef.parse("owner/repo"))

    monkeypatch.setattr(gateway, "_resolve_repo", fake_resolve)


@pytest.mark.usefixtures("readback")
class TestCreatePrRefusesAnEmptyHead:
    @pytest.fixture
    def refused(self, git_context: MagicMock, script: AsyncMock) -> ErrorResult:
        git_context.run.return_value = "0"
        return gh.create_pr(title="t", issue_id="GH-2045", body=_BODY)

    @pytest.mark.asyncio
    async def test_nothing_is_pushed(self, refused, script: AsyncMock) -> None:
        await refused

        script.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_error_names_the_checkout(self, refused) -> None:
        result = await refused

        assert isinstance(result, ErrorResult)
        assert "/work/dispatcher" in result.error
        assert "janusz/GH-8/gchat-pubsub" in result.error
        assert "cwd=" in result.error

    @pytest.mark.asyncio
    async def test_the_details_carry_the_checkout(self, refused) -> None:
        result = await refused

        assert result.details == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
            "head": "janusz/GH-8/gchat-pubsub",
            "commits_ahead": 0,
        }

    @pytest.mark.asyncio
    async def test_without_head_the_fix_names_cwd_and_head(self, refused) -> None:
        result = await refused

        assert "pass cwd= (your worktree path) and head=" in result.error

    @pytest.fixture
    def refused_head(self, git_context: MagicMock, script: AsyncMock) -> ErrorResult:
        git_context.run.return_value = "0"
        return gh.create_pr(title="t", issue_id="GH-2045", body=_BODY, head="janusz/GH-2045/fix")

    @pytest.mark.asyncio
    async def test_head_is_the_branch_measured(self, refused_head, git_context) -> None:
        result = await refused_head

        assert "origin/develop..janusz/GH-2045/fix" in git_context.run.call_args.args
        assert result.details == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
            "head": "janusz/GH-2045/fix",
            "commits_ahead": 0,
        }

    @pytest.mark.asyncio
    async def test_with_head_the_fix_does_not_ask_for_head_again(self, refused_head) -> None:
        result = await refused_head

        assert "head='janusz/GH-2045/fix' has no commits" in result.error
        assert "and head=" not in result.error

    @pytest.mark.asyncio
    async def test_the_explicit_base_is_measured(self, git_context: MagicMock, script) -> None:
        await gh.create_pr(title="t", issue_id="GH-2045", body=_BODY, base_branch="main")

        assert "origin/main..janusz/GH-8/gchat-pubsub" in git_context.run.call_args.args


@pytest.mark.usefixtures("readback")
class TestCreatePrReportsTheCheckout:
    @pytest.mark.asyncio
    async def test_success_payload_names_the_checkout(self, git_context, script) -> None:
        result = await gh.create_pr(title="t", issue_id="GH-2045", body=_BODY)

        assert isinstance(result, SuccessResult)
        assert result.value["checkout"] == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
            "head": "janusz/GH-8/gchat-pubsub",
            "commits_ahead": 2,
        }

    @pytest.mark.asyncio
    async def test_an_explicit_head_is_reported_apart_from_the_branch(
        self, git_context, script
    ) -> None:
        result = await gh.create_pr(title="t", issue_id="GH-2045", body=_BODY, head="worker-B")

        assert result.value["checkout"] == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
            "head": "worker-B",
            "commits_ahead": 2,
        }

    @pytest.mark.asyncio
    async def test_an_unmeasurable_head_still_opens_the_pr(
        self, git_context: MagicMock, script: AsyncMock
    ) -> None:
        git_context.run.side_effect = subprocess.CalledProcessError(returncode=128, cmd=["git"])

        result = await gh.create_pr(title="t", issue_id="GH-2045", body=_BODY)

        assert isinstance(result, SuccessResult)
        assert result.value["checkout"]["commits_ahead"] is None
        script.assert_called_once()


@pytest.mark.usefixtures("git_context", "resolved_repo", "readback")
class TestPrWritesReportTheCheckout:
    @pytest.mark.parametrize(
        "transport, call",
        [
            ("async_run", lambda: gh.pr_ready(pr_number=7)),
            ("_gh_api_raw", lambda: gh.update_pr(pr_number=7, body=_BODY)),
        ],
        ids=["pr_ready", "update_pr"],
    )
    @pytest.mark.asyncio
    async def test_payload_names_the_checkout(self, transport: str, call) -> None:
        with patch.object(gateway, transport, new_callable=AsyncMock) as mock_transport:
            mock_transport.return_value = _completed()
            result = await call()

        assert isinstance(result, SuccessResult)
        assert result.value["checkout"] == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
        }


@pytest.mark.usefixtures("readback")
class TestCreatePrRefusesAnEmptyHeadInARealRepo:
    """Not mock-only: a real clone whose feature branch sits on origin/develop."""

    @pytest.mark.asyncio
    async def test_nothing_is_pushed(self, tmp_path: Path, script: AsyncMock) -> None:
        clone = make_clone_on_empty_feature(root=tmp_path)

        with use_cwd(str(clone)):
            result = await gh.create_pr(title="t", issue_id="GH-2045", body=_BODY)

        assert isinstance(result, ErrorResult)
        assert result.details == {
            "cwd": str(clone.resolve()),
            "branch": FEATURE_BRANCH,
            "head": FEATURE_BRANCH,
            "commits_ahead": 0,
        }
        script.assert_not_called()


class TestPushSafeReportsRatherThanRefuses:
    """A zero-ahead push is how a branch is first published, so it goes ahead."""

    @pytest.mark.asyncio
    @patch("dev10x.coding.git.async_run_script", new_callable=AsyncMock)
    async def test_an_empty_branch_is_pushed_and_reported(
        self,
        mock_run_script: AsyncMock,
        git_context: MagicMock,
    ) -> None:
        git_context.run.return_value = "0"
        mock_run_script.return_value = _completed(stdout='{"pushed":true,"ref":"feature"}')

        result = await push_safe(args=["origin", "feature"], protected_branches=["main"])

        assert isinstance(result, SuccessResult)
        assert result.value["pushed"] is True
        assert result.value["checkout"] == {
            "cwd": "/work/dispatcher",
            "branch": "janusz/GH-8/gchat-pubsub",
            "commits_ahead": 0,
        }

    @pytest.mark.asyncio
    @patch("dev10x.coding.git.async_run_script", new_callable=AsyncMock)
    async def test_a_failed_push_is_left_as_is(
        self,
        mock_run_script: AsyncMock,
        git_context: MagicMock,
    ) -> None:
        mock_run_script.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="rejected"
        )

        result = await push_safe(args=["origin", "feature"], protected_branches=["main"])

        assert isinstance(result, ErrorResult)
        assert result.details == {}
