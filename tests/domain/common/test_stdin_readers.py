"""GH-2010: which segments run their stdin, and what feeds it."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import (
    CommandTooComplexError,
    command_segments,
    inline_stdin_texts,
    reads_stdin_script,
    stdin_producer_range,
    xargs_command,
)


class TestReadsStdinScript:
    @pytest.mark.parametrize(
        "parts",
        [
            ["bash"],
            ["sh", "-s"],
            ["source", "/dev/stdin"],
            [".", "/dev/stdin"],
            ["sudo", "-s"],
            ["doas"],
            ["ssh", "db01"],
            ["ssh", "-t", "db01"],
            ["ssh", "db01", "cd /; bash"],
            ["ssh", "db01", "a 'b"],
            ["su", "postgres"],
            ["runuser", "-u", "postgres"],
            ["su", "-c", "bash", "postgres"],
            ["docker", "exec", "-i", "c", "sh"],
            ["kubectl", "exec", "-i", "pod", "--", "bash"],
            ["tmux", "load-buffer", "-"],
            ["tmux", "loadb", "-"],
            ["tmux", "load-buffer", "/dev/stdin"],
            ["screen", "-X", "readbuf", "/dev/stdin"],
            ["at", "now"],
            ["batch"],
            ["parallel"],
        ],
    )
    def test_true(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is True

    @pytest.mark.parametrize(
        "parts",
        [
            ["less"],
            ["env"],
            ["ssh", "h", "cat"],
            ["ssh", "h", "mysql x"],
            ["su", "-c", "cat", "postgres"],
            ["docker", "exec", "-i", "pg", "psql", "-d", "app"],
            ["docker", "ps"],
            ["tmux", "load-buffer", "notes.txt"],
            ["tmux", "send-keys", "-"],
            ["screen", "-X", "readbuf", "/tmp/payload"],
            ["screen", "-X", "paste", "-"],
        ],
    )
    def test_false(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is False

    def test_nested_runners_past_the_budget_raise(self) -> None:
        parts = ["ssh", "h"] * 2000 + ["cat"]

        with pytest.raises(CommandTooComplexError):
            reads_stdin_script(parts=parts)


class TestXargsCommand:
    @pytest.mark.parametrize(
        ("parts", "expected"),
        [
            (["xargs"], (["echo"], "")),
            (["xargs", "tmux", "send-keys", "-l"], (["tmux", "send-keys", "-l"], "")),
            (["xargs", "-0", "env"], (["env"], "")),
            (["xargs", "-I", "@", "tmux", "send-keys", "@"], (["tmux", "send-keys", "@"], "@")),
            (["xargs", "-I@", "tmux"], (["tmux"], "@")),
            (["xargs", "-i", "tmux"], (["tmux"], "{}")),
            (["xargs", "-i@", "tmux"], (["tmux"], "@")),
            (["xargs", "--replace", "tmux"], (["tmux"], "{}")),
            (["xargs", "--replace=@", "tmux"], (["tmux"], "@")),
            (["xargs", "--replace=", "tmux"], (["tmux"], "{}")),
            (["xargs", "-I"], (["echo"], "")),
            (["xargs", "tmux", "send-keys", "-i"], (["tmux", "send-keys", "-i"], "")),
            (["sudo", "xargs", "tmux"], (["tmux"], "")),
            (["xargs", "sudo", "tmux"], (["sudo", "tmux"], "")),
        ],
    )
    def test_reads_the_command(self, parts: list[str], expected: tuple[list[str], str]) -> None:
        assert xargs_command(parts=parts) == expected

    def test_none_without_xargs(self) -> None:
        assert xargs_command(parts=["tmux", "send-keys"]) is None


class TestStdinProducerRange:
    @pytest.mark.parametrize(
        ("command", "index", "expected"),
        [
            ("echo a | bash", 1, [0]),
            ("ls; echo a | grep b | bash", 3, [1, 2]),
            ("echo $(date) psql | bash", 2, [0, 1]),
            ("ls; { echo a; echo b; } | bash", 3, [0, 1, 2]),
            ("for i in 1; do echo a; done | bash", 2, [0, 1]),
            ("echo a; bash", 1, []),
            ("echo a | tee >(bash)", 2, [0, 1]),
        ],
    )
    def test_reads_back_to_the_pipeline_start(
        self, command: str, index: int, expected: list[int]
    ) -> None:
        segments = command_segments(command=command)

        assert list(stdin_producer_range(segments=segments, index=index, command=command)) == (
            expected
        )


class TestInlineStdinTexts:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("ssh h <<< 'dropdb x'", ["dropdb x"]),
            ("ssh h <<'EOF'\ndropdb x\nEOF", ["dropdb x"]),
            ("ssh h < f", []),
        ],
    )
    def test_reads_heredocs_and_here_strings(self, command: str, expected: list[str]) -> None:
        (segment,) = command_segments(command=command)

        assert inline_stdin_texts(segment=segment) == expected
