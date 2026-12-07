"""Unit tests for dev10x.coding.github (GH-386).

Contract class: mock
  All tests in this module patch the API boundary (``_gh_api_raw``,
  ``async_run``, ``async_run_script``) and supply canned payloads.
  They verify business logic, argument construction, and return-value
  shapes — but cannot detect invalid GraphQL field selections or
  invalid ``gh pr view --json`` fields because the mock accepts any
  shape the test author provides.

For static validation of GraphQL queries and ``gh pr view`` field lists,
see ``tests/github/test_graphql_static.py`` (contract-class: static-lint).

See ``docs/github-contract-test-boundary.md`` for the full boundary doc.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from dev10x.core.domain.common.repository_ref import RepositoryRef
from dev10x.core.domain.common.result import ErrorResult, SuccessResult, ok
from tests.fakers.process import completed as _completed

gh = pytest.importorskip("dev10x.coding.github", reason="dev10x not installed")
_gateway = pytest.importorskip("dev10x.core.github._gateway", reason="dev10x not installed")

# create_pr rejects a Job Story missing any JTBD marker (GH-945), so
# every create_pr test that expects the script to run passes this one.
_JOB_STORY = (
    "**When** a PR is opened, **the maintainer wants to** ship it, **so the crew can** move on."
)


@pytest.fixture
def mock_resolve_repo():
    with patch.object(
        _gateway,
        "_resolve_repo",
        new_callable=AsyncMock,
        return_value=ok(RepositoryRef(owner="owner", name="repo")),
    ) as mock:
        yield mock


@pytest.fixture
def no_prefix_registry():
    with patch.object(_gateway, "_milestone_prefix_registry", return_value=None) as mock:
        yield mock


def _thread_lookup_response(
    alias: str,
    db_id: int,
    thread_id: str,
) -> dict:
    """Build the new-style query response for _pr_comment_resolve (GH-329).

    The query fetches databaseId and reviewThreads on the parent PR,
    then matches the thread whose first comment has the same databaseId.
    """
    return {
        "data": {
            alias: {
                "databaseId": db_id,
                "pullRequest": {
                    "reviewThreads": {
                        "nodes": [
                            {
                                "id": thread_id,
                                "comments": {"nodes": [{"databaseId": db_id}]},
                            }
                        ]
                    }
                },
            }
        }
    }


class TestPrCommentsResolveSingle:
    @pytest.fixture
    def query_response(self) -> str:
        return json.dumps(_thread_lookup_response("n0", db_id=111, thread_id="PRRT_thread123"))

    @pytest.fixture
    def mutation_response(self) -> str:
        return json.dumps(
            {"data": {"r0": {"thread": {"id": "PRRT_thread123", "isResolved": True}}}}
        )

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolves_single_comment(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        query_response: str,
        mutation_response: str,
    ) -> None:
        mock_api.side_effect = [
            _completed(stdout=query_response),
            _completed(stdout=mutation_response),
        ]

        result = await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_comment123",
        )

        assert result.value["data"]["r0"]["thread"]["isResolved"] is True
        assert mock_api.call_count == 2

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_query_uses_database_id_lookup(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        query_response: str,
        mutation_response: str,
    ) -> None:
        """Query must use databaseId+reviewThreads, not pullRequestReviewThread (GH-329)."""
        mock_api.side_effect = [
            _completed(stdout=query_response),
            _completed(stdout=mutation_response),
        ]

        await gh.pr_comments(action="resolve", comment_id="PRRC_comment123")

        query_call = mock_api.call_args_list[0]
        query_str = query_call.kwargs["fields"]["query"]
        assert "databaseId" in query_str
        assert "reviewThreads" in query_str
        assert "pullRequestReviewThread" not in query_str

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_converts_int_comment_id_to_string(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        query_response: str,
        mutation_response: str,
    ) -> None:
        mock_api.side_effect = [
            _completed(stdout=query_response),
            _completed(stdout=mutation_response),
        ]

        await gh.pr_comments(action="resolve", comment_id=12345)

        query_call = mock_api.call_args_list[0]
        query_str = query_call.kwargs["fields"]["query"]
        assert '"12345"' in query_str

    @pytest.mark.asyncio
    async def test_returns_error_when_no_comment_id(
        self,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(action="resolve")

        assert isinstance(result, ErrorResult)
        assert "comment_id or comment_ids required" in result.error


class TestPrCommentsResolveBatch:
    @pytest.fixture
    def comment_ids(self) -> list[str]:
        return ["PRRC_aaa", "PRRC_bbb", "PRRC_ccc"]

    @pytest.fixture
    def batch_query_response(self) -> str:
        def _node(db_id: int, thread_id: str) -> dict:
            return {
                "databaseId": db_id,
                "pullRequest": {
                    "reviewThreads": {
                        "nodes": [
                            {
                                "id": thread_id,
                                "comments": {"nodes": [{"databaseId": db_id}]},
                            }
                        ]
                    }
                },
            }

        return json.dumps(
            {
                "data": {
                    "n0": _node(101, "PRRT_t1"),
                    "n1": _node(102, "PRRT_t2"),
                    "n2": _node(103, "PRRT_t3"),
                }
            }
        )

    @pytest.fixture
    def batch_mutation_response(self) -> str:
        return json.dumps(
            {
                "data": {
                    "r0": {"thread": {"id": "PRRT_t1", "isResolved": True}},
                    "r1": {"thread": {"id": "PRRT_t2", "isResolved": True}},
                    "r2": {"thread": {"id": "PRRT_t3", "isResolved": True}},
                }
            }
        )

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolves_multiple_comments_in_two_calls(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        comment_ids: list[str],
        batch_query_response: str,
        batch_mutation_response: str,
    ) -> None:
        mock_api.side_effect = [
            _completed(stdout=batch_query_response),
            _completed(stdout=batch_mutation_response),
        ]

        result = await gh.pr_comments(
            action="resolve",
            comment_ids=comment_ids,
        )

        assert mock_api.call_count == 2
        assert isinstance(result, SuccessResult)
        assert "r0" in result.value["data"]
        assert "r1" in result.value["data"]
        assert "r2" in result.value["data"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_batch_query_uses_aliased_nodes(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        comment_ids: list[str],
        batch_query_response: str,
        batch_mutation_response: str,
    ) -> None:
        mock_api.side_effect = [
            _completed(stdout=batch_query_response),
            _completed(stdout=batch_mutation_response),
        ]

        await gh.pr_comments(action="resolve", comment_ids=comment_ids)

        query_call = mock_api.call_args_list[0]
        query_str = query_call.kwargs["fields"]["query"]
        assert "n0:" in query_str
        assert "n1:" in query_str
        assert "n2:" in query_str

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_comment_ids_takes_precedence_over_comment_id(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(_thread_lookup_response("n0", db_id=99, thread_id="PRRT_t1"))
            ),
            _completed(
                stdout=json.dumps(
                    {"data": {"r0": {"thread": {"id": "PRRT_t1", "isResolved": True}}}}
                )
            ),
        ]

        await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_ignored",
            comment_ids=["PRRC_used"],
        )

        query_str = mock_api.call_args_list[0].kwargs["fields"]["query"]
        assert '"PRRC_used"' in query_str
        assert "PRRC_ignored" not in query_str


class TestPrCommentsResolveErrors:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_query_fails(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            returncode=1,
            stderr="GraphQL error",
        )

        result = await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_abc",
        )

        assert isinstance(result, ErrorResult)
        assert result.error == "GraphQL error"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_thread_not_found(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"data": {"n0": None}}),
        )

        result = await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_bad",
        )

        assert isinstance(result, ErrorResult)
        assert "Could not find thread" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_no_matching_thread(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        # databaseId 42 is returned, but reviewThreads has a different databaseId
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {
                        "n0": {
                            "databaseId": 42,
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "PRRT_other",
                                            "comments": {"nodes": [{"databaseId": 999}]},
                                        }
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
        )

        result = await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_bad",
        )

        assert isinstance(result, ErrorResult)
        assert "Could not find thread" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_partial_failure_includes_warnings(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(
                    {
                        "data": {
                            "n0": {
                                "databaseId": 55,
                                "pullRequest": {
                                    "reviewThreads": {
                                        "nodes": [
                                            {
                                                "id": "PRRT_good",
                                                "comments": {"nodes": [{"databaseId": 55}]},
                                            }
                                        ]
                                    }
                                },
                            },
                            "n1": None,
                        }
                    }
                )
            ),
            _completed(
                stdout=json.dumps(
                    {"data": {"r0": {"thread": {"id": "PRRT_good", "isResolved": True}}}}
                )
            ),
        ]

        result = await gh.pr_comments(
            action="resolve",
            comment_ids=["PRRC_good", "PRRC_bad"],
        )

        assert result.value["data"]["r0"]["thread"]["isResolved"] is True
        assert "warnings" in result.value
        assert any("PRRC_bad" in w for w in result.value["warnings"])

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_mutation_error_returns_error(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(_thread_lookup_response("n0", db_id=77, thread_id="PRRT_t1"))
            ),
            _completed(returncode=1, stderr="Mutation failed"),
        ]

        result = await gh.pr_comments(
            action="resolve",
            comment_id="PRRC_abc",
        )

        assert isinstance(result, ErrorResult)
        assert result.error == "Mutation failed"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_rejected_query_reports_the_graphql_error(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"errors": [{"message": "Field 'nodeX' doesn't exist"}]})
        )

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_abc")

        assert isinstance(result, ErrorResult)
        assert result.error == "GitHub GraphQL error: Field 'nodeX' doesn't exist"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_null_pull_request_reads_as_thread_not_found(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"data": {"n0": {"databaseId": 7, "pullRequest": None}}})
        )

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_abc")

        assert isinstance(result, ErrorResult)
        assert "Could not find thread for comment PRRC_abc" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unknown_node_alongside_a_known_one_is_a_warning(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        lookup = _thread_lookup_response("n0", db_id=55, thread_id="PRRT_good")
        lookup["data"]["n1"] = None
        lookup["errors"] = [{"type": "NOT_FOUND", "message": "Could not resolve to a node"}]
        mock_api.side_effect = [
            _completed(stdout=json.dumps(lookup)),
            _completed(
                stdout=json.dumps(
                    {"data": {"r0": {"thread": {"id": "PRRT_good", "isResolved": True}}}}
                )
            ),
        ]

        result = await gh.pr_comments(action="resolve", comment_ids=["PRRC_good", "123"])

        assert isinstance(result, SuccessResult)
        assert result.value["data"]["r0"]["thread"]["isResolved"] is True
        assert result.value["warnings"] == [
            "Could not find thread for comment 123. The resolve action requires a GraphQL "
            "node_id, not a REST integer ID. Use the node_id field from a comment response."
        ]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_forbidden_node_lookup_reports_the_graphql_error(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {"n0": None},
                    "errors": [{"type": "FORBIDDEN", "message": "Resource protected by SAML"}],
                }
            )
        )

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_abc")

        assert isinstance(result, ErrorResult)
        assert result.error == "GitHub GraphQL error: Resource protected by SAML"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_mutation_graphql_error_is_an_error(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(_thread_lookup_response("n0", db_id=77, thread_id="PRRT_t1"))
            ),
            _completed(stdout=json.dumps({"errors": [{"message": "Resource not accessible"}]})),
        ]

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_abc")

        assert isinstance(result, ErrorResult)
        assert result.error == "GitHub GraphQL error: Resource not accessible"


class TestResolveReviewThreadDirect:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolves_by_thread_ids(
        self,
        mock_api: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"data": {"r0": {"thread": {"id": "PRRT_t1", "isResolved": True}}}}),
        )

        result = await gh.resolve_review_thread(thread_ids=["PRRT_t1"])

        assert isinstance(result, SuccessResult)
        assert result.value["data"]["r0"]["thread"]["isResolved"] is True
        assert mock_api.call_count == 1

    @pytest.mark.asyncio
    async def test_rejects_invalid_thread_ids(self) -> None:
        result = await gh.resolve_review_thread(thread_ids=["INVALID_123"])

        assert isinstance(result, ErrorResult)
        assert "must start with PRRT_" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolves_by_comment_ids(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(_thread_lookup_response("n0", db_id=88, thread_id="PRRT_t1"))
            ),
            _completed(
                stdout=json.dumps(
                    {"data": {"r0": {"thread": {"id": "PRRT_t1", "isResolved": True}}}}
                )
            ),
        ]

        result = await gh.resolve_review_thread(comment_ids=["PRRC_abc"])

        assert isinstance(result, SuccessResult)
        assert mock_api.call_count == 2

    @pytest.mark.asyncio
    async def test_returns_error_when_no_ids(self) -> None:
        result = await gh.resolve_review_thread()

        assert isinstance(result, ErrorResult)
        assert "thread_ids" in result.error


_RESOLVED_T1 = {"thread": {"id": "PRRT_t1", "isResolved": True}}


class TestResolveReviewThreadPartialBatch:
    """GH-1913: a batch where some aliases failed reports which resolved."""

    @pytest.fixture
    def mock_api(self) -> Iterator[AsyncMock]:
        with patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock) as api:
            yield api

    @pytest.mark.asyncio
    async def test_full_success_lists_the_resolved_threads(self, mock_api: AsyncMock) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"data": {"r0": _RESOLVED_T1}}))

        result = await gh.resolve_review_thread(thread_ids=["PRRT_t1"])

        assert result == SuccessResult(
            value={"data": {"r0": _RESOLVED_T1}, "resolved": ["PRRT_t1"]}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "warning"),
        [
            (
                {"message": "Could not resolve to a node", "path": ["r1"]},
                "Could not resolve PRRT_t2: Could not resolve to a node",
            ),
            ({"message": "boom"}, "GitHub GraphQL error: boom"),
            ({"message": "boom", "path": ["r9"]}, "GitHub GraphQL error: boom"),
            ({"message": "boom", "path": ["data"]}, "GitHub GraphQL error: boom"),
            ("bare string", "GitHub GraphQL error: bare string"),
        ],
        ids=["aliased", "no-path", "unknown-alias", "non-alias-path", "non-dict"],
    )
    async def test_partial_batch_reports_resolved_and_failed(
        self,
        mock_api: AsyncMock,
        error: Any,
        warning: str,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"data": {"r0": _RESOLVED_T1, "r1": None}, "errors": [error]})
        )

        result = await gh.resolve_review_thread(thread_ids=["PRRT_t1", "PRRT_t2"])

        assert result == SuccessResult(
            value={
                "data": {"r0": _RESOLVED_T1, "r1": None},
                "resolved": ["PRRT_t1"],
                "failed": ["PRRT_t2"],
                "warnings": [warning],
            }
        )

    @pytest.mark.asyncio
    async def test_batch_where_nothing_resolved_is_an_error(self, mock_api: AsyncMock) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {"r0": None, "r1": None},
                    "errors": [{"message": "Forbidden", "path": ["r0"]}],
                }
            )
        )

        result = await gh.resolve_review_thread(thread_ids=["PRRT_t1", "PRRT_t2"])

        assert result == ErrorResult(error="GitHub GraphQL error: Forbidden")

    @pytest.mark.asyncio
    async def test_comment_lookup_warnings_join_the_partial_batch_warnings(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        lookup = _thread_lookup_response("n0", db_id=7, thread_id="PRRT_t1")
        lookup["data"]["n1"] = _thread_lookup_response("n1", db_id=8, thread_id="PRRT_t2")["data"][
            "n1"
        ]
        mock_api.side_effect = [
            _completed(stdout=json.dumps(lookup)),
            _completed(
                stdout=json.dumps(
                    {
                        "data": {"r0": _RESOLVED_T1, "r1": None},
                        "errors": [{"message": "Forbidden", "path": ["r1"]}],
                    }
                )
            ),
        ]

        result = await gh.resolve_review_thread(comment_ids=["PRRC_a", "PRRC_b", "PRRC_c"])

        assert isinstance(result, SuccessResult)
        assert result.value["resolved"] == ["PRRT_t1"]
        assert result.value["failed"] == ["PRRT_t2"]
        assert result.value["warnings"][0] == "Could not resolve PRRT_t2: Forbidden"
        assert "PRRC_c" in result.value["warnings"][1]


class TestPrCommentListFilters:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_filters_by_review_id(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                [
                    {"id": 1, "pull_request_review_id": 100},
                    {"id": 2, "pull_request_review_id": 200},
                    {"id": 3, "pull_request_review_id": 100},
                ]
            ),
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            review_id=100,
        )

        assert isinstance(result, SuccessResult)
        # ADR-0009: list payloads are wrapped under "value" to satisfy the
        # Mapping contract; the {"value": [...]} wire shape is unchanged.
        assert {c["id"] for c in result.value["value"]} == {1, 3}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_all_when_no_review_id(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                [
                    {"id": 1, "pull_request_review_id": 100},
                    {"id": 2, "pull_request_review_id": 200},
                ]
            ),
        )

        result = await gh.pr_comments(action="list", pr_number=42)

        assert isinstance(result, SuccessResult)
        assert len(result.value["value"]) == 2

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_non_json_output_passes_through_as_dict(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        # When gh returns non-JSON, _parse_gh_api_result yields a
        # {"raw_output": ...} dict; _pr_comment_list passes that dict
        # through unwrapped (ADR-0009 Mapping contract already met).
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.pr_comments(action="list", pr_number=42)

        assert isinstance(result, SuccessResult)
        assert result.value == {"raw_output": "not json"}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unresolved_only_uses_graphql(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "PRRT_1",
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "databaseId": 11,
                                                        "body": "open",
                                                        "path": "a.py",
                                                        "line": 1,
                                                        "author": {"login": "alice"},
                                                        "pullRequestReview": {"databaseId": 100},
                                                    }
                                                ]
                                            },
                                        },
                                        {
                                            "id": "PRRT_2",
                                            "isResolved": True,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "databaseId": 22,
                                                        "body": "closed",
                                                        "path": "b.py",
                                                        "line": 2,
                                                        "author": {"login": "bob"},
                                                        "pullRequestReview": {"databaseId": 200},
                                                    }
                                                ]
                                            },
                                        },
                                    ]
                                }
                            }
                        }
                    }
                }
            ),
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert isinstance(result, SuccessResult)
        assert result.value["count"] == 1
        assert result.value["unresolved_threads"][0]["thread_id"] == "PRRT_1"
        assert result.value["unresolved_threads"][0]["databaseId"] == 11
        # GH-858 F1: a human login (alice) classifies as human so the
        # merge gate keeps the supervisor in the loop for this thread.
        assert result.value["unresolved_threads"][0]["author_type"] == "human"
        # Verify the GraphQL endpoint was called, not the REST list
        assert mock_api.call_args.args[0] == "graphql"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unresolved_thread_bot_author_classified(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        # GH-858 F1: a bot-authored unresolved thread carries
        # author_type="bot" so the merge check can auto-delegate to
        # gh-pr-respond under AFK instead of prompting the supervisor.
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "PRRT_9",
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "databaseId": 99,
                                                        "body": "REQUIRED: fix",
                                                        "path": "a.py",
                                                        "line": 3,
                                                        "author": {"login": "claude"},
                                                        "pullRequestReview": {"databaseId": 1},
                                                    }
                                                ]
                                            },
                                        }
                                    ]
                                }
                            }
                        }
                    }
                }
            ),
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert isinstance(result, SuccessResult)
        assert result.value["unresolved_threads"][0]["author_type"] == "bot"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "repository",
        [{"pullRequest": None}, {}, None],
        ids=["null-pull-request", "missing-pull-request", "null-repository"],
    )
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unknown_pr_is_an_error_not_zero_threads(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        repository: dict | None,
    ) -> None:
        # GH-1857: an unknown PR must not read as "no unresolved threads".
        mock_api.return_value = _completed(stdout=json.dumps({"data": {"repository": repository}}))

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert isinstance(result, ErrorResult)
        assert "PR #42 not found" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_null_thread_list_reads_as_zero_threads(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": None}}}})
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert result.value == {"unresolved_threads": [], "count": 0}


class TestIsBotLogin:
    """GH-858 F1: the shared review-bot login classifier, kept in sync
    with top-level-comments.jq's is_bot login branch."""

    @pytest.mark.parametrize(
        "login",
        ["claude", "github-actions[bot]", "coderabbitai", "sourcery-ai", "openai-bot"],
    )
    def test_known_bot_logins(self, login: str) -> None:
        assert gh.is_bot_login(login) is True

    @pytest.mark.parametrize("login", ["alice", "bob-dev", "", None])
    def test_human_and_missing_logins(self, login: str | None) -> None:
        assert gh.is_bot_login(login) is False


