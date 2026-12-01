"""squash_answer_status: bind a reviewer's squash answer to its ask (GH-2014)."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterator, Sequence
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from dev10x.coding.github import squash_answer
from dev10x.core.domain.common.result import ErrorResult, SuccessResult, err
from dev10x.core.github import _gateway
from dev10x.mcp import server_cli as cli_server
from tests.github.graphql_doubles import completed

HEAD = "a" * 40
TREE = "b" * 40
OTHER_TREE = "c" * 40
ASK_AT = "2026-11-30T10:00:00Z"
BEFORE = "2026-11-30T09:00:00Z"
AFTER = "2026-11-30T11:00:00Z"
LATER = "2026-11-30T12:00:00Z"


def _author(*, login: str, typename: str = "User") -> dict[str, str]:
    return {"__typename": typename, "login": login}


def _comment(
    *,
    login: str,
    body: str,
    created_at: str = AFTER,
    association: str = "MEMBER",
    typename: str = "User",
    editor: str | None = None,
    edited_at: str | None = None,
) -> dict[str, Any]:
    return {
        "url": f"https://github.com/owner/repo/pull/7#issuecomment-{login}-{created_at}",
        "body": body,
        "createdAt": created_at,
        "lastEditedAt": edited_at,
        "authorAssociation": association,
        "author": _author(login=login, typename=typename),
        "editor": {"login": editor} if editor else None,
    }


def _ask(
    *,
    number: int = 1,
    tree: str = TREE,
    mentions: str = "@alice",
    login: str = "author",
    created_at: str = ASK_AT,
    editor: str | None = None,
    edited_at: str | None = None,
) -> dict[str, Any]:
    body = (
        f"<!-- squash-ask ask={number} tree={tree} -->\n"
        f"{mentions} the round's fixups are pushed and every thread is answered. "
        f"Reply `squash ask={number}` to let the agent squash them."
    )
    return _comment(
        login=login,
        body=body,
        created_at=created_at,
        association="OWNER",
        editor=editor,
        edited_at=edited_at,
    )


def _review(
    *,
    login: str,
    state: str = "COMMENTED",
    submitted_at: str = BEFORE,
    typename: str = "User",
) -> dict[str, Any]:
    return {
        "author": _author(login=login, typename=typename),
        "state": state,
        "submittedAt": submitted_at,
    }


def _thread(
    *,
    comments: Sequence[tuple[str, str]],
    truncated: bool = False,
) -> dict[str, Any]:
    return {
        "comments": {
            "pageInfo": {"hasNextPage": truncated},
            "nodes": [
                {"author": _author(login=login), "createdAt": created_at}
                for login, created_at in comments
            ],
        }
    }


def _window(
    *,
    nodes: Sequence[dict[str, Any]],
    flag: str,
    truncated: bool = False,
) -> dict[str, Any]:
    return {"pageInfo": {flag: truncated}, "nodes": list(nodes)}


def _pr(
    *,
    comments: Sequence[dict[str, Any]],
    reviews: Sequence[dict[str, Any]] = (),
    threads: Sequence[dict[str, Any]] = (),
    requested: Sequence[dict[str, Any]] = (),
    truncated: Sequence[str] = (),
    head: str = HEAD,
    commit_oid: str = HEAD,
    tree: str | None = TREE,
) -> dict[str, Any]:
    return {
        "author": _author(login="Author"),
        "headRefOid": head,
        "commits": {"nodes": [{"commit": {"oid": commit_oid, "tree": {"oid": tree}}}]},
        "reviewRequests": _window(
            nodes=[{"requestedReviewer": reviewer} for reviewer in requested],
            flag="hasNextPage",
            truncated="reviewRequests" in truncated,
        ),
        "reviews": _window(
            nodes=reviews or [_review(login="alice")],
            flag="hasPreviousPage",
            truncated="reviews" in truncated,
        ),
        "reviewThreads": _window(
            nodes=threads,
            flag="hasNextPage",
            truncated="reviewThreads" in truncated,
        ),
        "comments": _window(
            nodes=comments,
            flag="hasPreviousPage",
            truncated="comments" in truncated,
        ),
    }


def _summarize(
    *,
    pr: dict[str, Any],
    local_head: str | None = HEAD,
    local_tree: str | None = TREE,
) -> dict[str, Any]:
    return squash_answer.summarize(pr=pr, local_head=local_head, local_tree=local_tree)


def _row(*, report: dict[str, Any], login: str) -> dict[str, Any]:
    return next(row for row in report["reviewers"] if row["login"] == login)


def _yes(*, login: str = "alice", created_at: str = AFTER) -> dict[str, Any]:
    return _comment(login=login, body="squash ask=1", created_at=created_at)


class TestClassifyAnswer:
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("squash ask=1", "yes"),
            ("  Squash ask=1.  ", "yes"),
            ("yes, squash ask 1", "yes"),
            ("ok to squash ask=1!", "yes"),
            ("LGTM squash ask = 1", "yes"),
            ("yes\nask=1", "yes"),
            ("squash ask=2", "other_ask"),
            ("squash", "unbound"),
            ("yes.", "unbound"),
            ("squash? not yet", "not_yes"),
            ("no", "not_yes"),
            ("don't squash ask=1", "not_yes"),
            ("squash ask=1 but fix X first", "not_yes"),
            ("squash ask=01", "not_yes"),
            ("squash ask=１", "not_yes"),
            ("squash​ask=1", "not_yes"),
            ("> squash ask=1", "not_yes"),
            ("👍", "not_yes"),
            ("squash ask=1" + " " * 64, "yes"),
            ("squash ask=1 " + "x" * 64, "not_yes"),
        ],
    )
    def test_matches_only_the_fixed_grammar(self, body: str, expected: str) -> None:
        assert squash_answer.classify_answer(body=body, ask_number=1) == expected


class TestSignedOff:
    @pytest.fixture
    def report(self) -> dict[str, Any]:
        return _summarize(pr=_pr(comments=[_ask(), _yes(login="Alice")]))

    def test_verdict_is_squash(self, report: dict[str, Any]) -> None:
        assert (report["verdict"], report["signed_off"]) == ("squash", True)

    def test_reports_the_ask(self, report: dict[str, Any]) -> None:
        assert (report["ask"]["number"], report["ask"]["addressed"]) == (1, ["alice"])

    def test_reports_the_head_to_lease_on(self, report: dict[str, Any]) -> None:
        assert (report["head_sha"], report["head_tree"]) == (HEAD, TREE)

    def test_reviewer_said_yes(self, report: dict[str, Any]) -> None:
        assert _row(report=report, login="alice")["state"] == "yes"

    def test_links_the_answer(self, report: dict[str, Any]) -> None:
        assert _row(report=report, login="alice")["answer_url"].startswith("https://")

    def test_never_echoes_comment_text(self, report: dict[str, Any]) -> None:
        assert "fixups are pushed" not in json.dumps(report)


class TestNoAsk:
    def test_no_marker_is_no_ask(self) -> None:
        report = _summarize(pr=_pr(comments=[_comment(login="alice", body="hi")]))

        assert (report["verdict"], report["ask"]) == ("no_ask", None)

    def test_marker_not_on_the_first_line_is_not_an_ask(self) -> None:
        body = "hello\n<!-- squash-ask ask=1 tree=" + TREE + " -->"

        report = _summarize(pr=_pr(comments=[_comment(login="author", body=body)]))

        assert report["verdict"] == "no_ask"


class TestForgedOrMalformedAsk:
    @pytest.mark.parametrize(
        "comments",
        [
            [_ask(login="mallory")],
            [_ask(), _ask(number=2, login="mallory", created_at=AFTER)],
            [_comment(login="author", body="<!-- squash-ask ask=1 tree=abc -->\n@alice")],
            [_comment(login="author", body="<!-- squash-ask ask=1 -->\n@alice")],
            [_ask(editor="mallory")],
            [_ask(tree=OTHER_TREE, edited_at=LATER)],
            [_ask(), _ask(number=3, created_at=AFTER)],
            [_ask(), _ask(number=1, created_at=AFTER)],
            [_ask(mentions="nobody addressed")],
            [_ask(created_at="")],
        ],
        ids=[
            "posted-by-another-user",
            "forged-follow-up",
            "short-tree",
            "no-tree",
            "edited-by-another-user",
            "edited-by-its-author",
            "skipped-number",
            "duplicate-number",
            "no-addressee",
            "no-creation-time",
        ],
    )
    def test_is_ambiguous(self, comments: list[dict[str, Any]]) -> None:
        report = _summarize(pr=_pr(comments=comments))

        assert (report["verdict"], report["signed_off"]) == ("ambiguous", False)


class TestStale:
    def test_ask_for_another_tree_is_stale(self) -> None:
        pr = _pr(comments=[_ask(tree=OTHER_TREE), _yes()])

        assert _summarize(pr=pr)["verdict"] == "stale"

    def test_local_tree_other_than_the_pr_head_is_stale(self) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), _yes()]), local_tree=OTHER_TREE)

        assert (report["verdict"], report["signed_off"]) == ("stale", False)

    def test_yes_to_an_earlier_ask_does_not_count(self) -> None:
        pr = _pr(comments=[_ask(tree=OTHER_TREE), _yes(), _ask(number=2, created_at=LATER)])

        report = _summarize(pr=pr)

        assert _row(report=report, login="alice")["state"] == "silent"


class TestPending:
    @pytest.mark.parametrize(
        ("answers", "state"),
        [
            ([], "silent"),
            ([_yes(created_at=BEFORE)], "silent"),
            ([_comment(login="alice", body="squash ask=2")], "other_ask"),
            ([_comment(login="alice", body="squash")], "unbound"),
            ([_comment(login="alice", body="not yet")], "not_yes"),
            (
                [_yes(), _comment(login="alice", body="wait", created_at=LATER)],
                "not_yes",
            ),
            ([_comment(login="author", body="squash ask=1")], "silent"),
        ],
        ids=[
            "silence",
            "answer-before-the-ask",
            "answer-to-another-ask",
            "answer-without-ask-number",
            "refusal",
            "later-comment-revokes",
            "pr-author-answers-for-them",
        ],
    )
    def test_keeps_the_fixups(self, answers: list[dict[str, Any]], state: str) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), *answers]))

        assert (report["verdict"], _row(report=report, login="alice")["state"]) == (
            "pending",
            state,
        )

    def test_one_reviewer_of_two_is_not_enough(self) -> None:
        pr = _pr(
            comments=[_ask(mentions="@alice @bob"), _yes()],
            reviews=[_review(login="alice"), _review(login="bob")],
        )

        report = _summarize(pr=pr)

        assert (report["verdict"], report["reasons"]) == ("pending", ["bob: silent"])

    def test_every_reviewer_saying_yes_signs_off(self) -> None:
        pr = _pr(
            comments=[
                _ask(mentions="@alice, @bob and @alice again"),
                _yes(),
                _comment(login="bob", body="yes ask=1"),
            ],
            reviews=[_review(login="alice"), _review(login="bob")],
        )

        report = _summarize(pr=pr)

        assert (report["verdict"], report["ask"]["addressed"]) == ("squash", ["alice", "bob"])


class TestApprovalIsNotASignOff:
    @pytest.mark.parametrize(
        "comments",
        [[_ask()], [_ask(), _comment(login="alice", body="wait")]],
        ids=["approval-only", "approval-and-refusal"],
    )
    def test_approval_alone_keeps_the_fixups(self, comments: list[dict[str, Any]]) -> None:
        pr = _pr(comments=comments, reviews=[_review(login="alice", state="APPROVED")])

        assert _summarize(pr=pr)["verdict"] == "pending"

    def test_approval_after_a_yes_withdraws_it(self) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            reviews=[_review(login="alice", state="APPROVED", submitted_at=LATER)],
        )

        assert _row(report=_summarize(pr=pr), login="alice")["state"] == "withdrawn"


class TestEveryReviewerMustBeAsked:
    @pytest.mark.parametrize(
        "pr_kwargs",
        [
            {"reviews": [_review(login="alice"), _review(login="bob", state="CHANGES_REQUESTED")]},
            {"reviews": [_review(login="alice"), _review(login="bob", state="APPROVED")]},
            {"requested": [_author(login="bob")]},
            {"reviews": [_review(login="alice"), _review(login="bob")]},
            {"reviews": [_review(login="alice"), _review(login="bob", state="DISMISSED")]},
            {"threads": [_thread(comments=[("bob", BEFORE)])]},
            {"threads": [_thread(comments=[("alice", BEFORE), ("bob", BEFORE)])]},
        ],
        ids=[
            "changes-requested",
            "approved",
            "requested",
            "commented-only",
            "dismissed-only",
            "thread-starter-only",
            "thread-reply-only",
        ],
    )
    def test_reviewer_left_out_of_the_ask_blocks(self, pr_kwargs: dict[str, Any]) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), _yes()], **pr_kwargs))

        assert (report["verdict"], "bob" in report["reasons"][0]) == ("ambiguous", True)

    def test_team_request_cannot_be_answered(self) -> None:
        pr = _pr(comments=[_ask(), _yes()], requested=[{"__typename": "Team"}])

        assert _summarize(pr=pr)["verdict"] == "ambiguous"

    @pytest.mark.parametrize(
        "pr_kwargs",
        [
            {
                "reviews": [
                    _review(login="alice"),
                    _review(login="ci", typename="Bot", state="APPROVED"),
                ]
            },
            {"reviews": [_review(login="alice"), _review(login="author", state="APPROVED")]},
            {"reviews": [_review(login="alice"), _review(login="bob", state="PENDING")]},
            {"threads": [_thread(comments=[("alice", BEFORE), ("author", BEFORE)])]},
        ],
        ids=["bot", "pr-author", "pending-review", "pr-author-reply"],
    )
    def test_others_need_not_be_asked(self, pr_kwargs: dict[str, Any]) -> None:
        assert _summarize(pr=_pr(comments=[_ask(), _yes()], **pr_kwargs))["verdict"] == "squash"


class TestRound3Findings:
    def test_review_in_the_same_second_withdraws_a_yes(self) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            reviews=[_review(login="alice"), _review(login="alice", submitted_at=AFTER)],
        )

        assert _row(report=_summarize(pr=pr), login="alice")["state"] == "withdrawn"

    def test_local_head_other_than_the_pr_head_is_stale(self) -> None:
        report = squash_answer.summarize(
            pr=_pr(comments=[_ask(), _yes()]),
            local_head="f" * 40,
            local_tree=TREE,
        )

        assert report["verdict"] == "stale"


class TestWithdrawal:
    def test_later_inline_reply_withdraws_a_yes(self) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            threads=[_thread(comments=[("bob", BEFORE), ("alice", LATER)])],
        )

        assert _row(report=_summarize(pr=pr), login="alice")["state"] == "withdrawn"

    def test_earlier_inline_reply_keeps_a_yes(self) -> None:
        pr = _pr(comments=[_ask(), _yes()], threads=[_thread(comments=[("alice", BEFORE)])])

        assert _summarize(pr=pr)["verdict"] == "squash"

    @pytest.mark.parametrize("state", ["COMMENTED", "CHANGES_REQUESTED", "DISMISSED"])
    def test_later_review_of_any_state_withdraws_a_yes(self, state: str) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            reviews=[
                _review(login="alice"),
                _review(login="alice", state=state, submitted_at=LATER),
            ],
        )

        assert _summarize(pr=pr)["verdict"] != "squash"

    def test_pending_review_is_not_a_word(self) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            reviews=[
                _review(login="alice"),
                _review(login="alice", state="PENDING", submitted_at=LATER),
            ],
        )

        assert _summarize(pr=pr)["verdict"] == "squash"


class TestStanding:
    @pytest.mark.parametrize(
        ("answer", "state"),
        [
            (
                _comment(login="alice", body="squash ask=1", association="CONTRIBUTOR"),
                "no_standing",
            ),
            (_comment(login="alice", body="squash ask=1", association="NONE"), "no_standing"),
            (_comment(login="alice", body="squash ask=1", typename="Bot"), "no_standing"),
            (_comment(login="alice", body="squash ask=1", editor="mallory"), "edited"),
            (
                _comment(login="alice", body="squash ask=1", editor="alice", edited_at=LATER),
                "edited",
            ),
        ],
        ids=[
            "contributor",
            "no-association",
            "bot-account",
            "edited-by-another-user",
            "edited-by-its-author",
        ],
    )
    def test_answer_that_cannot_count_is_ambiguous(
        self,
        answer: dict[str, Any],
        state: str,
    ) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), answer]))

        assert (report["verdict"], _row(report=report, login="alice")["state"]) == (
            "ambiguous",
            state,
        )

    @pytest.mark.parametrize(
        "pr_kwargs",
        [
            {"reviews": [_review(login="bob")]},
            {"reviews": [_review(login="alice", state="PENDING")]},
            {"reviews": [_review(login="alice", typename="Bot")]},
        ],
        ids=["no-review-role", "pending-review-only", "bot-review"],
    )
    def test_addressee_without_a_review_role_cannot_sign(self, pr_kwargs: dict[str, Any]) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), _yes()], **pr_kwargs))

        assert (report["verdict"], _row(report=report, login="alice")["standing"]) == (
            "ambiguous",
            False,
        )

    @pytest.mark.parametrize(
        "pr_kwargs",
        [
            {"requested": [_author(login="alice")]},
            {"threads": [_thread(comments=[("alice", BEFORE)])]},
            {"threads": [_thread(comments=[("author", BEFORE), ("alice", BEFORE)])]},
        ],
        ids=["requested-reviewer", "thread-starter", "thread-reply"],
    )
    def test_review_role_grants_standing(self, pr_kwargs: dict[str, Any]) -> None:
        pr = _pr(
            comments=[_ask(), _yes()],
            reviews=[_review(login="alice", state="PENDING")],
            **pr_kwargs,
        )

        assert _summarize(pr=pr)["verdict"] == "squash"

    def test_mentioning_the_pr_author_addresses_nobody_extra(self) -> None:
        pr = _pr(comments=[_ask(mentions="@author @alice"), _yes()])

        assert _summarize(pr=pr)["ask"]["addressed"] == ["alice"]

    def test_email_address_is_not_a_mention(self) -> None:
        pr = _pr(comments=[_ask(mentions="mail alice@example.com")])

        assert _summarize(pr=pr)["verdict"] == "ambiguous"


class TestUnreadable:
    @pytest.mark.parametrize(
        "connection",
        ["comments", "reviews", "reviewThreads", "reviewRequests"],
    )
    def test_truncated_window_never_squashes(self, connection: str) -> None:
        pr = _pr(comments=[_ask(), _yes()], truncated=[connection])

        report = _summarize(pr=pr)

        assert (report["verdict"], report["truncated"]) == ("truncated", [connection])

    @pytest.mark.parametrize(
        "connection",
        ["comments", "reviews", "reviewThreads", "reviewRequests"],
    )
    def test_unread_window_never_squashes(self, connection: str) -> None:
        pr = _pr(comments=[_ask(), _yes()])
        pr[connection] = None

        assert _summarize(pr=pr)["verdict"] == "truncated"

    @pytest.mark.parametrize(
        "thread",
        [
            _thread(comments=[("bob", BEFORE)], truncated=True),
            {"comments": {"nodes": [{"author": _author(login="bob"), "createdAt": BEFORE}]}},
        ],
        ids=["more-than-100", "no-page-info"],
    )
    def test_unreadable_thread_comments_never_squash(self, thread: dict[str, Any]) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), _yes()], threads=[thread]))

        assert (report["verdict"], report["truncated"]) == (
            "truncated",
            ["reviewThreads.comments"],
        )

    def test_missing_pr_author_is_undetermined(self) -> None:
        pr = _pr(comments=[_ask(), _yes()])
        pr["author"] = None

        assert _summarize(pr=pr)["verdict"] == "undetermined"

    def test_unreadable_local_tree_is_undetermined(self) -> None:
        report = _summarize(pr=_pr(comments=[_ask(), _yes()]), local_tree=None)

        assert report["verdict"] == "undetermined"

    @pytest.mark.parametrize(
        "pr_kwargs",
        [{"commit_oid": "e" * 40}, {"tree": None}, {"head": ""}],
        ids=["head-moved", "no-tree", "no-head"],
    )
    def test_unreadable_head_is_undetermined(self, pr_kwargs: dict[str, Any]) -> None:
        pr = _pr(comments=[_ask(), _yes()], **pr_kwargs)

        assert _summarize(pr=pr)["verdict"] == "undetermined"


class TestAdversarialInput:
    def test_64_kib_mention_flood_folds_quickly(self) -> None:
        flood = ("@a-" * 22000)[:65536]
        pr = _pr(
            comments=[
                _ask(mentions="@alice " + flood),
                *[_comment(login="alice", body=flood) for _ in range(50)],
                _yes(created_at=LATER),
            ],
        )

        started = time.perf_counter()
        report = _summarize(pr=pr)
        elapsed = time.perf_counter() - started

        assert (report["verdict"], elapsed < 1.0) == ("ambiguous", True)

    def test_64_kib_answer_flood_folds_quickly(self) -> None:
        flood = ("squash ask=1 " * 6000)[:65536]
        pr = _pr(comments=[_ask(), *[_comment(login="alice", body=flood) for _ in range(99)]])

        started = time.perf_counter()
        report = _summarize(pr=pr)
        elapsed = time.perf_counter() - started

        assert (report["verdict"], elapsed < 1.0) == ("pending", True)


@pytest.fixture
def mock_git() -> Iterator[AsyncMock]:
    with patch.object(_gateway, "async_run", new_callable=AsyncMock) as mock:
        mock.return_value = completed(stdout=f"{HEAD}\n{TREE}\n")
        yield mock


class TestReadLocalHead:
    @pytest.mark.asyncio
    async def test_reads_head_and_tree_in_the_given_checkout(self, mock_git: AsyncMock) -> None:
        result = await squash_answer.read_local_head(cwd="/work/checkout")

        assert isinstance(result, SuccessResult)
        assert result.value == (HEAD, TREE)
        assert mock_git.call_args.kwargs["cwd"] == "/work/checkout"

    @pytest.mark.parametrize(
        "response",
        [
            completed(returncode=128, stderr="not a git repository"),
            completed(returncode=128),
            completed(stdout=f"{HEAD}\n"),
            completed(stdout="HEAD\nHEAD^{tree}\n"),
        ],
        ids=["git-error", "silent-error", "one-line", "not-shas"],
    )
    @pytest.mark.asyncio
    async def test_unreadable_head_is_an_error(
        self,
        mock_git: AsyncMock,
        response: subprocess.CompletedProcess[str],
    ) -> None:
        mock_git.return_value = response

        result = await squash_answer.read_local_head(cwd=None)

        assert isinstance(result, ErrorResult)


@pytest.mark.usefixtures("mock_resolve_repo")
class TestSquashAnswerStatusTool:
    @pytest.mark.asyncio
    async def test_reports_the_verdict(self, mock_graphql: AsyncMock, mock_git: AsyncMock) -> None:
        pr = _pr(comments=[_ask(), _yes()])
        mock_graphql.return_value = completed(
            stdout=json.dumps({"data": {"repository": {"pullRequest": pr}}})
        )

        result = await cli_server.squash_answer_status(pr_number=7, cwd="/work/checkout")

        assert (result["repo"], result["pr_number"], result["verdict"]) == (
            "owner/repo",
            7,
            "squash",
        )
        assert (result["local_head"], result["local_tree"]) == (HEAD, TREE)
        assert mock_git.call_args.kwargs["cwd"] == "/work/checkout"

    @pytest.mark.asyncio
    async def test_unreadable_checkout_never_squashes(
        self,
        mock_graphql: AsyncMock,
        mock_git: AsyncMock,
    ) -> None:
        mock_graphql.return_value = completed(
            stdout=json.dumps(
                {"data": {"repository": {"pullRequest": _pr(comments=[_ask(), _yes()])}}}
            )
        )
        mock_git.return_value = completed(returncode=128)

        result = await squash_answer.squash_answer_status(pr_number=7)

        assert isinstance(result, SuccessResult)
        assert (result.value["verdict"], result.value["local_tree"]) == ("undetermined", None)

    @pytest.mark.asyncio
    async def test_queries_the_requested_pr(
        self,
        mock_graphql: AsyncMock,
        mock_git: AsyncMock,
    ) -> None:
        mock_graphql.return_value = completed(
            stdout=json.dumps({"data": {"repository": {"pullRequest": _pr(comments=[])}}})
        )

        await squash_answer.squash_answer_status(pr_number=7)

        query = mock_graphql.call_args.kwargs["fields"]["query"]
        assert 'repository(owner: "owner", name: "repo")' in query
        assert "pullRequest(number: 7)" in query

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (completed(returncode=1, stderr="HTTP 502"), "HTTP 502"),
            (
                completed(stdout=json.dumps({"data": {"repository": {"pullRequest": None}}})),
                "PR #7 not found",
            ),
        ],
        ids=["gh-failure", "no-pr"],
    )
    @pytest.mark.asyncio
    async def test_failures_are_errors(
        self,
        mock_graphql: AsyncMock,
        response: subprocess.CompletedProcess[str],
        message: str,
    ) -> None:
        mock_graphql.return_value = response

        result = await squash_answer.squash_answer_status(pr_number=7)

        assert isinstance(result, ErrorResult)
        assert message in result.error


class TestRepoResolution:
    @pytest.mark.asyncio
    async def test_unresolvable_repo_is_an_error(self) -> None:
        with patch.object(
            _gateway,
            "_resolve_repo",
            new_callable=AsyncMock,
            return_value=err("Could not detect repository."),
        ):
            result = await squash_answer.squash_answer_status(pr_number=7)

        assert isinstance(result, ErrorResult)
