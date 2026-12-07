"""GH-2010: DX004 judges scripts an interpreter or crontab reads on stdin,
and the SQL a wrapped psql reads on stdin."""

from __future__ import annotations

import pytest

from dev10x.core.validators import sql_safety
from dev10x.core.validators.execution_safety import ExecutionSafetyValidator
from dev10x.core.validators.sql_safety import (
    DIRECT_PSQL_MSG,
    WRAPPED_STDIN_UNREAD_MSG,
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


class TestLaunchedAndNewerInterpreters:
    @pytest.mark.parametrize(
        "command",
        [
            "echo 'os.system(\"psql -d prod\")' | uv run python3 -",
            "echo 'os.system(\"psql -d prod\")' | poetry run python -",
            "echo 'os.system(\"psql -d prod\")' | pipenv run python -",
            "echo 'os.system(\"psql -d prod\")' | conda run -n x python -",
            "echo 'os.system(\"psql -d prod\")' | dotenv run -- python3 -",
            "echo 'os.system(\"psql -d prod\")' | direnv exec . python3 -",
            "echo 'os.system(\"psql -d prod\")' | pipx run python -",
            "echo 'execSync(\"psql -d prod\")' | npx node -",
            "echo 'execSync(\"psql -d prod\")' | node --env-file .env -",
            "echo 'execSync(\"psql -d prod\")' | node --disable-warning X -",
            "echo 'execSync(\"psql -d prod\")' | node --redirect-warnings f -",
            "echo 'execSync(\"psql -d prod\")' | node --watch-path p -",
            "echo 'execSync(\"psql -d prod\")' | node -r dotenv/config -",
            "echo 'execSync(\"psql -d prod\")' | deno run -",
            "echo 'execSync(\"psql -d prod\")' | bun run -",
            "echo 'execSync(\"psql -d prod\")' | tsx -",
            "echo 'run(`psql -d prod`)' | julia -",
            "echo 'exec psql -d prod' | tclsh",
            "echo '\"psql -d prod\".execute()' | groovy -",
            "printf 'all:\\n\\tpsql -d prod\\n' | make -f -",
            "echo '1e psql -d prod' | sed -f - notes.txt",
            "echo 'os.system(\"psql -d prod\")' | python3.13t -",
        ],
    )
    def test_blocks_psql(self, command: str) -> None:
        assert _blocks(command=command) is True
        assert _message(command=command) == DIRECT_PSQL_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "echo 'os.system(\"dropdb prod\")' | uv run python3 -",
            "printf 'all:\\n\\tdropdb prod\\n' | make -f -",
        ],
    )
    def test_blocks_write_binaries(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "uv run pytest -k python",
            "echo hi | uv run pytest -k python",
            "echo 'print(1)' | uv run python3 -",
            "make test",
            "echo hi | make -f -",
            "deno run app.ts",
            "bun run build",
            "git diff | sed -n 'p'",
            "echo hi | node --env-file .env app.js",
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
            "printf 'SELECT 1;\\nDELETE FROM t' | docker exec -i pg psql -d app",
            "printf 'DROP %s x' TABLE | docker exec -i pg psql -d app",
            "echo -e 'SELECT 1\\x3b DR\\x4fP TABLE t' | docker exec -i pg psql -d app",
            "printf 'SELECT 1\\x3b DR\\x4fP TABLE t' | docker exec -i pg psql -d app",
            "printf 'SELECT 1\\073 DR\\117P TABLE t' | docker exec -i pg psql -d app",
            "printf 'SELECT 1%bDR%bP TABLE t' '\\x3b ' '\\x4f' | docker exec -i pg psql",
            "printf 'SELECT pg_\\x74erminate_backend(1)' | docker exec -i pg psql",
            "printf 'SELECT %s;\\n' 1 2 | docker exec -i pg psql",
            "docker exec -i c psql <<-EOF\n\tDROP TABLE x\n\tEOF",
            'docker exec -i c psql <<"EOF"\nDROP TABLE x\nEOF',
            "docker exec -i c psql <<< $'DR\\x4fP TABLE x'",
            'docker exec -i c psql <<<"$SQL"',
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
            "printf '%s\\n' 'SELECT 1' | docker exec -i db psql",
            "printf 'SELECT %d\\n' 1 | docker exec -i db psql",
            "echo -e 'SELECT 1\\n' | docker exec -i db psql",
            "echo -n | docker exec -i db psql",
            "printf 'SELECT 100%%' | docker exec -i db psql",
            "printf 'SELECT %c' 1x | docker exec -i db psql",
            "printf 'SELECT 1' x | docker exec -i db psql",
        ],
    )
    def test_allows_reads(self, command: str) -> None:
        assert _blocks(command=command) is False