class TestIsBotAuthor:
    """GH-1857: the GraphQL account type outranks the login regex."""

    @pytest.mark.parametrize(
        ("author", "expected"),
        [
            ({"__typename": "Bot", "login": "renovate"}, True),
            ({"__typename": "User", "login": "claude-fan"}, False),
            ({"__typename": "User", "login": "alice"}, False),
            ({"login": "claude"}, True),
            ({"login": "alice"}, False),
            (None, False),
        ],
        ids=[
            "bot-type-without-known-login",
            "human-with-bot-like-login",
            "human",
            "no-type-falls-back-to-login",
            "no-type-human-login",
            "no-author",
        ],
    )
    def test_classifies(self, author: dict | None, expected: bool) -> None:
        assert gh.is_bot_author(author) is expected


class TestMinimizeComments:
    @pytest.fixture
    def batch_response(self) -> str:
        return json.dumps(
            {
                "data": {
                    "m0": {
                        "minimizedComment": {
                            "isMinimized": True,
                            "minimizedReason": "OUTDATED",
                        }
                    },
                    "m1": {
                        "minimizedComment": {
                            "isMinimized": True,
                            "minimizedReason": "OUTDATED",
                        }
                    },
                }
            }
        )

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_batches_into_single_request(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        batch_response: str,
    ) -> None:
        mock_api.return_value = _completed(stdout=batch_response)

        result = await gh.minimize_comments(
            node_ids=["PRRC_a", "PRRC_b"],
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_count == 1
        query = mock_api.call_args.kwargs["fields"]["query"]
        assert "m0: minimizeComment" in query
        assert "m1: minimizeComment" in query
        assert "classifier: OUTDATED" in query

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_accepts_alternate_classifier(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        batch_response: str,
    ) -> None:
        mock_api.return_value = _completed(stdout=batch_response)

        result = await gh.minimize_comments(
            node_ids=["PRRC_a"],
            classifier="RESOLVED",
        )

        assert isinstance(result, SuccessResult)
        query = mock_api.call_args.kwargs["fields"]["query"]
        assert "classifier: RESOLVED" in query

    @pytest.mark.asyncio
    async def test_rejects_empty_node_ids(self) -> None:
        result = await gh.minimize_comments(node_ids=[])

        assert isinstance(result, ErrorResult)
        assert "node_ids required" in result.error

    @pytest.mark.asyncio
    async def test_rejects_invalid_classifier(self) -> None:
        result = await gh.minimize_comments(
            node_ids=["PRRC_a"],
            classifier="INVALID",
        )

        assert isinstance(result, ErrorResult)
        assert "Invalid classifier" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="Forbidden")

        result = await gh.minimize_comments(node_ids=["PRRC_a"])

        assert isinstance(result, ErrorResult)
        assert "Forbidden" in result.error


