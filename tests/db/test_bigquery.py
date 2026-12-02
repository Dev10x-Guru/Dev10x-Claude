"""dev10x.db.bigquery — read-only bq wrapper (GH-1633). bq is always stubbed."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from typing import Any

import pytest

from dev10x.core.domain.common.result import ErrorResult, SuccessResult
from dev10x.db import bigquery


def dry_run_job(*, statement_type: str = "SELECT", **statistics: Any) -> str:
    return json.dumps(
        {
            "status": {"state": "DONE"},
            "statistics": {
                "totalBytesProcessed": "42",
                "query": {"statementType": statement_type, "totalBytesProcessed": "42"},
                **statistics,
            },
        }
    )


SELECT_JOB = dry_run_job()


@dataclass
class FakeBq:
    stdout: str = "[]"
    stderr: str = ""
    returncode: int = 0
    raises: BaseException | None = None
    dry_run_stdout: str = SELECT_JOB
    dry_run_returncode: int = 0
    dry_run_stderr: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append({"args": args, **kwargs})
        if self.raises is not None:
            raise self.raises
        if "--dry_run" in args:
            return subprocess.CompletedProcess(
                args=args,
                returncode=self.dry_run_returncode,
                stdout=self.dry_run_stdout,
                stderr=self.dry_run_stderr,
            )
        return subprocess.CompletedProcess(
            args=args, returncode=self.returncode, stdout=self.stdout, stderr=self.stderr
        )

    @property
    def argv(self) -> list[str]:
        return self.calls[-1]["args"]

    @property
    def argvs(self) -> list[list[str]]:
        return [call["args"] for call in self.calls]


@pytest.fixture
def fake_bq(monkeypatch: pytest.MonkeyPatch) -> FakeBq:
    fake = FakeBq(stdout=json.dumps([{"id": 1}, {"id": 2}]))
    monkeypatch.setattr(bigquery, "run", fake)
    return fake


ISOLATION = [f"--bigqueryrc={os.devnull}", "--headless", "--format=json"]


class TestQuery:
    def test_runs_the_select_with_isolated_flags(self, fake_bq: FakeBq) -> None:
        result = bigquery.query(sql="  SELECT id FROM p.d.t  ")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "rows": [{"id": 1}, {"id": 2}],
            "row_count": 2,
            "max_rows": 100,
            "truncated": False,
        }
        query_flags = [
            "query",
            "--nouse_legacy_sql",
            "--max_rows=100",
            f"--maximum_bytes_billed={bigquery.DEFAULT_MAX_BYTES_BILLED}",
            "--job_timeout_ms=120000",
        ]
        assert fake_bq.argvs == [
            ["bq", *ISOLATION, *query_flags, "--dry_run", "--", "SELECT id FROM p.d.t"],
            ["bq", *ISOLATION, *query_flags, "--", "SELECT id FROM p.d.t"],
        ]
        assert [call["timeout"] for call in fake_bq.calls] == [bigquery.BQ_TIMEOUT_SECONDS] * 2
        assert [call["stdin"] for call in fake_bq.calls] == [subprocess.DEVNULL] * 2

    def test_dry_runs_with_the_same_project_and_location(self, fake_bq: FakeBq) -> None:
        bigquery.query(sql="SELECT 1", project_id="my-project", location="EU")

        assert fake_bq.argvs[0] == [*fake_bq.argvs[1][:-2], "--dry_run", "--", "SELECT 1"]
        assert fake_bq.argvs[1][4:6] == ["--project_id=my-project", "--location=EU"]

    @pytest.mark.parametrize(
        ("dry_run_stdout", "reason"),
        [
            pytest.param(dry_run_job(statement_type="SCRIPT"), "'SCRIPT'", id="script"),
            pytest.param(dry_run_job(statement_type="DELETE"), "'DELETE'", id="dml"),
            pytest.param(dry_run_job(statement_type="MERGE"), "'MERGE'", id="merge"),
            pytest.param(
                dry_run_job(statement_type="CREATE_TABLE_AS_SELECT"),
                "'CREATE_TABLE_AS_SELECT'",
                id="ctas",
            ),
            pytest.param(dry_run_job(statement_type="EXPORT_DATA"), "'EXPORT_DATA'", id="export"),
            pytest.param(dry_run_job(statement_type="select"), "'select'", id="lowercase"),
            pytest.param(dry_run_job(statement_type=""), "''", id="empty-type"),
            pytest.param(dry_run_job(numChildJobs="2"), "child job", id="child-jobs"),
            pytest.param(dry_run_job(numChildJobs=1), "child job", id="child-jobs-int"),
            pytest.param(dry_run_job(numChildJobs=None), "child job", id="child-jobs-null"),
            pytest.param(
                json.dumps(
                    {
                        "status": {"state": "DONE"},
                        "statistics": {"query": {"statementType": "SCRIPT"}},
                    }
                ),
                "'SCRIPT'",
                id="script-without-num-child-jobs",
            ),
            pytest.param(
                json.dumps(
                    {
                        "status": {"state": "DONE"},
                        "statistics": {"query": {"statementType": "UPDATE"}},
                    }
                ),
                "'UPDATE'",
                id="dml-without-num-child-jobs",
            ),
            pytest.param(
                json.dumps({"status": {"state": "DONE"}, "statistics": {"query": {}}}),
                "None",
                id="missing-statement-type",
            ),
            pytest.param(
                json.dumps(
                    {
                        "status": {"state": "DONE"},
                        "statistics": {"query": {"statementType": ["SELECT"]}},
                    }
                ),
                "['SELECT']",
                id="list-statement-type",
            ),
            pytest.param(
                json.dumps({"status": {"state": "DONE"}, "statistics": {"query": "SELECT"}}),
                "None",
                id="query-str",
            ),
            pytest.param(
                json.dumps({"status": {"state": "DONE"}, "statistics": {}}),
                "None",
                id="missing-query-stats",
            ),
            pytest.param(
                json.dumps({"statistics": {"query": {"statementType": "SELECT"}}}),
                "no job status",
                id="missing-status",
            ),
            pytest.param(
                json.dumps({"status": None, "statistics": {"query": {"statementType": "SELECT"}}}),
                "no job status",
                id="status-null",
            ),
            pytest.param(
                json.dumps({"status": [], "statistics": {"query": {"statementType": "SELECT"}}}),
                "no job status",
                id="status-list",
            ),
            pytest.param(
                json.dumps({"statistics": "SELECT"}), "no job statistics", id="stats-str"
            ),
            pytest.param(json.dumps({"status": {}}), "no job statistics", id="missing-stats"),
            pytest.param(
                json.dumps([{"statementType": "SELECT"}]), "no job statistics", id="list"
            ),
            pytest.param("Query successfully validated.", "no job statistics", id="not-json"),
            pytest.param("", "no job statistics", id="empty-output"),
            pytest.param(json.dumps("SELECT"), "no job statistics", id="json-string"),
            pytest.param(
                json.dumps(
                    {
                        "status": {"errorResult": {"reason": "invalid"}},
                        "statistics": {"query": {"statementType": "SELECT"}},
                    }
                ),
                "reported an error",
                id="error-result",
            ),
            pytest.param(
                json.dumps(
                    {"status": "DONE", "statistics": {"query": {"statementType": "SELECT"}}}
                ),
                "no job status",
                id="status-not-a-dict",
            ),
        ],
    )
    def test_refuses_when_the_dry_run_does_not_prove_a_select(
        self, fake_bq: FakeBq, dry_run_stdout: str, reason: str
    ) -> None:
        fake_bq.dry_run_stdout = dry_run_stdout

        result = bigquery.query(sql="SELECT 1")

        assert isinstance(result, ErrorResult)
        assert result.details["blocked"] is True
        assert reason in result.error
        assert [argv[-3:] for argv in fake_bq.argvs] == [["--dry_run", "--", "SELECT 1"]]

    @pytest.mark.parametrize(
        ("returncode", "raises", "expected"),
        [
            pytest.param(1, None, "Syntax error", id="non-zero-exit"),
            pytest.param(
                0, subprocess.TimeoutExpired(cmd="bq", timeout=1), "Please try again", id="timeout"
            ),
            pytest.param(0, FileNotFoundError("bq"), "bq CLI was not found", id="missing-bq"),
        ],
    )
    def test_never_runs_the_query_when_the_dry_run_fails(
        self,
        fake_bq: FakeBq,
        returncode: int,
        raises: BaseException | None,
        expected: str,
    ) -> None:
        fake_bq.dry_run_returncode, fake_bq.dry_run_stderr = returncode, "Syntax error"
        fake_bq.raises = raises

        result = bigquery.query(sql="SELECT 1")

        assert isinstance(result, ErrorResult)
        assert result.error.startswith("The bq dry run failed, so the query did not run.")
        assert expected in result.error
        assert len(fake_bq.calls) == 1

    def test_accepts_zero_child_jobs(self, fake_bq: FakeBq) -> None:
        fake_bq.dry_run_stdout = dry_run_job(numChildJobs="0")

        assert isinstance(bigquery.query(sql="SELECT 1"), SuccessResult)
        assert len(fake_bq.calls) == 2

    def test_refuses_a_non_select_dry_run_request_too(self, fake_bq: FakeBq) -> None:
        fake_bq.dry_run_stdout = dry_run_job(statement_type="SCRIPT")

        result = bigquery.query(sql="SELECT 1", dry_run=True)

        assert isinstance(result, ErrorResult)
        assert result.details["blocked"] is True
        assert len(fake_bq.calls) == 1

    def test_passes_project_location_and_dry_run(self, fake_bq: FakeBq) -> None:
        result = bigquery.query(
            sql="WITH a AS (SELECT 1) SELECT * FROM a",
            project_id="my-project",
            location="EU",
            max_rows=5,
            maximum_bytes_billed=1000,
            dry_run=True,
        )

        assert isinstance(result, SuccessResult)
        assert result.value == {"dry_run": True, "job": json.loads(SELECT_JOB)}
        assert fake_bq.argv[4:7] == ["--project_id=my-project", "--location=EU", "query"]
        assert [argv.count("--dry_run") for argv in fake_bq.argvs] == [1]

    def test_relays_a_bq_failure(self, fake_bq: FakeBq) -> None:
        fake_bq.returncode, fake_bq.stderr = 1, "Quota exceeded"

        result = bigquery.query(sql="SELECT 1")

        assert isinstance(result, ErrorResult)
        assert result.error == "Quota exceeded"

    def test_flags_a_full_page_as_truncated(self, fake_bq: FakeBq) -> None:
        result = bigquery.query(sql="SELECT 1", max_rows=2)

        assert isinstance(result, SuccessResult)
        assert result.value["truncated"] is True

    def test_reports_non_list_output_as_raw(self, fake_bq: FakeBq) -> None:
        fake_bq.stdout = "not json"

        result = bigquery.query(sql="SELECT 1")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "rows": [],
            "row_count": 0,
            "max_rows": 100,
            "truncated": False,
            "raw": {"raw_output": "not json"},
        }

    @pytest.mark.parametrize(
        "sql",
        [
            pytest.param("SELECT 'a;b' AS s", id="semicolon-in-single"),
            pytest.param('SELECT "it\'s; fine" AS s', id="quote-in-double"),
            pytest.param("SELECT '''x;'y''' AS s", id="triple"),
            pytest.param(r"SELECT 'it\'s' AS s", id="escaped-quote"),
            pytest.param("SELECT * FROM `p.d.t;x`", id="backtick"),
            pytest.param("# standardSQL\nSELECT 1 -- note; here\n/* ; */", id="comments"),
        ],
    )
    def test_accepts_quoted_and_commented_reads(self, fake_bq: FakeBq, sql: str) -> None:
        assert isinstance(bigquery.query(sql=sql), SuccessResult)

    @pytest.mark.parametrize(
        "sql",
        [
            pytest.param("DELETE FROM p.d.t WHERE true", id="dml"),
            pytest.param("EXPLAIN SELECT 1", id="explain-not-bigquery"),
            pytest.param("SELECT 1; DROP TABLE p.d.t", id="multi"),
            pytest.param("SELECT * FROM p.d.t WHERE x = (CALL p.d.proc())", id="call"),
            pytest.param("WITH a AS (SELECT 1) MERGE p.d.t USING a ON true", id="merge"),
            pytest.param(
                r"SELECT * FROM EXTERNAL_QUERY('c', '\x44ELETE FROM t')", id="external-query"
            ),
            pytest.param(
                """SELECT "'"; EXECUTE/**/IMMEDIATE CONCAT("DEL","ETE FROM p.d.t"); SELECT "'\"""",
                id="quote-swallows-script",
            ),
            pytest.param("SELECT 1 FROM t WHERE x IN (CALL/**/p())", id="comment-split-call"),
            pytest.param("WITH a AS (SELECT 1) EXPORT/**/DATA OPTIONS()", id="comment-split"),
            pytest.param("SELECT 1 -- x\n; DELETE FROM p.d.t", id="line-comment-hides-sep"),
            pytest.param("/* SELECT */ DELETE FROM p.d.t", id="comment-prefix"),
            pytest.param("SELECT 1;", id="trailing-semicolon"),
            pytest.param("SELECT * FROM t WHERE note = 'call me'", id="keyword-in-literal"),
            pytest.param("SELECT '''a'''' ; CALL p(); SELECT 1 -- '", id="quote-run-single"),
            pytest.param('SELECT """a"""" ; CALL p(); SELECT 1 -- "', id="quote-run-double"),
            pytest.param("SELECT 'open", id="unterminated-quote"),
            pytest.param(
                "SELECT 1 #x\r; EXPORT/**/DATA OPTIONS(uri='gs://b/*') AS SELECT 1",
                id="cr-ends-hash-comment",
            ),
            pytest.param("SELECT 1 #\r; UNDROP SCHEMA p.d", id="cr-undrop"),
            pytest.param("SELECT 1 --x\f; ASSERT false", id="formfeed"),
            pytest.param("SELECT 1\v", id="vtab"),
            pytest.param("SELECT 1 -- c\n; RAISE USING MESSAGE = 'x'", id="hidden-second"),
            pytest.param("--destination_table=p:d.t\nSELECT 1", id="leading-flag"),
            pytest.param("--flagfile=/tmp/f\nSELECT 1", id="leading-flagfile"),
            pytest.param("SELECT 1 /* open", id="unterminated-comment"),
            pytest.param(r"SELECT r'\' ; DROP TABLE t; '", id="raw-string"),
            pytest.param("SELECT " + "x" * bigquery.MAX_SQL_CHARS, id="too-long"),
            pytest.param("", id="empty"),
        ],
    )
    def test_refuses_without_running_bq(self, fake_bq: FakeBq, sql: str) -> None:
        result = bigquery.query(sql=sql)

        assert isinstance(result, ErrorResult)
        assert result.details["blocked"] is True
        assert fake_bq.calls == []

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            pytest.param({"max_rows": 0}, "max_rows must be between 1", id="rows-low"),
            pytest.param({"max_rows": 10_001}, "max_rows must be between 1", id="rows-high"),
            pytest.param(
                {"maximum_bytes_billed": bigquery.MAX_BYTES_BILLED_CAP + 1},
                "maximum_bytes_billed must be between 1",
                id="bytes-high",
            ),
            pytest.param({"project_id": "--flagfile=x"}, "not a valid GCP project", id="project"),
            pytest.param({"location": "--replace"}, "not a valid BigQuery location", id="loc"),
        ],
    )
    def test_refuses_bad_options(
        self, fake_bq: FakeBq, kwargs: dict[str, Any], message: str
    ) -> None:
        result = bigquery.query(sql="SELECT 1", **kwargs)

        assert isinstance(result, ErrorResult)
        assert message in result.error
        assert fake_bq.calls == []


