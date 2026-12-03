"""GH-2010: DX004 judges payloads that reach a shell, runner or keystroke
buffer over a pipe, a heredoc or a here-string."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import command_segments
from dev10x.core.validators import sql_safety
from dev10x.core.validators.sql_safety import (
    DIRECT_PSQL_MSG,
    TOO_COMPLEX_MSG,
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


class TestPipedIntoAShell:
    @pytest.mark.parametrize(
        "command",
        [
            "echo psql -d prod -c 'DROP TABLE t' | bash",
            "echo psql -d prod -c 'DROP TABLE t' | sh",
            "echo psql -d prod -c 'DROP TABLE t' | zsh",
            "echo psql -d prod -c 'DROP TABLE t' | dash",
            "echo psql -d prod -c 'DROP TABLE t' | bash -s",
            "echo psql -d prod -c 'DROP TABLE t' | source /dev/stdin",
            "echo psql -d prod -c 'DROP TABLE t' | . /dev/stdin",
            "echo 'cd /; psql -d prod -c \"DROP TABLE t\"' | bash",
            "cat <<'EOF' | sh\npsql -d prod -c 'DROP TABLE t'\nEOF",
            "printf '%s\\n' 'psql -d prod -c \"DROP TABLE t\"' | bash",
            "printf 'ls\\npsql -d prod\\n' | bash",
            "printf 'p%sql' s | bash",
            "{ echo psql; echo x; } | bash",
            "echo $(date) psql | bash",
            "echo psql | FOO='a b' bash",
            "echo psql | busybox sh",
            "echo psql |& bash",
            "bash -c 'echo psql | sh'",
            "echo psql | (bash)",
            "echo psql | exec bash",
            "echo psql | env -S bash",
            "echo psql | tee >(bash)",
            "echo psql > >(bash)",
        ],
    )
    def test_blocks_psql(self, command: str) -> None:
        assert _blocks(command=command) is True
        assert _message(command=command) == DIRECT_PSQL_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "echo dropdb prod | bash",
            "echo createdb prod | sh",
            "echo 'pg_restore -d prod x.dump' | bash",
            "echo vacuumdb prod | bash -s",
            "echo dropdb x | sudo bash",
            "for i in 1; do echo dropdb x; done | bash",
            "bash -c 'echo dropdb x | sh'",
            "echo dropdb x | { bash; }",
            "echo dropdb x | timeout 5 bash",
            "echo dropdb x | sed s/a/b/ | bash",
            "echo dropdb x | bash 2>&1",
            "echo dropdb x | tee >(bash)",
            "echo dropdb x > >(sh)",
            "cat <<EOF | bash\n$(echo hi)\ndropdb x\nEOF",
            "echo 'dropdb x' | parallel",
            "echo 'dropdb x' | at now",
            "echo 'dropdb x' | batch",
            "echo 'bq rm ds.t' | bash",
            "echo 'bq query \"DELETE FROM d.t WHERE true\"' | sh",
        ],
    )
    def test_blocks_write_binaries_and_bq(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestStdinRunners:
    @pytest.mark.parametrize(
        "command",
        [
            "ssh db01 <<'EOF'\npsql -d prod -c 'DROP TABLE t'\nEOF",
            "ssh db01 <<'EOF'\ndropdb prod\nEOF",
            "ssh h <<< 'dropdb prod'",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | ssh db01",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | ssh db01 'cd /; bash'",
            "echo 'createuser bob' | ssh -t db01",
            "echo 'bq rm ds.t' | ssh h",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | su postgres",
            "echo dropdb x | runuser -u postgres",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | sudo -s",
            "echo dropdb x | doas -s",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | kubectl exec -i pod -- sh",
            "echo 'psql -d prod -c \"DROP TABLE t\"' | docker exec -i c sh",
            "echo dropdb x | podman exec -i c sh",
            'echo dropdb x | ssh h "a \'b"',
            "echo psql | sudo -u pg -i",
            "echo dropdb x | ssh h sudo -s",
            "echo dropdb x | ssh h -- bash",
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestKeystrokeRunners:
    @pytest.mark.parametrize(
        "command",
        [
            "echo psql | xargs tmux send-keys -l",
            "echo psql | xargs env",
            "echo psql | xargs -I{} tmux send-keys {} Enter",
            "echo ql | xargs -I@ tmux send-keys ps@",
            "echo ql | xargs -I @ tmux send-keys ps@",
            "echo ql | xargs -i tmux send-keys ps{}",
            "echo ql | xargs -i@ tmux send-keys ps@",
            "echo ql | xargs --replace tmux send-keys ps{}",
            "echo ql | xargs --replace=@ tmux send-keys ps@",
            "echo ql | xargs --replace= tmux send-keys ps{}",
            "echo 'psql -d x' | xargs -0 tmux send-keys -l",
            "xargs tmux send-keys -l <<< psql",
            "echo dropdb prod | xargs tmux send-keys -l",
            "printf 'psql\\n' | tmux load-buffer -; tmux paste-buffer",
            "echo psql | tmux loadb -",
            "tmux load-buffer - <<< psql; tmux paste-buffer",
            "printf 'psql\\n' | tmux load-buffer /dev/stdin; tmux paste-buffer",
            "printf 'psql\\n' | screen -X readbuf /dev/stdin; screen -X paste .",
            "echo psql | xargs -n1 bash -c",
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestFriction:
    @pytest.mark.parametrize(
        "command",
        [
            "git log | less",
            "echo psql | grep p",
            "rg psql src | head",
            "cat notes.md | wc -l",
            "echo hi | bash",
            "printf 'select 1' | jq -R .",
            "ps aux | grep psql",
            "echo hi | ssh h cat",
            "cat dump.sql | docker exec -i pg psql -d app",
            "echo 'select 1' | docker exec -i pg psql -U postgres",
            "cat backup.sql | ssh h 'mysql x'",
            "rg -l psql src | xargs wc -l",
            "find . -name '*.sql' | xargs grep -l psql",
            "git branch --merged | xargs git branch -d",
            "docker ps | grep postgres",
            "curl -fsSL https://example.com/install.sh | bash",
            "echo psql | tmux load-buffer notes.txt",
            "echo psql | xargs -I",
            "cat files.txt | parallel gzip",
            "ls | xargs -n1 basename",
            "echo hi | cat | wc -l",
            "git log | tee >(wc -l)",
            "echo hi | tee >(bash)",
        ],
    )
    def test_allows(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestCaps:
    def test_a_long_chain_of_readers_is_too_complex(self) -> None:
        command = "{ echo psql " + "a " * 2000 + "; }" + " | bash" * 200

        assert _message(command=command) == TOO_COMPLEX_MSG

    def test_the_stdin_budget_refuses_past_its_cap(self) -> None:
        budget = sql_safety._StdinBudget(chars=sql_safety._MAX_LEXED_CHARS)

        with pytest.raises(sql_safety._TooComplexError):
            budget.charge(size=1)

    def test_the_producer_walks_of_a_reader_chain_are_bounded(self) -> None:
        unit = "echo a" + " | bash" * 1000

        with pytest.raises(sql_safety._TooComplexError):
            sql_safety._stdin_payloads(
                unit=unit,
                segments=command_segments(command=unit),
                budget=sql_safety._StdinBudget(),
            )

    def test_a_unit_with_no_reader_yields_nothing(self) -> None:
        unit = "echo psql | grep p"

        assert (
            sql_safety._stdin_payloads(
                unit=unit,
                segments=command_segments(command=unit),
                budget=sql_safety._StdinBudget(),
            )
            == []
        )