class TestResolveRepo:
    @pytest.mark.asyncio
    async def test_returns_repository_ref(self) -> None:
        with patch.object(
            _gateway, "_detect_repo", new_callable=AsyncMock, return_value="owner/repo"
        ):
            result = await gh._resolve_repo(None)

        assert isinstance(result, SuccessResult)
        assert result.value.owner == "owner"
        assert result.value.name == "repo"


class TestPrCommentReply:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_posts_reply(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"id": 999, "body": "reply text"}),
        )

        result = await gh.pr_comment_reply(
            pr_number=42,
            comment_id=123,
            body="reply text",
        )

        assert isinstance(result, SuccessResult)
        mock_api.assert_called_once()
        call_kwargs = mock_api.call_args.kwargs
        assert call_kwargs["method"] == "POST"
        assert call_kwargs["fields"]["body"] == "reply text"
        assert call_kwargs["fields"]["in_reply_to"] == 123
        assert call_kwargs["as_bot"] is True
        assert call_kwargs["repo"] == "owner/repo"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            returncode=1,
            stderr="Not Found",
        )

        result = await gh.pr_comment_reply(
            pr_number=42,
            comment_id=123,
            body="text",
        )

        assert isinstance(result, ErrorResult)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_coerces_numeric_string_comment_id_to_int(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"id": 1}))

        result = await gh.pr_comment_reply(
            pr_number=42,
            comment_id="3130499018",  # type: ignore[arg-type]
            body="text",
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_args.kwargs["fields"]["in_reply_to"] == 3130499018

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_rejects_non_numeric_comment_id(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comment_reply(
            pr_number=42,
            comment_id="PRRC_abc",  # type: ignore[arg-type]
            body="text",
        )

        assert isinstance(result, ErrorResult)
        assert "must be an integer" in result.error
        assert mock_api.call_count == 0


class TestPrIssueComment:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_posts_top_level_comment(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"id": 4468, "body": "bundle reply"}),
        )

        result = await gh.pr_issue_comment(
            pr_number=203,
            body="bundle reply",
        )

        assert isinstance(result, SuccessResult)
        endpoint = mock_api.call_args.args[0]
        assert endpoint == "repos/owner/repo/issues/203/comments"
        call_kwargs = mock_api.call_args.kwargs
        assert call_kwargs["method"] == "POST"
        assert call_kwargs["fields"] == {"body": "bundle reply"}
        assert "in_reply_to" not in call_kwargs["fields"]
        assert call_kwargs["as_bot"] is True
        assert call_kwargs["repo"] == "owner/repo"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            returncode=1,
            stderr="Not Found",
        )

        result = await gh.pr_issue_comment(
            pr_number=203,
            body="body",
        )

        assert isinstance(result, ErrorResult)


class TestPrCommentsActionReply:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_coerces_numeric_string_to_int(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"id": 1}))

        result = await gh.pr_comments(
            action="reply",
            pr_number=42,
            comment_id="3130499018",
            body="text",
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_args.kwargs["fields"]["in_reply_to"] == 3130499018
        assert mock_api.call_args.kwargs["as_bot"] is True
        assert mock_api.call_args.kwargs["repo"] == "owner/repo"

    @pytest.mark.asyncio
    async def test_rejects_non_numeric_comment_id(
        self,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(
            action="reply",
            pr_number=42,
            comment_id="PRRC_abc",
            body="text",
        )

        assert isinstance(result, ErrorResult)
        assert "must be an integer" in result.error


class TestPrCommentsActionEdit:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_patches_comment_body(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"id": 3130499018, "body": "refreshed"}),
        )

        result = await gh.pr_comments(
            action="edit",
            comment_id=3130499018,
            body="refreshed",
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_args.args[0] == ("repos/owner/repo/pulls/comments/3130499018")
        assert mock_api.call_args.kwargs["method"] == "PATCH"
        assert mock_api.call_args.kwargs["fields"] == {"body": "refreshed"}
        assert mock_api.call_args.kwargs["as_bot"] is True

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_coerces_numeric_string_to_int(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"id": 1}))

        result = await gh.pr_comments(
            action="edit",
            comment_id="3130499018",
            body="refreshed",
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_args.args[0] == ("repos/owner/repo/pulls/comments/3130499018")

    @pytest.mark.asyncio
    async def test_rejects_non_numeric_comment_id(
        self,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(
            action="edit",
            comment_id="PRRC_abc",
            body="refreshed",
        )

        assert isinstance(result, ErrorResult)
        assert "must be an integer" in result.error

    @pytest.mark.asyncio
    async def test_requires_comment_id_and_body(
        self,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(action="edit")

        assert isinstance(result, ErrorResult)
        assert "comment_id and body required" in result.error


class TestGhApiFieldSerialisation:
    """GH-1191: a list field must reach gh as a JSON array, not `key[]=`.

    The existing request_review tests mock ``_gh_api_raw`` itself, so
    they assert the fields dict and never see how it is serialised —
    which is how `-f 'reviewers[]=alice'` shipped. These tests patch one
    level lower, at ``async_run``, and assert on the actual argv/stdin.
    """

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_list_field_is_sent_as_a_json_body(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api_raw(
            "repos/o/r/pulls/1/requested_reviewers",
            method="POST",
            fields={"reviewers": ["alice", "bob"]},
        )

        argv = mock_run.call_args.kwargs["args"]
        assert "--input" in argv
        assert argv[argv.index("--input") + 1] == "-"
        assert json.loads(mock_run.call_args.kwargs["input_text"]) == {
            "reviewers": ["alice", "bob"]
        }

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_list_field_never_uses_bracket_flag_syntax(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api_raw(
            "repos/o/r/pulls/1/requested_reviewers",
            method="POST",
            fields={"reviewers": ["alice"]},
        )

        argv = mock_run.call_args.kwargs["args"]
        assert not any("[]" in arg for arg in argv)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_scalar_fields_still_use_flags_and_no_stdin(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api_raw("repos/o/r/issues/1", method="PATCH", fields={"title": "hi"})

        argv = mock_run.call_args.kwargs["args"]
        assert "-f" in argv
        assert "title=hi" in argv
        assert "--input" not in argv
        assert mock_run.call_args.kwargs["input_text"] is None

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_mixed_payload_sends_every_field_in_the_body(self, mock_run: AsyncMock) -> None:
        # With `--input`, gh moves field flags to the query string, so a
        # mixed payload must not be split across the two mechanisms.
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api_raw(
            "repos/o/r/pulls/1/requested_reviewers",
            method="POST",
            fields={"reviewers": ["alice"], "note": "please", "count": 2},
        )

        argv = mock_run.call_args.kwargs["args"]
        assert "-f" not in argv
        assert "-F" not in argv
        assert json.loads(mock_run.call_args.kwargs["input_text"]) == {
            "reviewers": ["alice"],
            "note": "please",
            "count": 2,
        }


class TestRequestReview:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_requests_user_reviewers(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"requested_reviewers": [{"login": "alice"}]}),
        )

        result = await gh.request_review(
            pr_number=42,
            reviewers=["alice"],
        )

        assert isinstance(result, SuccessResult)
        fields = mock_api.call_args.kwargs["fields"]
        assert fields["reviewers"] == ["alice"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_requests_team_reviewers(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"requested_teams": [{"slug": "backend"}]}),
        )

        result = await gh.request_review(
            pr_number=42,
            reviewers=["org/backend"],
            team=True,
        )

        assert isinstance(result, SuccessResult)
        fields = mock_api.call_args.kwargs["fields"]
        assert fields["team_reviewers"] == ["backend"]


class TestPrCommentsStrategyDispatch:
    @pytest.mark.asyncio
    async def test_unknown_action_returns_error(
        self,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(action="invalid")

        assert isinstance(result, ErrorResult)
        assert "Unknown action" in result.error
        assert "get, list, reply, edit, resolve" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_get_action_requires_comment_id(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(action="get")

        assert isinstance(result, ErrorResult)
        assert "comment_id required" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_list_action_requires_pr_number(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.pr_comments(action="list")

        assert isinstance(result, ErrorResult)
        assert "pr_number required" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_get_action_fetches_comment(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"id": 42, "body": "comment"}),
        )

        result = await gh.pr_comments(action="get", comment_id=42)

        assert isinstance(result, SuccessResult)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_list_action_fetches_comments(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps([{"id": 1}, {"id": 2}]),
        )

        result = await gh.pr_comments(action="list", pr_number=10)

        assert isinstance(result, SuccessResult)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_reply_action_posts_comment(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"id": 99, "body": "thanks"}),
        )

        result = await gh.pr_comments(
            action="reply",
            pr_number=10,
            comment_id=5,
            body="thanks",
        )

        assert isinstance(result, SuccessResult)

    @pytest.mark.asyncio
    async def test_explicit_repo_param(self) -> None:
        result = await gh._resolve_repo("my-org/my-repo")

        assert isinstance(result, SuccessResult)
        assert result.value == RepositoryRef(owner="my-org", name="my-repo")

    @pytest.mark.asyncio
    async def test_returns_error_when_no_repo(self) -> None:
        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh._resolve_repo(None)

        assert isinstance(result, ErrorResult)
        assert "repository" in result.error.lower()

    @pytest.mark.asyncio
    async def test_returns_error_for_invalid_format(self) -> None:
        result = await gh._resolve_repo("invalid-repo-no-slash")

        assert isinstance(result, ErrorResult)
        assert "Invalid repository reference" in result.error


class TestMilestoneClose:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_closes_milestone(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.milestone_close(number=38)

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 38,
            "state": "closed",
            "url": "https://github.com/owner/repo/milestone/38",
        }
        call = mock_api.call_args
        assert call.args[0] == "repos/owner/repo/milestones/38"
        assert call.kwargs["method"] == "PATCH"
        assert call.kwargs["fields"] == {"state": "closed"}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_repo_unresolved(
        self,
        mock_api: AsyncMock,
    ) -> None:
        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh.milestone_close(number=1)

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 403")

        result = await gh.milestone_close(number=5)

        assert isinstance(result, ErrorResult)
        assert "403" in result.error


@pytest.mark.usefixtures("no_prefix_registry")
class TestMilestoneCreate:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_creates_milestone(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"number": 7, "title": "M3: Cleanup"})
        )

        result = await gh.milestone_create(title="M3: Cleanup", description="desc")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 7,
            "title": "M3: Cleanup",
            "url": "https://github.com/owner/repo/milestone/7",
        }
        call = mock_api.call_args
        assert call.args[0] == "repos/owner/repo/milestones"
        assert call.kwargs["method"] == "POST"
        assert call.kwargs["fields"]["title"] == "M3: Cleanup"
        assert call.kwargs["fields"]["description"] == "desc"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 422: duplicate")

        result = await gh.milestone_create(title="M1")

        assert isinstance(result, ErrorResult)
        assert "422" in result.error


