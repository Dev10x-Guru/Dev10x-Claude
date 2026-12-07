"""GH-2010: DX004 judges scripts an interpreter or crontab reads on stdin,
and the SQL a wrapped psql reads on stdin."""

from __future__ import annotations

import pytest

from dev10x.core.validators.execution_safety import ExecutionSafetyValidator
from dev10x.core.validators.sql_safety import (
    DIRECT_PSQL_MSG,
    WRAPPED_WRITE_HINT,
    SqlSafetyValidator,
)
from tests.fakers import BashHookInputFaker


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


def _message(*, command: str) -> str | None:
    result = SqlSafetyValidator().validate(inp=BashHookInputFaker.build(command=command))
    return getattr(result, "message", None)


class TestInterpreterReadsItsScriptOnStdin:
    @pytest.mark.parametrize(
        "command",
        [
            'echo "import os; os.system(\'psql -d prod -c \\"DROP TABLE t\\"\')" | python3 -',
            "echo \"import os; os.system('psql -d prod')\" | python3",
            "echo \"import os; os.system('psql -d prod')\" | /usr/bin/python3.12 -",
            "printf 'import os\\nos.system(\"p%sql -d prod\")\\n' s | python3 -",
            "python3 - <<'EOF'\nimport os\nos.system(\"psql -d prod -c 'DROP TABLE t'\")\nEOF",
            "python3 <<< 'import os; os.system(\"psql -d prod\")'",
            "echo 'system(\"psql -d prod\")' | perl",
            "echo 'system(\"psql -d prod\")' | perl -",
            'echo \'require("child_process").execSync("psql -d prod")\' | node',
            'echo \'require("child_process").execSync("psql -d prod")\' | node -',
            "echo 'system(\"psql -d prod\")' | ruby -",
            "echo 'BEGIN { system(\"psql -d prod\") }' | awk -f - data.txt",
            "echo 'BEGIN { system(\"psql -d prod\") }' | awk -f /dev/stdin",
            "echo '<?php system(\"psql -d prod\");' | php",
            "echo 'os.execute(\"psql -d prod\")' | lua -",
            "echo 'system(\"psql -d prod\")' | Rscript -",
            "echo 'os.system(\"psql -d prod\")' | sudo -u app python3 -",
            "echo '* * * * * psql -d prod -c \"DROP TABLE t\"' | crontab -",
            "crontab - <<'EOF'\n0 * * * * psql -d prod -c 'DROP TABLE t'\nEOF",
        ],
    )
    def test_blocks_psql(self, command: str) -> None:
        assert _blocks(command=command) is True
        assert _message(command=command) == DIRECT_PSQL_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "echo 'import os; os.system(\"dropdb prod\")' | python3 -",
            "echo 'system(\"createdb prod\")' | perl",
            "echo 'BEGIN { system(\"dropdb prod\") }' | gawk -f -",
            "(crontab -l; echo '* * * * * dropdb prod') | crontab -",
            "echo '* * * * * bq rm -f p:d.t' | crontab -",
            "echo 'system(\"bq rm -f p:d.t\")' | ruby",
        ],
    )
    def test_blocks_write_binaries_and_bq(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            'python3 -c "import os; os.system(\'psql -d prod -c \\"DROP TABLE t\\"\')"',
            "python3 -c 'import os; os.system(\"dropdb prod\")'",
            "echo hi | python3 -c 'import os; os.system(\"psql\")'",
        ],
    )
    def test_leaves_inline_python_to_dx003(self, command: str) -> None:
        inp = BashHookInputFaker.build(command=command)

        assert ExecutionSafetyValidator().validate(inp=inp) is not None

    @pytest.mark.parametrize(
        "command",
        [
            "python3 - <<'EOF'\nprint('hi')\nEOF",
            "echo 'print(1)' | python3 -",
            "cat script.awk | awk -f - data.txt",
            "crontab -l",
            "crontab -l | grep backup",
            "git log | python3 -c 'import sys; print(1)'",
            "cat data.json | python3 -m json.tool",
            "cat notes.txt | perl -ne 'print'",
            "cat notes.txt | awk '{print $1}'",
            "echo hi | node script.js",
            "echo 'puts 1' | ruby -",
        ],
    )
    def test_allows_harmless_forms(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestWrappedPsqlReadsSqlOnStdin:
    @pytest.mark.parametrize(
        "command",
        [
            "op run -- psql -d prod <<< 'DROP TABLE x'",
            "docker exec -i c psql -d prod <<< 'DROP TABLE x'",
            "docker exec -i c psql -d prod <<'EOF'\nDROP TABLE x;\nEOF",
            "echo 'DROP TABLE x' | docker exec -i c psql -d prod",
            "printf 'DELETE FROM users' | op run -- psql",
            "cat <<'EOF' | docker exec -i c psql\nTRUNCATE users\nEOF",
            "docker exec -i c psql -d prod < <(echo 'DROP TABLE x')",
            "echo -n 'DROP TABLE x' | docker exec -i c psql",
            "printf '%s' 'DROP TABLE x' | docker exec -i c psql",
            "cat <<< 'DROP TABLE x' | docker exec -i c psql",
        ],
    )
    def test_blocks_visible_writes(self, command: str) -> None:
        assert _blocks(command=command) is True
        assert WRAPPED_WRITE_HINT in (_message(command=command) or "")

    @pytest.mark.parametrize(
        "command",
        [
            "docker exec c psql < drop.sql",
            "docker exec -i c psql -d prod 0< drop.sql",
            "op run -- psql -d prod < drop.sql",
            "cat drop.sql | docker exec -i c psql -d prod",
            "date | docker exec -i c psql -d prod",
        ],
    )
    def test_leaves_file_content_unread(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "docker exec db psql -c 'select 1'",
            "docker exec -i db psql <<< 'select 1'",
            "echo 'select 1' | docker exec -i db psql",
            "echo -n 'select 1' | docker exec -i db psql",
            "docker exec -i db psql -d app <<'EOF'\nSELECT count(*) FROM users\nEOF",
            "docker exec -i db psql -c 'select 1' <<< 'DROP TABLE x'",
            "docker exec -i db psql -l <<< 'DROP TABLE x'",
            "docker exec -i db psql -tl <<< 'DROP TABLE x'",
            "docker exec -i db psql --version <<< 'DROP TABLE x'",
            "docker exec -i db psql < /dev/null",
            "op run -- psql -d app <<< 'SELECT 1'",
        ],
    )
    def test_allows_reads(self, command: str) -> None:
        assert _blocks(command=command) is False