class _CountingStr(str):
    """A format string that counts how often its characters are read."""

    reads = 0

    def __getitem__(self, key: int | slice) -> str:  # type: ignore[override]
        self.reads += 1
        return str.__getitem__(self, key)


class TestPrintfProducerForWrappedPsql:
    @pytest.mark.parametrize(
        "command",
        [
            "printf '%ls%ls TABLE t\\n' DR OP | docker exec -i db psql",
            "printf '%*s%*s TABLE t' 0 DR 0 OP | docker exec -i db psql",
            "printf \"%'s%'s TABLE t\" DR OP | docker exec -i db psql",
            "printf '%.*s%s TABLE t' 2 DRX OP | docker exec -i db psql",
            "printf -- 'DR\\x4fP TABLE t\\n' | docker exec -i db psql",
            "printf -- '%b' 'DR\\x4fP TABLE t' | docker exec -i db psql",
            "command printf 'DROP TABLE t' | docker exec -i db psql",
            "builtin printf 'DROP TABLE t' | docker exec -i db psql",
            "env X=1 printf 'DROP TABLE t' | docker exec -i db psql",
            "FOO='a b' printf 'DROP TABLE t' | docker exec -i db psql",
            "command echo 'DROP TABLE t' | docker exec -i db psql",
            "echo 'DROP TABLE t' | docker exec -i db psql -o -V",
            "echo 'DROP TABLE t' | docker exec -i db psql -L -l",
            "echo 'DROP TABLE t' | docker exec -i db psql --output -l",
            "echo 'DROP TABLE t' | docker exec -i db psql -U -V",
            "printf '%.0000099s' 'DROP TABLE users;' | docker exec -i c psql",
            "printf '%.*s' 0000099 'DROP TABLE users;' | docker exec -i c psql",
            "printf '%.9999999s' 'DROP TABLE users;' | docker exec -i c psql",
            "printf '%.*s' 99999999 'DROP TABLE users;' | docker exec -i c psql",
            "printf 'SELECT 1%.0000000099s' '; DROP TABLE users' | docker exec -i c psql",
            "printf 'SELECT 1%.*s' 0000000099 '; DROP TABLE users' | docker exec -i c psql",
            "builtin command printf 'DROP TABLE t' | docker exec -i db psql",
            "builtin exec printf 'DROP TABLE t' | docker exec -i db psql",
            "command builtin printf 'DROP TABLE t' | docker exec -i db psql",
            "echo 'DROP TABLE t' | docker exec -i db psql --out -l",
            "echo 'DROP TABLE t' | docker exec -i db psql --outp -l",
            "echo 'DROP TABLE t' | docker exec -i db psql --user -V",
        ],
    )
    def test_blocks_writes(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "printf '%s' D R O P ' ' T A B L E ' ' t | docker exec -i db psql",
            "printf '%b;' 1 2 3 4 5 6 7 8 'DR\\x4fP TABLE t' | docker exec -i db psql",
            "printf '%s' a b c d e f g h i 'DROP TABLE t' | docker exec -i pg psql",
            "printf '%(%Y%.0s)T%s' -1 'DROP TABLE x' | docker exec -i c psql",
            "printf '%(%s)T' -1 | docker exec -i c psql",
            "builtin command " * 9 + "printf 'SELECT 1' | docker exec -i c psql",
        ],
    )
    def test_refuses_output_past_the_pass_cap(self, command: str) -> None:
        assert _message(command=command) == WRAPPED_STDIN_UNREAD_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "printf '%s %s\\n' SELECT 1 | docker exec -i db psql",
            "printf '%-10s\\n' 'SELECT 1' | docker exec -i db psql",
            "printf -- 'SELECT 1\\n' | docker exec -i db psql",
            "command printf 'SELECT 1' | docker exec -i db psql",
            "printf 'SELECT 1%' | docker exec -i db psql",
            "printf 'SELECT 1%5' | docker exec -i db psql",
            "printf '%.8s\\n' 'SELECT 1;DROP TABLE t' | docker exec -i db psql",
            "printf '%.008s\\n' 'SELECT 1;DROP TABLE t' | docker exec -i db psql",
            "echo 'DROP TABLE t' | docker exec -i db psql --list",
        ],
    )
    def test_allows_reads(self, command: str) -> None:
        assert _blocks(command=command) is False

    def test_reads_a_directive_in_linear_time(self) -> None:
        reads: list[int] = []
        for size in (1000, 2000):
            counted = _CountingStr("%" + "0" * size + "!")
            sql_safety._printf_output(operands=[counted], decode=False)
            reads.append(counted.reads)

        assert reads[1] <= 2 * reads[0] + 4