class TestMilestonePrefixGuard:
    """GH-1690: an unregistered `<INIT>` prefix is refused before the API call."""

    @pytest.fixture
    def registry(self):
        with patch.object(
            _gateway, "_milestone_prefix_registry", return_value=frozenset({"ARCH", "DX"})
        ):
            yield

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("registry")
    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("NOPE: Something", "| `NOPE` | <initiative> | active |"),
            ("Untitled outcome", "does not start with an initiative prefix"),
        ],
        ids=["unregistered", "no-prefix"],
    )
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_refuses_before_calling_the_api(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        title: str,
        expected: str,
    ) -> None:
        result = await gh.milestone_create(title=title)

        assert isinstance(result, ErrorResult)
        assert expected in result.error
        mock_api.assert_not_called()

    @pytest.fixture
    def checkout_is_owner_repo(self):
        refs = {
            None: RepositoryRef(owner="owner", name="repo"),
            "owner/repo": RepositoryRef(owner="owner", name="repo"),
            "other/repo": RepositoryRef(owner="other", name="repo"),
        }

        async def resolve(repo: str | None) -> object:
            return ok(refs[repo])

        with patch.object(_gateway, "_resolve_repo", side_effect=resolve):
            yield

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("registry", "checkout_is_owner_repo")
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_explicit_repo_matching_the_checkout_is_guarded(
        self,
        mock_api: AsyncMock,
    ) -> None:
        result = await gh.milestone_create(title="NOPE: Something", repo="owner/repo")

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("registry", "checkout_is_owner_repo")
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_another_repo_is_not_held_to_this_checkouts_registry(
        self,
        mock_api: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"number": 3, "title": "NOPE: X"}))

        result = await gh.milestone_create(title="NOPE: X", repo="other/repo")

        assert isinstance(result, SuccessResult)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("registry")
    @pytest.mark.parametrize("title", ["DX: Green CI", "ARCH-M6: Make the gates real"])
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_registered_prefix_reaches_the_api(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
        title: str,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps({"number": 9, "title": title}))

        result = await gh.milestone_create(title=title)

        assert isinstance(result, SuccessResult)


class TestMilestoneReopen:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_reopens_milestone(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.milestone_reopen(number=38)

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 38,
            "state": "open",
            "url": "https://github.com/owner/repo/milestone/38",
        }
        call = mock_api.call_args
        assert call.args[0] == "repos/owner/repo/milestones/38"
        assert call.kwargs["method"] == "PATCH"
        assert call.kwargs["fields"] == {"state": "open"}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_repo_unresolved(
        self,
        mock_api: AsyncMock,
    ) -> None:
        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh.milestone_reopen(number=1)

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 403")

        result = await gh.milestone_reopen(number=5)

        assert isinstance(result, ErrorResult)
        assert "403" in result.error