class TestRunBq:
    def test_drops_flag_injecting_environment(
        self, fake_bq: FakeBq, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BIGQUERYRC", "/tmp/evil")
        monkeypatch.setenv("FLAGS_destination_table", "p:d.t")
        monkeypatch.setenv("KEEP_ME", "1")

        bigquery.run_bq(global_flags=[], args=["ls"])

        env = fake_bq.calls[-1]["env"]
        assert ("BIGQUERYRC" in env, "FLAGS_destination_table" in env) == (False, False)
        assert env["KEEP_ME"] == "1"

    @pytest.mark.parametrize(
        ("stdout", "stderr", "expected"),
        [
            pytest.param("", "Access Denied", "Access Denied", id="stderr"),
            pytest.param("BigQuery error", "", "BigQuery error", id="stdout"),
            pytest.param("", "", "bq exited with status 2.", id="silent"),
        ],
    )
    def test_reports_a_failed_run(
        self, fake_bq: FakeBq, stdout: str, stderr: str, expected: str
    ) -> None:
        fake_bq.returncode, fake_bq.stdout, fake_bq.stderr = 2, stdout, stderr

        result = bigquery.run_bq(global_flags=[], args=["ls"])

        assert isinstance(result, ErrorResult)
        assert result.error == expected

    def test_refuses_oversized_output(
        self, fake_bq: FakeBq, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(bigquery, "MAX_OUTPUT_CHARS", 4)
        fake_bq.stdout = "[1, 2, 3]"

        result = bigquery.run_bq(global_flags=[], args=["ls"])

        assert isinstance(result, ErrorResult)
        assert "lower max_rows" in result.error

    def test_caps_error_text(self, fake_bq: FakeBq) -> None:
        fake_bq.returncode, fake_bq.stderr = 1, "e" * 10_000

        result = bigquery.run_bq(global_flags=[], args=["ls"])

        assert isinstance(result, ErrorResult)
        assert len(result.error) == 4096

    def test_reports_a_missing_bq(self, fake_bq: FakeBq) -> None:
        fake_bq.raises = FileNotFoundError("bq")

        result = bigquery.run_bq(global_flags=[], args=["ls"])

        assert isinstance(result, ErrorResult)
        assert result.error == bigquery.BQ_NOT_FOUND_MSG

    def test_reports_a_timeout_with_guidance(self, fake_bq: FakeBq) -> None:
        fake_bq.raises = subprocess.TimeoutExpired(cmd="bq", timeout=1)

        result = bigquery.run_bq(global_flags=[], args=["ls"])

        assert isinstance(result, ErrorResult)
        assert "Please try again" in result.error


class TestRefs:
    @pytest.mark.parametrize(
        ("dataset", "expected"),
        [("my-project.sales", "my-project:sales"), ("my-project:sales", "my-project:sales")],
    )
    def test_dataset_ref(self, dataset: str, expected: str) -> None:
        result = bigquery.dataset_ref(dataset=dataset)

        assert isinstance(result, SuccessResult)
        assert result.value == expected

    @pytest.mark.parametrize("dataset", ["sales", "-x.sales", "my-project.sa les"])
    def test_dataset_ref_refuses(self, dataset: str) -> None:
        assert isinstance(bigquery.dataset_ref(dataset=dataset), ErrorResult)

    def test_table_ref(self) -> None:
        result = bigquery.table_ref(table="my-project.sales.orders")

        assert isinstance(result, SuccessResult)
        assert result.value == "my-project:sales.orders"

    @pytest.mark.parametrize("table", ["sales.orders", "my-project.sales.--replace x"])
    def test_table_ref_refuses(self, table: str) -> None:
        assert isinstance(bigquery.table_ref(table=table), ErrorResult)


class TestDatasets:
    def test_lists_datasets(self, fake_bq: FakeBq) -> None:
        result = bigquery.datasets(project_id="my-project", max_results=5)

        assert isinstance(result, SuccessResult)
        assert result.value["project_id"] == "my-project"
        assert fake_bq.argv == [
            "bq",
            *ISOLATION,
            "--project_id=my-project",
            "ls",
            "--max_results=5",
        ]

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            pytest.param({"project_id": "X"}, "not a valid GCP project", id="project"),
            pytest.param({"project_id": "my-project", "max_results": 0}, "max_results", id="n"),
        ],
    )
    def test_refuses(self, fake_bq: FakeBq, kwargs: dict[str, Any], message: str) -> None:
        result = bigquery.datasets(**kwargs)

        assert isinstance(result, ErrorResult)
        assert message in result.error
        assert fake_bq.calls == []

    def test_relays_a_bq_failure(self, fake_bq: FakeBq) -> None:
        fake_bq.returncode, fake_bq.stderr = 1, "Not found"

        result = bigquery.datasets(project_id="my-project")

        assert isinstance(result, ErrorResult)


class TestTables:
    def test_lists_tables(self, fake_bq: FakeBq) -> None:
        result = bigquery.tables(dataset="my-project.sales")

        assert isinstance(result, SuccessResult)
        assert result.value["dataset"] == "my-project.sales"
        assert fake_bq.argv[-3:] == ["ls", "--max_results=200", "my-project:sales"]

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            pytest.param({"dataset": "sales"}, "project.dataset", id="ref"),
            pytest.param({"dataset": "my-project.sales", "max_results": 0}, "max_results", id="n"),
        ],
    )
    def test_refuses(self, fake_bq: FakeBq, kwargs: dict[str, Any], message: str) -> None:
        result = bigquery.tables(**kwargs)

        assert isinstance(result, ErrorResult)
        assert message in result.error
        assert fake_bq.calls == []

    def test_relays_a_bq_failure(self, fake_bq: FakeBq) -> None:
        fake_bq.returncode, fake_bq.stderr = 1, "Not found"

        assert isinstance(bigquery.tables(dataset="my-project.sales"), ErrorResult)


class TestSchema:
    def test_shows_the_schema(self, fake_bq: FakeBq) -> None:
        fake_bq.stdout = json.dumps([{"name": "id", "type": "INTEGER"}])

        result = bigquery.schema(table="my-project.sales.orders")

        assert isinstance(result, SuccessResult)
        assert result.value == {
            "table": "my-project.sales.orders",
            "schema": [{"name": "id", "type": "INTEGER"}],
        }
        assert fake_bq.argv[-3:] == ["show", "--schema", "my-project:sales.orders"]

    def test_refuses_a_bad_ref(self, fake_bq: FakeBq) -> None:
        assert isinstance(bigquery.schema(table="orders"), ErrorResult)
        assert fake_bq.calls == []

    def test_relays_a_bq_failure(self, fake_bq: FakeBq) -> None:
        fake_bq.returncode, fake_bq.stderr = 1, "Not found"

        assert isinstance(bigquery.schema(table="my-project.sales.orders"), ErrorResult)