class TestMilestoneEdit:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_edits_title_and_description(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"number": 5, "title": "New Title", "state": "open"})
        )

        result = await gh.milestone_edit(number=5, title="New Title", description="New desc")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 5,
            "title": "New Title",
            "state": "open",
            "url": "https://github.com/owner/repo/milestone/5",
        }
        call = mock_api.call_args
        assert call.args[0] == "repos/owner/repo/milestones/5"
        assert call.kwargs["method"] == "PATCH"
        assert call.kwargs["fields"] == {"title": "New Title", "description": "New desc"}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_edits_state_and_due_on(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps({"number": 9, "title": "M9", "state": "closed"})
        )

        result = await gh.milestone_edit(number=9, state="closed", due_on="2026-12-31T00:00:00Z")

        assert isinstance(result, SuccessResult)
        assert result.value["state"] == "closed"
        call = mock_api.call_args
        assert call.kwargs["fields"] == {
            "state": "closed",
            "due_on": "2026-12-31T00:00:00Z",
        }

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_rejects_invalid_state(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.milestone_edit(number=5, state="frozen")

        assert isinstance(result, ErrorResult)
        assert "open" in result.error and "closed" in result.error
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_requires_at_least_one_field(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        result = await gh.milestone_edit(number=5)

        assert isinstance(result, ErrorResult)
        assert "at least one field" in result.error
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_repo_unresolved(
        self,
        mock_api: AsyncMock,
    ) -> None:
        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh.milestone_edit(number=1, title="x")

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 404")

        result = await gh.milestone_edit(number=5, title="x")

        assert isinstance(result, ErrorResult)
        assert "404" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.milestone_edit(number=5, title="x")

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error


class TestMilestoneList:
    """GH-1319: the general-purpose counterpart to triage_roster's read."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_milestones(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(
            stdout=json.dumps(
                [
                    {
                        "number": 57,
                        "title": "DX-M1",
                        "state": "open",
                        "description": "Session UX",
                    },
                    {"number": 54, "title": "PLAT-M1", "state": "open", "description": None},
                ]
            )
        )

        result = await gh.milestone_list()

        assert isinstance(result, SuccessResult)
        assert result.value["milestones"] == [
            {"number": 57, "title": "DX-M1", "state": "open", "description": "Session UX"},
            {"number": 54, "title": "PLAT-M1", "state": "open", "description": ""},
        ]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_empty_roster_returns_empty_list(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="[]")

        result = await gh.milestone_list()

        assert isinstance(result, SuccessResult)
        assert result.value["milestones"] == []

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_defaults_to_open_state(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="[]")

        await gh.milestone_list()

        args = mock_run.call_args.kwargs["args"]
        assert any("state=open" in arg for arg in args)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_explicit_repo_and_state_scope_the_query(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="[]")

        await gh.milestone_list(repo="owner/name", state="closed")

        args = mock_run.call_args.kwargs["args"]
        assert any("repos/owner/name/milestones" in arg for arg in args)
        assert any("state=closed" in arg for arg in args)

    @pytest.mark.asyncio
    async def test_rejects_invalid_state(self) -> None:
        result = await gh.milestone_list(state="frozen")

        assert isinstance(result, ErrorResult)
        assert "frozen" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="rate limit")

        result = await gh.milestone_list()

        assert isinstance(result, ErrorResult)
        assert "rate limit" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_guards_malformed_json(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="not json")

        result = await gh.milestone_list()

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error


class TestIssueEdit:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_edits_title(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/owner/repo/issues/42")

        result = await gh.issue_edit(number=42, title="New title", repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value["number"] == 42
        assert result.value["url"] == "https://github.com/owner/repo/issues/42"
        args_called = mock_run.call_args.kwargs["args"]
        assert args_called[:5] == ["gh", "issue", "edit", "42", "--title"]
        assert "New title" in args_called

    @pytest.mark.asyncio
    async def test_requires_at_least_one_field(self) -> None:
        result = await gh.issue_edit(number=1)
        assert isinstance(result, ErrorResult)
        assert "at least one of" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="not found")

        result = await gh.issue_edit(number=99, title="x")

        assert isinstance(result, ErrorResult)
        assert "not found" in result.error


class TestIssueComment:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_posts_comment(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(
            stdout="https://github.com/owner/repo/issues/1#issuecomment-99"
        )

        result = await gh.issue_comment(number=1, body="thanks!", repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value["url"].endswith("issuecomment-99")
        args_called = mock_run.call_args.kwargs["args"]
        assert args_called[:4] == ["gh", "issue", "comment", "1"]
        assert "--body-file" in args_called

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="auth required")

        result = await gh.issue_comment(number=1, body="hi")

        assert isinstance(result, ErrorResult)


class TestIssueCommentEdit:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_edits_comment(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(
            stdout=json.dumps(
                {
                    "id": 99,
                    "body": "updated body",
                    "html_url": "https://github.com/owner/repo/issues/1#issuecomment-99",
                }
            )
        )

        result = await gh.issue_comment_edit(
            comment_id=99,
            body="updated body",
            repo="owner/repo",
        )

        assert isinstance(result, SuccessResult)
        assert result.value["id"] == 99
        assert result.value["body"] == "updated body"
        assert result.value["html_url"].endswith("issuecomment-99")
        args_called = mock_run.call_args.kwargs["args"]
        assert args_called[:5] == ["gh", "api", "-X", "PATCH", "-F"]
        assert args_called[-1] == "/repos/owner/repo/issues/comments/99"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_when_repo_missing(
        self,
        mock_run: AsyncMock,
    ) -> None:
        with patch.object(
            _gateway,
            "_resolve_repo",
            new_callable=AsyncMock,
            return_value=ErrorResult(error="no repo"),
        ):
            result = await gh.issue_comment_edit(comment_id=99, body="x")

        assert isinstance(result, ErrorResult)
        assert "no repo" in result.error
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="404 Not Found")

        result = await gh.issue_comment_edit(comment_id=99, body="x", repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "Not Found" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_invalid_json(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="not json")

        result = await gh.issue_comment_edit(comment_id=99, body="x", repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error


class TestIssueCommentDelete:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_deletes_comment(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.issue_comment_delete(comment_id=99, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value == {"deleted": True, "comment_id": 99}
        args_called = mock_run.call_args.kwargs["args"]
        assert args_called == [
            "gh",
            "api",
            "-X",
            "DELETE",
            "/repos/owner/repo/issues/comments/99",
        ]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_when_repo_missing(
        self,
        mock_run: AsyncMock,
    ) -> None:
        with patch.object(
            _gateway,
            "_resolve_repo",
            new_callable=AsyncMock,
            return_value=ErrorResult(error="no repo"),
        ):
            result = await gh.issue_comment_delete(comment_id=99)

        assert isinstance(result, ErrorResult)
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="403 Forbidden")

        result = await gh.issue_comment_delete(comment_id=99, repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "Forbidden" in result.error


class TestIssueList:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_lists_issues(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(
            stdout=json.dumps(
                [
                    {
                        "number": 1,
                        "title": "Bug",
                        "labels": [],
                        "milestone": None,
                        "state": "OPEN",
                        "url": "u",
                    },
                ]
            )
        )

        result = await gh.issue_list(state="open", limit=5)

        assert isinstance(result, SuccessResult)
        assert len(result.value["issues"]) == 1
        assert result.value["issues"][0]["number"] == 1
        args_called = mock_run.call_args.kwargs["args"]
        assert "--state" in args_called
        assert "--limit" in args_called
        assert "--json" in args_called

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_filters_by_milestone_and_labels(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="[]")

        await gh.issue_list(milestone="M3", labels=["bug", "regression"])

        args_called = mock_run.call_args.kwargs["args"]
        assert "--milestone" in args_called
        assert args_called.count("--label") == 2
        assert "bug" in args_called and "regression" in args_called

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="rate limit")

        result = await gh.issue_list()

        assert isinstance(result, ErrorResult)


class TestTriageRoster:
    """GH-1102: filing cannot propose a taxonomy it cannot read."""

    @staticmethod
    def _roster_responses() -> list[subprocess.CompletedProcess[str]]:
        milestones = json.dumps(
            [
                {"number": 57, "title": "DX-M1", "description": "Session UX"},
                {"number": 54, "title": "PLAT-M1", "description": None},
            ]
        )
        labels = json.dumps(
            [
                {"name": "skill:fanout", "description": "Findings about fanout"},
                {"name": "silent-failure", "description": None},
            ]
        )
        return [_completed(stdout=milestones), _completed(stdout=labels)]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_open_milestones_and_labels(self, mock_run: AsyncMock) -> None:
        mock_run.side_effect = self._roster_responses()

        result = await gh.triage_roster()

        assert isinstance(result, SuccessResult)
        assert result.value["milestones"][0] == {
            "number": 57,
            "title": "DX-M1",
            "description": "Session UX",
        }
        assert result.value["labels"][0]["name"] == "skill:fanout"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_null_descriptions_become_empty_strings(self, mock_run: AsyncMock) -> None:
        # GitHub returns null, not "", for an unset description; a caller
        # matching a ticket's theme against descriptions should not have to
        # None-guard every entry.
        mock_run.side_effect = self._roster_responses()

        result = await gh.triage_roster()

        assert isinstance(result, SuccessResult)
        assert result.value["milestones"][1]["description"] == ""
        assert result.value["labels"][1]["description"] == ""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_requests_only_open_milestones(self, mock_run: AsyncMock) -> None:
        mock_run.side_effect = self._roster_responses()

        await gh.triage_roster()

        milestone_args = mock_run.call_args_list[0].kwargs["args"]
        assert any("state=open" in arg for arg in milestone_args)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_explicit_repo_scopes_both_lookups(self, mock_run: AsyncMock) -> None:
        mock_run.side_effect = self._roster_responses()

        await gh.triage_roster(repo="owner/name")

        milestone_args = mock_run.call_args_list[0].kwargs["args"]
        label_args = mock_run.call_args_list[1].kwargs["args"]
        assert any("repos/owner/name/milestones" in arg for arg in milestone_args)
        assert "--repo" in label_args and "owner/name" in label_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_label_lookup_failure_surfaces_as_error(self, mock_run: AsyncMock) -> None:
        mock_run.side_effect = [
            _completed(stdout="[]"),
            _completed(returncode=1, stderr="rate limit"),
        ]

        result = await gh.triage_roster()

        assert isinstance(result, ErrorResult)
        assert "rate limit" in result.error


class TestUpdatePr:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_updates_body(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        with (
            patch("dev10x.coding.github.pulls.pr_get", new_callable=AsyncMock) as mock_get,
            patch("dev10x.core.domain.git_context.GitContext") as mock_ctx,
        ):
            mock_get.return_value = ok({"body": "new body"})
            mock_ctx.return_value.toplevel = "/wt"
            mock_ctx.return_value.branch = "feature"
            result = await gh.update_pr(pr_number=42, body="new body")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "pr_number": 42,
            "url": "https://github.com/owner/repo/pull/42",
            # GH-1424: the write is read back, not assumed.
            "write_verified": True,
            # GH-2045: which checkout the call resolved.
            "checkout": {"cwd": "/wt", "branch": "feature"},
        }
        mock_api.assert_awaited_once()
        call = mock_api.call_args
        assert call.args[0] == "repos/owner/repo/pulls/42"
        assert call.kwargs["method"] == "PATCH"
        assert call.kwargs["fields"] == {"body": "new body"}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_normalizes_separator_trailing_the_fixes_line(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        await gh.update_pr(
            pr_number=42,
            body="Story\n\nFixes: https://github.com/o/r/issues/945\n\n---\n",
        )

        assert mock_api.call_args.kwargs["fields"] == {
            "body": "Story\n\nFixes: https://github.com/o/r/issues/945",
        }

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_updates_title_and_base(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.update_pr(
            pr_number=7,
            title="New title",
            base_branch="main",
        )

        assert isinstance(result, SuccessResult)
        assert mock_api.call_args.kwargs["fields"] == {
            "title": "New title",
            "base": "main",
        }

    @pytest.mark.asyncio
    async def test_returns_error_when_no_fields_provided(self) -> None:
        result = await gh.update_pr(pr_number=1)

        assert isinstance(result, ErrorResult)
        assert "at least one" in result.error.lower()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_when_repo_unresolved(
        self,
        mock_api: AsyncMock,
    ) -> None:
        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh.update_pr(pr_number=1, body="x")

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 422: Validation Failed")

        result = await gh.update_pr(pr_number=42, body="x")

        assert isinstance(result, ErrorResult)
        assert "422" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_uses_explicit_repo_when_provided(
        self,
        mock_api: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.update_pr(
            pr_number=99,
            body="x",
            repo="other/proj",
        )

        assert isinstance(result, SuccessResult)
        assert result.value["url"] == "https://github.com/other/proj/pull/99"
        assert mock_api.call_args.args[0] == "repos/other/proj/pulls/99"


class TestUpdatePrMilestone:
    """GH-1098 — assigning a milestone through the MCP surface."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolves_milestone_title_and_patches_issues_endpoint(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(stdout=json.dumps([{"number": 56, "title": "PRW-M1"}])),
            _completed(stdout="{}"),
        ]

        result = await gh.update_pr(pr_number=42, milestone="PRW-M1")

        assert isinstance(result, SuccessResult)
        assert result.value["milestone"] == 56
        lookup, patch_call = mock_api.call_args_list
        assert lookup.args[0].startswith("repos/owner/repo/milestones")
        assert patch_call.args[0] == "repos/owner/repo/issues/42"
        assert patch_call.kwargs["fields"] == {"milestone": 56}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_numeric_milestone_skips_the_lookup(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.update_pr(pr_number=42, milestone="56")

        assert isinstance(result, SuccessResult)
        mock_api.assert_awaited_once()
        assert mock_api.call_args.args[0] == "repos/owner/repo/issues/42"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_milestone_alone_skips_the_pulls_patch(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        await gh.update_pr(pr_number=42, milestone="56")

        patched = [call.args[0] for call in mock_api.call_args_list]
        assert "repos/owner/repo/pulls/42" not in patched

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_body_and_milestone_patch_both_endpoints(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.update_pr(pr_number=42, body="x", milestone="56")

        assert isinstance(result, SuccessResult)
        patched = [call.args[0] for call in mock_api.call_args_list]
        assert patched == ["repos/owner/repo/pulls/42", "repos/owner/repo/issues/42"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unknown_milestone_title_fails_loud(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout=json.dumps([{"number": 1, "title": "Other"}]))

        result = await gh.update_pr(pr_number=42, milestone="PRW-M1")

        assert isinstance(result, ErrorResult)
        assert "PRW-M1" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_milestone_lookup_failure_surfaces(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 403: Forbidden")

        result = await gh.update_pr(pr_number=42, milestone="PRW-M1")

        assert isinstance(result, ErrorResult)
        assert "403" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unparseable_milestone_listing_fails_loud(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.update_pr(pr_number=42, milestone="PRW-M1")

        assert isinstance(result, ErrorResult)
        assert "parse" in result.error.lower()


class TestGhApiBotIdentity:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_swaps_env_when_as_bot_and_token_available(
        self,
        mock_token: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_token.return_value = "ghs_bot_token"
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api(
            "repos/x/y/pulls/1/comments",
            method="POST",
            fields={"body": "hi"},
            repo="x/y",
            as_bot=True,
        )

        env = mock_run.call_args.kwargs["env"]
        assert env is not None
        assert env["GH_TOKEN"] == "ghs_bot_token"
        assert env["GITHUB_TOKEN"] == "ghs_bot_token"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_falls_back_to_user_auth_when_token_unavailable(
        self,
        mock_token: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_token.return_value = None
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api(
            "repos/x/y/pulls/1/comments",
            method="POST",
            repo="x/y",
            as_bot=True,
        )

        assert mock_run.call_args.kwargs["env"] is None

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.AppConfig.load")
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_warns_when_app_configured_but_token_exchange_fails(
        self,
        mock_token: AsyncMock,
        mock_load: AsyncMock,
        mock_run: AsyncMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mock_token.return_value = None
        mock_load.return_value = object()
        mock_run.return_value = _completed(stdout="{}")

        with caplog.at_level("WARNING", logger="dev10x.coding.github"):
            await gh._gh_api(
                "repos/x/y/pulls/1/comments",
                repo="x/y",
                as_bot=True,
            )

        assert any("bot token exchange failed" in r.message for r in caplog.records), (
            f"Expected warning when App configured but exchange fails; got {caplog.records}"
        )

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.AppConfig.load")
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_silent_when_app_not_configured(
        self,
        mock_token: AsyncMock,
        mock_load: AsyncMock,
        mock_run: AsyncMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mock_token.return_value = None
        mock_load.return_value = None
        mock_run.return_value = _completed(stdout="{}")

        with caplog.at_level("WARNING", logger="dev10x.coding.github"):
            await gh._gh_api(
                "repos/x/y/pulls/1/comments",
                repo="x/y",
                as_bot=True,
            )

        assert not any("bot token exchange failed" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_does_not_call_token_resolver_when_not_as_bot(
        self,
        mock_token: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api("repos/x/y/issues/1", repo="x/y", as_bot=False)

        assert mock_token.call_count == 0
        assert mock_run.call_args.kwargs["env"] is None

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.get_bot_token", new_callable=AsyncMock)
    async def test_does_not_call_token_resolver_without_repo(
        self,
        mock_token: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="{}")

        await gh._gh_api("rate_limit", as_bot=True)

        assert mock_token.call_count == 0


class TestPostSummaryComment:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway._bot_env", new_callable=AsyncMock, return_value=None)
    @patch(
        "dev10x.core.github._gateway._detect_repo",
        new_callable=AsyncMock,
        return_value="owner/repo",
    )
    async def test_posts_summary_successfully(
        self,
        _mock_repo: AsyncMock,
        _mock_bot_env: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="Comment posted")

        result = await gh.post_summary_comment(
            issue_id="GH-79",
            summary_text="- Did the thing\n- And another",
        )

        assert isinstance(result, SuccessResult)
        assert result.value == {"success": True, "output": "Comment posted"}
        called_args = mock_run.call_args.args
        assert "GH-79" in called_args
        assert "- Did the thing\n- And another" in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway._bot_env", new_callable=AsyncMock)
    @patch(
        "dev10x.core.github._gateway._detect_repo",
        new_callable=AsyncMock,
        return_value="owner/repo",
    )
    async def test_passes_bot_env_when_available(
        self,
        _mock_repo: AsyncMock,
        mock_bot_env: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_bot_env.return_value = {
            "GH_TOKEN": "ghs_bot",
            "GITHUB_TOKEN": "ghs_bot",
        }
        mock_run.return_value = _completed(stdout="ok")

        await gh.post_summary_comment(issue_id="GH-1", summary_text="x")

        env_vars = mock_run.call_args.kwargs.get("env_vars")
        assert env_vars is not None
        assert env_vars["GH_TOKEN"] == "ghs_bot"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway._bot_env", new_callable=AsyncMock, return_value=None)
    @patch(
        "dev10x.core.github._gateway._detect_repo",
        new_callable=AsyncMock,
        return_value="owner/repo",
    )
    async def test_returns_error_on_script_failure(
        self,
        _mock_repo: AsyncMock,
        _mock_bot_env: AsyncMock,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="API rate limit")

        result = await gh.post_summary_comment(issue_id="GH-1", summary_text="x")

        assert isinstance(result, ErrorResult)
        assert "rate limit" in result.error


@pytest.mark.usefixtures("stub_feature_branch", "stub_fixes_trailer_readback")
class TestCreatePr:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_creates_pr_and_parses_number_and_url(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(
            stdout="https://github.com/owner/repo/pull/42\n42",
        )

        result = await gh.create_pr(
            title="My PR",
            job_story=_JOB_STORY,
            issue_id="GH-79",
            fixes_url="https://github.com/owner/repo/issues/79",
        )

        assert isinstance(result, SuccessResult)
        assert result.value["pr_number"] == 42
        assert result.value["url"] == "https://github.com/owner/repo/pull/42"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_passes_blank_fixes_url_and_base_when_omitted(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/1\n1")

        await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1",
        )

        called_args = mock_run.call_args.args
        # Trailing args: fixes_url, base_branch, closes_csv, draft,
        # head_repo, body, head, repo. fixes_url is derived from
        # issue_id rather than blank (GH-1256) — a body with no
        # Fixes: trailer is what the hygiene bot rejects.
        assert called_args[-8:] == ("GH-1", "", "", "true", "", "", "", "")

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_emits_closes_csv_and_draft_false(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/9\n9")

        await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1",
            closes=[184, 185, 186],
            draft=False,
        )

        called_args = mock_run.call_args.args
        # Trailing args: closes_csv, draft, head_repo, body, head, repo
        assert called_args[-6:] == ("184,185,186", "false", "", "", "", "")

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_closes_members_also_reach_the_fixes_argument(
        self,
        mock_run: AsyncMock,
    ) -> None:
        """`Closes #N` never auto-closes on a develop merge (GH-958)."""
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/9\n9")

        await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1",
            closes=[184, 185],
        )

        assert mock_run.call_args.args[4] == "GH-1 #184 #185"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_emits_head_repo_for_cross_fork_pr(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/7\n7")

        await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-473",
            head_repo="octocat",
        )

        called_args = mock_run.call_args.args
        # head_repo precedes the body/head/repo args passed to create-pr.sh
        assert called_args[-4] == "octocat"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_falls_back_to_synthetic_url_when_stdout_lacks_http(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="99")

        result = await gh.create_pr(title="t", job_story=_JOB_STORY, issue_id="GH-1")

        assert isinstance(result, SuccessResult)
        assert result.value["pr_number"] == 99
        assert result.value["url"] == "PR #99"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_returns_error_on_script_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="branch not pushed")

        result = await gh.create_pr(title="t", job_story=_JOB_STORY, issue_id="GH-1")

        assert isinstance(result, ErrorResult)
        assert "branch not pushed" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_refuses_job_story_missing_jtbd_marker(
        self,
        mock_run: AsyncMock,
    ) -> None:
        result = await gh.create_pr(
            title="t",
            job_story="**When** X, **the maintainer wants to** Y, **so it ships.**",
            issue_id="GH-945",
        )

        assert isinstance(result, ErrorResult)
        assert "**so <beneficiary> can**" in result.error
        mock_run.assert_not_called()


_LONG_BODY = (
    f"{_JOB_STORY}\n\n"
    "## Background\n\n"
    "Paragraph one carries the reasoning a reviewer needs, and it is\n"
    "long enough that the old stub-plus-commit-list assembly had\n"
    "nowhere to put it.\n\n"
    "## Batches\n\n"
    "- Batch 1: GH-1073, GH-1098\n"
    "- Batch 2: GH-1085\n\n"
    "Fixes: https://github.com/o/r/issues/1073\n"
    "Fixes: https://github.com/o/r/issues/1098"
)


@pytest.mark.usefixtures("stub_feature_branch", "stub_fixes_trailer_readback")
class TestCreatePrBodyOverride:
    """GH-1073 — a caller-supplied body reaches GitHub intact."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_multi_paragraph_body_is_passed_through_verbatim(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/5\n5")

        result = await gh.create_pr(title="t", issue_id="GH-1073", body=_LONG_BODY)

        assert isinstance(result, SuccessResult)
        # Trailing positional args are body, head, repo.
        passed = mock_run.call_args.args[-3]
        assert "## Background" in passed
        assert "nowhere to put it." in passed
        assert "- Batch 1: GH-1073, GH-1098" in passed
        assert "- Batch 2: GH-1085" in passed

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_body_keeps_every_fixes_line(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/5\n5")

        await gh.create_pr(title="t", issue_id="GH-1073", body=_LONG_BODY)

        passed = mock_run.call_args.args[-3]
        assert passed.count("Fixes: ") == 2
        assert passed.endswith("Fixes: https://github.com/o/r/issues/1098")

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_body_trailing_content_is_relocated_above_fixes(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/5\n5")

        await gh.create_pr(
            title="t",
            issue_id="GH-1073",
            body=f"{_JOB_STORY}\n\nFixes: https://github.com/o/r/issues/1\n\nTrailing note",
        )

        assert mock_run.call_args.args[-3] == (
            f"{_JOB_STORY}\n\nTrailing note\n\nFixes: https://github.com/o/r/issues/1"
        )

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_body_is_validated_for_jtbd_markers_instead_of_job_story(
        self,
        mock_run: AsyncMock,
    ) -> None:
        result = await gh.create_pr(
            title="t",
            issue_id="GH-1073",
            job_story=_JOB_STORY,
            body="Just some prose with no Job Story.",
        )

        assert isinstance(result, ErrorResult)
        assert "**When**" in result.error
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            ({"fixes_url": "https://github.com/o/r/issues/1"}, "fixes_url"),
            ({"closes": [12, 14]}, "closes"),
        ],
    )
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_refuses_body_combined_with_template_only_arguments(
        self,
        mock_run: AsyncMock,
        kwargs: dict,
        expected: str,
    ) -> None:
        """Those arguments only feed the template body= replaces."""
        result = await gh.create_pr(
            title="t",
            issue_id="GH-1073",
            body=_LONG_BODY,
            **kwargs,
        )

        assert isinstance(result, ErrorResult)
        assert expected in result.error
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_empty_template_arguments_do_not_block_a_body(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/5\n5")

        result = await gh.create_pr(
            title="t",
            issue_id="GH-1073",
            body=_LONG_BODY,
            fixes_url="",
            closes=[],
        )

        assert isinstance(result, SuccessResult)


@pytest.mark.usefixtures("stub_fixes_trailer_readback")
class TestCreatePrHead:
    """GH-1073 — naming the head branch instead of deriving it from CWD."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_emits_explicit_head_branch(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/3\n3")

        await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1073",
            head="janusz/GH-1073/worker/fix",
        )

        assert mock_run.call_args.args[-2] == "janusz/GH-1073/worker/fix"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_refuses_a_head_naming_a_base_branch(
        self,
        mock_run: AsyncMock,
    ) -> None:
        result = await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1073",
            head="develop",
        )

        assert isinstance(result, ErrorResult)
        assert "head=" in result.error
        mock_run.assert_not_called()


@pytest.mark.usefixtures("stub_feature_branch", "stub_fixes_trailer_readback")
class TestCreatePrMilestone:
    """GH-1098 — the created PR carries a milestone."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_assigns_milestone_to_the_new_pr(
        self,
        mock_run: AsyncMock,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/8\n8")
        mock_api.return_value = _completed(stdout="{}")

        result = await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1098",
            milestone="56",
        )

        assert isinstance(result, SuccessResult)
        assert result.value["milestone"] == 56
        assert mock_api.call_args.args[0] == "repos/owner/repo/issues/8"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_milestone_failure_surfaces_after_the_pr_is_open(
        self,
        mock_run: AsyncMock,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/8\n8")
        mock_api.return_value = _completed(returncode=1, stderr="HTTP 404: Not Found")

        result = await gh.create_pr(
            title="t",
            job_story=_JOB_STORY,
            issue_id="GH-1098",
            milestone="56",
        )

        assert isinstance(result, ErrorResult)
        assert "404" in result.error
        # The PR is open — the error must name it so the caller can recover.
        assert "#8" in result.error
        assert "https://github.com/o/r/pull/8" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_unresolvable_repo_stops_before_the_milestone_write(
        self,
        mock_run: AsyncMock,
        mock_api: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="https://github.com/o/r/pull/8\n8")

        with patch.object(_gateway, "_detect_repo", new_callable=AsyncMock, return_value=None):
            result = await gh.create_pr(
                title="t",
                job_story=_JOB_STORY,
                issue_id="GH-1098",
                milestone="56",
            )

        assert isinstance(result, ErrorResult)
        mock_api.assert_not_awaited()


class TestMergePr:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_merges_pr_with_defaults(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo,
    ) -> None:
        mock_run.return_value = _completed(stdout="merged\n")

        # Pin the bot preference off (GH-1272) so the assertion does not
        # depend on the developer's own ~/.config/Dev10x/github-app.yaml.
        with patch.object(_gateway.AppConfig, "load", return_value=None):
            result = await gh.merge_pr(pr_number=42)

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "pr_number": 42,
            "url": "https://github.com/owner/repo/pull/42",
            "strategy": "rebase",
            "branch_deleted": True,
            "branch_deletion_error": None,
            "admin": False,
            "auto": False,
            "repo": "owner/repo",
            "expected_head_sha": None,
            "merged_as": "engineer",
            "bot_fallback": "not requested",
        }
        called_args = mock_run.call_args.kwargs["args"]
        assert called_args == [
            "gh",
            "pr",
            "merge",
            "42",
            "--repo",
            "owner/repo",
            "--rebase",
            "--delete-branch",
        ]
        assert "--admin" not in called_args
        assert "--auto" not in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_squash_strategy_without_delete_branch(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo,
    ) -> None:
        mock_run.return_value = _completed()

        result = await gh.merge_pr(
            pr_number=7,
            strategy="squash",
            delete_branch=False,
        )

        assert isinstance(result, SuccessResult)
        assert result.value["strategy"] == "squash"
        assert result.value["branch_deleted"] is False
        called_args = mock_run.call_args.kwargs["args"]
        assert "--squash" in called_args
        assert "--delete-branch" not in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_admin_flag_appended(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo,
    ) -> None:
        mock_run.return_value = _completed(stdout="merged\n")

        result = await gh.merge_pr(pr_number=42, admin=True)

        assert isinstance(result, SuccessResult)
        assert result.value["admin"] is True
        assert result.value["auto"] is False
        called_args = mock_run.call_args.kwargs["args"]
        assert "--admin" in called_args
        assert "--auto" not in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_auto_flag_appended(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo,
    ) -> None:
        mock_run.return_value = _completed(stdout="auto-merge enabled\n")

        result = await gh.merge_pr(pr_number=42, auto=True)

        assert isinstance(result, SuccessResult)
        assert result.value["auto"] is True
        assert result.value["admin"] is False
        called_args = mock_run.call_args.kwargs["args"]
        assert "--auto" in called_args
        assert "--admin" not in called_args

    @pytest.mark.asyncio
    async def test_rejects_invalid_strategy(self) -> None:
        result = await gh.merge_pr(pr_number=1, strategy="bogus")

        assert isinstance(result, ErrorResult)
        assert "Invalid merge strategy" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_gh_failure(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo,
    ) -> None:
        mock_run.return_value = _completed(
            returncode=1,
            stderr="Pull request is not mergeable",
        )

        result = await gh.merge_pr(pr_number=42)

        assert isinstance(result, ErrorResult)
        assert "not mergeable" in result.error


class TestGenerateCommitList:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_returns_commit_list_on_success(
        self,
        mock_run: AsyncMock,
    ) -> None:
        commit_list = "- abc1234 First commit\n- def5678 Second commit"
        mock_run.return_value = _completed(stdout=commit_list + "\n")

        result = await gh.generate_commit_list(pr_number=42)

        assert isinstance(result, SuccessResult)
        assert result.value == {"commit_list": commit_list}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_passes_base_branch_when_supplied(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        await gh.generate_commit_list(pr_number=42, base_branch="main")

        called_args = mock_run.call_args.args
        assert "42" in called_args
        assert "main" in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_returns_error_on_script_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="no commits")

        result = await gh.generate_commit_list(pr_number=42)

        assert isinstance(result, ErrorResult)
        assert "no commits" in result.error


class TestPrGet:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_parses_pr_json(self, mock_run: AsyncMock) -> None:
        # ``merged`` was removed from gh-pr-get.sh (GH-329).
        # Derive merged-ness from state == "MERGED" or mergedAt != null.
        mock_run.return_value = _completed(
            stdout=json.dumps(
                {
                    "number": 42,
                    "title": "Fix things",
                    "state": "OPEN",
                    "mergedAt": None,
                    "url": "https://github.com/owner/repo/pull/42",
                }
            )
        )

        result = await gh.pr_get(number=42, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value["number"] == 42
        assert result.value["state"] == "OPEN"
        assert "merged" not in result.value
        called_args = mock_run.call_args.args
        assert "skills/gh-context/scripts/gh-pr-get.sh" in called_args[0]
        assert "42" in called_args
        assert "owner/repo" in called_args

    def test_gh_pr_get_script_excludes_merged_field(self) -> None:
        """gh-pr-get.sh must not request the invalid ``merged`` JSON field (GH-329)."""
        from pathlib import Path

        script_path = (
            Path(__file__).parents[2] / "skills" / "gh-context" / "scripts" / "gh-pr-get.sh"
        )
        content = script_path.read_text()
        assert "merged," not in content
        # ",mergedAt" is valid; assert the standalone ",merged" field is absent
        assert ",merged," not in content
        assert ",merged\n" not in content
        # mergedAt is the valid replacement field
        assert "mergedAt" in content

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_returns_error_on_script_failure(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="not found")

        result = await gh.pr_get(number=999)

        assert isinstance(result, ErrorResult)
        assert "not found" in result.error


class TestPrClose:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_closes_pr(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.pr_close(pr_number=872, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "pr_number": 872,
            "state": "closed",
            "url": "https://github.com/owner/repo/pull/872",
        }
        called_args = mock_run.call_args.kwargs["args"]
        assert called_args == ["gh", "pr", "close", "872", "--repo", "owner/repo"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_posts_comment_before_closing(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.pr_close(
            pr_number=872,
            comment="Superseded by #900",
            repo="owner/repo",
        )

        assert isinstance(result, SuccessResult)
        assert mock_run.call_count == 2
        comment_args = mock_run.call_args_list[0].kwargs["args"]
        assert comment_args[:2] == ["gh", "api"]
        assert "repos/owner/repo/issues/872/comments" in comment_args
        close_args = mock_run.call_args_list[1].kwargs["args"]
        assert close_args == ["gh", "pr", "close", "872", "--repo", "owner/repo"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_posts_comment_as_bot(
        self,
        mock_api: AsyncMock,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="")
        mock_run.return_value = _completed(stdout="")

        result = await gh.pr_close(
            pr_number=872,
            comment="Superseded by #900",
            repo="owner/repo",
        )

        assert isinstance(result, SuccessResult)
        call_kwargs = mock_api.call_args.kwargs
        assert call_kwargs["as_bot"] is True
        assert call_kwargs["repo"] == "owner/repo"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_when_comment_post_fails(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="comment rejected")

        result = await gh.pr_close(pr_number=872, comment="notes", repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "comment rejected" in result.error
        assert mock_run.call_count == 1

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_gh_failure(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="pull request not found")

        result = await gh.pr_close(pr_number=999, repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "not found" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_when_repo_unresolvable(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="not a git repo")

        result = await gh.pr_close(pr_number=1)

        assert isinstance(result, ErrorResult)


class TestPrList:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_prs(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(
            stdout=json.dumps(
                [
                    {
                        "number": 1359,
                        "title": "Add pr_list MCP wrapper",
                        "state": "OPEN",
                        "headRefName": "janusz/GH-1359/pr-list",
                        "isDraft": False,
                        "mergedAt": None,
                        "url": "https://github.com/owner/repo/pull/1359",
                    },
                ]
            )
        )

        result = await gh.pr_list()

        assert isinstance(result, SuccessResult)
        assert result.value["prs"] == [
            {
                "number": 1359,
                "title": "Add pr_list MCP wrapper",
                "state": "OPEN",
                "headRefName": "janusz/GH-1359/pr-list",
                "isDraft": False,
                "mergedAt": None,
                "url": "https://github.com/owner/repo/pull/1359",
            },
        ]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_empty_list_returns_empty(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="[]")

        result = await gh.pr_list()

        assert isinstance(result, SuccessResult)
        assert result.value["prs"] == []

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_defaults_to_open_state(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="[]")

        await gh.pr_list()

        args = mock_run.call_args.kwargs["args"]
        assert args[:3] == ["gh", "pr", "list"]
        assert "--state" in args
        assert args[args.index("--state") + 1] == "open"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_explicit_repo_state_limit_and_search_scope_the_query(
        self, mock_run: AsyncMock
    ) -> None:
        mock_run.return_value = _completed(stdout="[]")

        await gh.pr_list(repo="owner/name", state="merged", limit=5, search="foo")

        args = mock_run.call_args.kwargs["args"]
        assert "--repo" in args
        assert args[args.index("--repo") + 1] == "owner/name"
        assert args[args.index("--state") + 1] == "merged"
        assert args[args.index("--limit") + 1] == "5"
        assert args[args.index("--search") + 1] == "foo"

    @pytest.mark.asyncio
    async def test_rejects_invalid_state(self) -> None:
        result = await gh.pr_list(state="frozen")

        assert isinstance(result, ErrorResult)
        assert "frozen" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_api_failure(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="rate limit")

        result = await gh.pr_list()

        assert isinstance(result, ErrorResult)
        assert "rate limit" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_guards_malformed_json(self, mock_run: AsyncMock) -> None:
        mock_run.return_value = _completed(stdout="not json")

        result = await gh.pr_list()

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error


class TestIssueClose:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_closes_with_default_reason(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.issue_close(number=42, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 42,
            "state": "closed",
            "url": "https://github.com/owner/repo/issues/42",
        }
        called_args = mock_run.call_args.kwargs["args"]
        assert called_args[:6] == [
            "gh",
            "issue",
            "close",
            "42",
            "--reason",
            "completed",
        ]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_signposts_pull_request_number(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        # `gh api repos/{repo}/issues/{n}` returns a `pull_request` key
        # when the number actually belongs to a PR (GH-924) — the probe
        # this test exercises.
        mock_run.return_value = _completed(
            stdout=json.dumps({"number": 872, "pull_request": {"url": "https://x"}})
        )

        result = await gh.issue_close(number=872, repo="owner/repo")

        assert isinstance(result, ErrorResult)
        assert "872 is a pull request" in result.error
        assert "pr_close" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_closes_plain_issue_when_pull_request_key_absent(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        # First call is the `gh api` probe (no `pull_request` key), second
        # is the actual `gh issue close`.
        mock_run.side_effect = [
            _completed(stdout=json.dumps({"number": 42})),
            _completed(stdout=""),
        ]

        result = await gh.issue_close(number=42, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value["state"] == "closed"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_translates_not_planned_to_gh_spelling(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.issue_close(number=1, reason="not_planned", repo="owner/repo")

        assert isinstance(result, SuccessResult)
        called_args = mock_run.call_args.kwargs["args"]
        # gh wants the space spelling; the underscore must never reach it (GH-674).
        assert "not planned" in called_args
        assert "not_planned" not in called_args

    @pytest.mark.asyncio
    async def test_rejects_invalid_reason(self) -> None:
        result = await gh.issue_close(number=1, reason="abandoned")

        assert isinstance(result, ErrorResult)
        assert "completed" in result.error and "not_planned" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_passes_comment_when_provided(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.issue_close(
            number=7,
            comment="Done — see PR #99",
            repo="owner/repo",
        )

        assert isinstance(result, SuccessResult)
        called_args = mock_run.call_args.kwargs["args"]
        assert "--comment" in called_args
        assert "Done — see PR #99" in called_args

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="not found")

        result = await gh.issue_close(number=999)

        assert isinstance(result, ErrorResult)
        assert "not found" in result.error


class TestIssueReopen:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_reopens_issue(
        self,
        mock_run: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(stdout="")

        result = await gh.issue_reopen(number=42, repo="owner/repo")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "number": 42,
            "state": "open",
            "url": "https://github.com/owner/repo/issues/42",
        }
        called_args = mock_run.call_args.kwargs["args"]
        assert called_args[:4] == ["gh", "issue", "reopen", "42"]

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_returns_error_on_failure(
        self,
        mock_run: AsyncMock,
    ) -> None:
        mock_run.return_value = _completed(returncode=1, stderr="not found")

        result = await gh.issue_reopen(number=999)

        assert isinstance(result, ErrorResult)
        assert "not found" in result.error


class TestNormalizeReactionGroups:
    def test_thumbs_up_only(self) -> None:
        groups = [
            {"content": "THUMBS_UP", "users": {"totalCount": 3}},
            {"content": "THUMBS_DOWN", "users": {"totalCount": 0}},
        ]
        result = gh._normalize_reaction_groups(groups)
        assert result["+1"] == 3
        assert result["-1"] == 0
        assert result["total_count"] == 3

    def test_thumbs_down_only(self) -> None:
        groups = [
            {"content": "THUMBS_UP", "users": {"totalCount": 0}},
            {"content": "THUMBS_DOWN", "users": {"totalCount": 1}},
        ]
        result = gh._normalize_reaction_groups(groups)
        assert result["+1"] == 0
        assert result["-1"] == 1
        assert result["total_count"] == 1

    def test_multiple_reactions(self) -> None:
        groups = [
            {"content": "THUMBS_UP", "users": {"totalCount": 2}},
            {"content": "HEART", "users": {"totalCount": 1}},
            {"content": "ROCKET", "users": {"totalCount": 0}},
            {"content": "CONFUSED", "users": {"totalCount": 1}},
        ]
        result = gh._normalize_reaction_groups(groups)
        assert result["+1"] == 2
        assert result["heart"] == 1
        assert result["rocket"] == 0
        assert result["confused"] == 1
        assert result["total_count"] == 4

    def test_empty_groups(self) -> None:
        result = gh._normalize_reaction_groups([])
        assert result["total_count"] == 0
        assert result["+1"] == 0
        assert result["-1"] == 0

    def test_all_reaction_keys_present(self) -> None:
        result = gh._normalize_reaction_groups([])
        expected_keys = {
            "+1",
            "-1",
            "laugh",
            "hooray",
            "confused",
            "heart",
            "rocket",
            "eyes",
            "total_count",
        }
        assert set(result.keys()) == expected_keys

    def test_unknown_content_ignored(self) -> None:
        groups = [{"content": "UNKNOWN_EMOJI", "users": {"totalCount": 5}}]
        result = gh._normalize_reaction_groups(groups)
        assert result["total_count"] == 0


class TestUnresolvedThreadsIncludesReactions:
    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_reactions_normalized_from_reaction_groups(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "PRRT_1",
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "databaseId": 11,
                                                        "body": "",
                                                        "path": "a.py",
                                                        "line": 1,
                                                        "author": {"login": "alice"},
                                                        "pullRequestReview": {"databaseId": 100},
                                                        "reactionGroups": [
                                                            {
                                                                "content": "THUMBS_UP",
                                                                "users": {"totalCount": 2},
                                                            },
                                                            {
                                                                "content": "THUMBS_DOWN",
                                                                "users": {"totalCount": 0},
                                                            },
                                                        ],
                                                    }
                                                ]
                                            },
                                        },
                                    ]
                                }
                            }
                        }
                    }
                }
            ),
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert isinstance(result, SuccessResult)
        thread = result.value["unresolved_threads"][0]
        assert "reactions" in thread
        assert thread["reactions"]["+1"] == 2
        assert thread["reactions"]["-1"] == 0
        assert thread["reactions"]["total_count"] == 2
        assert "reactionGroups" not in thread

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_no_reaction_groups_leaves_reactions_absent(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "id": "PRRT_1",
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "databaseId": 11,
                                                        "body": "comment",
                                                        "path": "a.py",
                                                        "line": 1,
                                                        "author": {"login": "alice"},
                                                        "pullRequestReview": {"databaseId": 100},
                                                    }
                                                ]
                                            },
                                        },
                                    ]
                                }
                            }
                        }
                    }
                }
            ),
        )

        result = await gh.pr_comments(
            action="list",
            pr_number=42,
            unresolved_only=True,
        )

        assert isinstance(result, SuccessResult)
        thread = result.value["unresolved_threads"][0]
        assert "reactionGroups" not in thread

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_graphql_query_includes_reaction_groups(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(
            stdout=json.dumps(
                {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}}
            ),
        )

        await gh.pr_comments(action="list", pr_number=42, unresolved_only=True)

        called_fields = mock_api.call_args.kwargs.get("fields") or mock_api.call_args[1].get(
            "fields", {}
        )
        query = called_fields.get("query", "")
        assert "reactionGroups" in query


class TestResolveCommentBody:
    """GH-484: body is literal; body_file reads file contents."""

    def test_inline_body_passthrough(self) -> None:
        result = gh._resolve_comment_body(body="hello world", body_file=None)
        assert isinstance(result, SuccessResult)
        assert result.value == "hello world"

    def test_at_path_is_literal_not_expanded(self) -> None:
        # The whole point of GH-484: "@/path" is posted verbatim.
        result = gh._resolve_comment_body(body="@/tmp/plan.md", body_file=None)
        assert isinstance(result, SuccessResult)
        assert result.value == "@/tmp/plan.md"

    def test_body_file_reads_contents(self, tmp_path) -> None:
        path = tmp_path / "comment.md"
        path.write_text("## From file\nbody text", encoding="utf-8")
        result = gh._resolve_comment_body(body=None, body_file=str(path))
        assert isinstance(result, SuccessResult)
        assert result.value == "## From file\nbody text"

    def test_both_sources_is_error(self, tmp_path) -> None:
        path = tmp_path / "c.md"
        path.write_text("x", encoding="utf-8")
        result = gh._resolve_comment_body(body="inline", body_file=str(path))
        assert isinstance(result, ErrorResult)

    def test_neither_source_is_error(self) -> None:
        result = gh._resolve_comment_body(body=None, body_file=None)
        assert isinstance(result, ErrorResult)

    def test_missing_file_is_error(self) -> None:
        result = gh._resolve_comment_body(body=None, body_file="/nonexistent/path.md")
        assert isinstance(result, ErrorResult)
        assert "not found" in result.error


class TestIssueCommentBodyFile:
    """GH-484: issue_comment / issue_comment_edit honor body_file."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_issue_comment_posts_file_contents(self, mock_run: AsyncMock, tmp_path) -> None:
        path = tmp_path / "body.md"
        path.write_text("file body", encoding="utf-8")
        mock_run.return_value = _completed(stdout="https://github.com/o/r/issues/1#c1")

        result = await gh.issue_comment(number=1, body_file=str(path), repo="o/r")

        assert isinstance(result, SuccessResult)
        assert result.value["url"] == "https://github.com/o/r/issues/1#c1"
        mock_run.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_issue_comment_both_sources_errors_without_api_call(
        self, mock_run: AsyncMock
    ) -> None:
        result = await gh.issue_comment(number=1, body="x", body_file="/x.md", repo="o/r")
        assert isinstance(result, ErrorResult)
        mock_run.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._resolve_repo", new_callable=AsyncMock)
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_issue_comment_edit_uses_file_contents(
        self, mock_run: AsyncMock, mock_repo: AsyncMock, tmp_path
    ) -> None:
        path = tmp_path / "edit.md"
        path.write_text("edited body", encoding="utf-8")
        mock_repo.return_value = ok("o/r")
        mock_run.return_value = _completed(
            stdout=json.dumps({"id": 9, "body": "edited body", "html_url": "u"})
        )

        result = await gh.issue_comment_edit(comment_id=9, body_file=str(path), repo="o/r")

        assert isinstance(result, SuccessResult)
        assert result.value["id"] == 9

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run", new_callable=AsyncMock)
    async def test_issue_comment_edit_neither_source_errors(self, mock_run: AsyncMock) -> None:
        result = await gh.issue_comment_edit(comment_id=9, repo="o/r")
        assert isinstance(result, ErrorResult)
        mock_run.assert_not_awaited()


@pytest.mark.usefixtures("no_prefix_registry")
class TestMalformedJsonGuards:
    """GH-496: a zero exit code does not guarantee JSON on stdout.

    Each guarded call site must return ``err(...)`` rather than raising
    ``json.JSONDecodeError`` across the domain boundary when gh exits 0
    with a non-JSON body (empty response, HTML error page, partial output).
    """

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_unresolved_threads_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="<html>502 Bad Gateway</html>")

        result = await gh.pr_comments(action="list", pr_number=42, unresolved_only=True)

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolve_query_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_x")

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolve_mutation_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.side_effect = [
            _completed(
                stdout=json.dumps(_thread_lookup_response("n0", db_id=5, thread_id="PRRT_t1"))
            ),
            _completed(stdout="not json"),
        ]

        result = await gh.pr_comments(action="resolve", comment_id="PRRC_x")

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_minimize_comments_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.minimize_comments(node_ids=["PRRC_a"])

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_resolve_review_thread_guards_malformed_json(
        self,
        mock_api: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.resolve_review_thread(thread_ids=["PRRT_t1"])

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway._gh_api_raw", new_callable=AsyncMock)
    async def test_milestone_create_guards_malformed_json(
        self,
        mock_api: AsyncMock,
        mock_resolve_repo: AsyncMock,
    ) -> None:
        mock_api.return_value = _completed(stdout="not json")

        result = await gh.milestone_create(title="M1")

        assert isinstance(result, ErrorResult)
        assert "Invalid JSON" in result.error


@pytest.mark.usefixtures("stub_fixes_trailer_readback")
class TestCreatePrBaseBranchGuard:
    """GH-873 F1: refuse to open a PR when HEAD is on a base branch — the
    tell-tale of a wrong/unbound working directory (e.g. a swarm child that
    omitted cwd= and resolved to the orchestrator's CWD)."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    @patch("dev10x.core.domain.git_context.GitContext")
    async def test_refuses_pr_from_base_branch(
        self,
        mock_git_context: object,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_git_context.return_value.branch = "develop"

        result = await gh.create_pr(title="t", job_story=_JOB_STORY, issue_id="GH-1")

        assert isinstance(result, ErrorResult)
        assert "base branch" in result.error
        mock_run_script.assert_not_called()

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    @patch("dev10x.core.domain.git_context.GitContext")
    async def test_creates_pr_from_feature_branch(
        self,
        mock_git_context: object,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_git_context.return_value.branch = "janusz/GH-1/feature"
        mock_run_script.return_value = _completed(stdout="https://github.com/o/r/pull/7\n7")

        result = await gh.create_pr(title="t", job_story=_JOB_STORY, issue_id="GH-1")

        assert isinstance(result, SuccessResult)
        assert result.value["pr_number"] == 7
        mock_run_script.assert_called_once()


class TestIssueComments:
    """GH-993 — the wrapper must return a Mapping, never a bare array.

    ``gh-issue-comments.sh`` unwrapped its payload with ``-q '.comments'``,
    so ``_run_and_parse`` handed a ``list`` to ``SuccessResult``. At the MCP
    boundary ``to_dict()`` then ran ``dict(<list of comment dicts>)`` and
    died with "dictionary update sequence element #0 has length 11; 2 is
    required" — while the empty-array case degraded to a silent ``{}``.
    """

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_returns_comments_under_mapping_key(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_run_script.return_value = _completed(
            stdout=json.dumps({"comments": [{"author": {"login": "wooyek"}, "body": "hi"}]})
        )

        result = await gh.issue_comments(number=967)

        assert isinstance(result, SuccessResult)
        assert result.value["comments"][0]["body"] == "hi"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_wire_conversion_survives_a_comment_with_many_keys(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        # The crash was triggered by to_dict(), not by the wrapper itself:
        # an 11-key comment is what produced "element #0 has length 11".
        comment = {f"field{index}": index for index in range(11)}
        mock_run_script.return_value = _completed(stdout=json.dumps({"comments": [comment]}))

        result = await gh.issue_comments(number=967)

        assert isinstance(result, SuccessResult)
        assert result.to_dict() == {"comments": [comment]}

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_empty_comment_list_stays_an_explicit_empty_list(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        # The silent-failure half: a bare [] used to become {}, so callers
        # read "no comments" from what was really a broken payload.
        mock_run_script.return_value = _completed(stdout=json.dumps({"comments": []}))

        result = await gh.issue_comments(number=993)

        assert isinstance(result, SuccessResult)
        assert result.value == {"comments": []}


class TestRunAndParseMappingContract:
    """GH-993 — non-object JSON fails loud instead of at the wire boundary."""

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_rejects_a_bare_json_array(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_run_script.return_value = _completed(stdout=json.dumps([{"a": 1}]))

        result = await gh.issue_comments(number=967)

        assert isinstance(result, ErrorResult)
        assert "expected an object" in result.error
        assert "gh-issue-comments.sh" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_rejects_a_bare_json_scalar(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_run_script.return_value = _completed(stdout="42")

        result = await gh.issue_comments(number=967)

        assert isinstance(result, ErrorResult)
        assert "JSON int" in result.error

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_non_json_still_reaches_the_fallback(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        # The Mapping guard must not intercept the key=value path.
        mock_run_script.return_value = _completed(stdout="tracker=github\nticket_number=15")

        result = await gh.detect_tracker(ticket_id="GH-15")

        assert isinstance(result, SuccessResult)
        assert result.value["tracker"] == "github"

    @pytest.mark.asyncio
    @patch("dev10x.core.github._gateway.async_run_script", new_callable=AsyncMock)
    async def test_non_json_without_fallback_wraps_raw_output(
        self,
        mock_run_script: AsyncMock,
    ) -> None:
        mock_run_script.return_value = _completed(stdout="not json at all")

        result = await gh.issue_comments(number=967)

        assert isinstance(result, SuccessResult)
        assert result.value == {"raw_output": "not json at all"}
