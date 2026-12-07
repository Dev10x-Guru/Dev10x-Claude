"""GH-2010: which segments run their stdin, and what feeds it."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import (
    CommandTooComplexError,
    command_segments,
    inline_stdin_texts,
    interpreter_reads_stdin,
    reads_stdin_script,
    stdin_producer_range,
    stdin_producers,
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
            ["sshpass", "-p", "pw", "ssh", "h"],
            ["autossh", "-M", "0", "h"],
            ["machinectl", "shell", "h", "/bin/bash"],
            ["script", "-c", "bash"],
            ["script", "-cbash"],
            ["socat", "-", "exec:bash -i,pty"],
            ["nc", "-lvc", "sh"],
            ["ssh", "h", "$SHELL"],
        ],
    )
    def test_true(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is True

    @pytest.mark.parametrize(
        "parts",
        [
            ["python3"],
            ["python3", "-"],
            ["python3", "-u", "-"],
            ["python3", "-W", "ignore", "-"],
            ["python3", "-Wignore"],
            ["python3", "-X", "dev"],
            ["python3", "--check-hash-based-pycs", "always", "-"],
            ["python3", "--", "-"],
            ["/usr/bin/python3.12", "-"],
            ["python", "/dev/stdin"],
            ["pypy3"],
            ["perl"],
            ["perl", "-"],
            ["perl", "-w", "-"],
            ["perl", "-MPOSIX", "-"],
            ["perl", "-I", "lib"],
            ["ruby", "-"],
            ["ruby", "-r", "json"],
            ["ruby", "-x"],
            ["node"],
            ["nodejs", "-"],
            ["node", "--require", "dotenv/config"],
            ["node", "--input-type=module"],
            ["php"],
            ["php", "-d", "x=1"],
            ["php", "-f", "/dev/stdin"],
            ["lua", "-"],
            ["lua5.4"],
            ["luajit", "-l", "jit"],
            ["Rscript", "-"],
            ["awk", "-f", "-"],
            ["awk", "-f", "-", "data.txt"],
            ["gawk", "-f/dev/stdin"],
            ["mawk", "-v", "x=1", "-f", "-"],
            ["awk", "--file=-"],
            ["crontab", "-"],
            ["crontab"],
            ["crontab", "-u", "app", "-"],
            ["sudo", "-u", "app", "python3"],
            ["env", "FOO=1", "perl", "-"],
        ],
    )
    def test_true_for_an_interpreter_reading_its_script(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is True

    @pytest.mark.parametrize(
        "parts",
        [
            ["python3", "-c", "print(1)"],
            ["python3", "-cprint(1)"],
            ["python3", "-Bc", "print(1)"],
            ["python3", "-m", "json.tool"],
            ["python3", "script.py"],
            ["python3", "-u", "script.py", "-"],
            ["perl", "-ne", "print"],
            ["perl", "-e", "print 1"],
            ["perl", "-I", "lib", "script.pl"],
            ["ruby", "-e", "puts 1"],
            ["ruby", "app.rb"],
            ["node", "-e", "1"],
            ["node", "-pe", "1"],
            ["node", "--eval=1"],
            ["node", "--print", "1"],
            ["node", "script.js"],
            ["php", "-r", "echo 1;"],
            ["php", "-f", "index.php"],
            ["php", "index.php"],
            ["lua", "-e", "print(1)"],
            ["lua", "script.lua"],
            ["Rscript"],
            ["Rscript", "-e", "1"],
            ["Rscript", "--vanilla", "script.R"],
            ["awk", "{print}"],
            ["awk", "-f", "prog.awk", "-"],
            ["awk", "-F", "-", "{print}"],
            ["gawk", "--file", "prog.awk"],
            ["crontab", "-l"],
            ["crontab", "-r"],
            ["crontab", "-e"],
            ["crontab", "-u", "app", "-l"],
            ["crontab", "jobs.txt"],
        ],
    )
    def test_false_for_an_interpreter_with_its_script_elsewhere(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is False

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
            ["sshpass", "-p", "pw"],
            ["sshpass", "-p", "pw", "ssh", "h", "cat"],
            ["machinectl", "list"],
            ["machinectl", "shell", "h", "/usr/bin/top"],
            ["script", "-c", "top"],
            ["socat", "-", "TCP:h:80"],
            ["nc", "-q", "0", "h", "80"],
            ["lxc", "exec", "c", "--", "top"],
        ],
    )
    def test_false(self, parts: list[str]) -> None:
        assert reads_stdin_script(parts=parts) is False

    def test_nested_runners_past_the_budget_raise(self) -> None:
        parts = ["ssh", "h"] * 2000 + ["cat"]

        with pytest.raises(CommandTooComplexError):
            reads_stdin_script(parts=parts)


class TestInterpreterReadsStdin:
    @pytest.mark.parametrize(
        ("parts", "expected"),
        [
            (["python3", "-"], True),
            (["sudo", "perl"], True),
            (["crontab", "-"], True),
            (["python3", "-c", "print(1)"], False),
            (["bash"], False),
            (["ssh", "h"], False),
            (["sudo"], False),
            ([], False),
        ],
    )
    def test_true_only_for_an_interpreter_script_on_stdin(
        self, parts: list[str], expected: bool
    ) -> None:
        assert interpreter_reads_stdin(parts=parts) is expected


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


class TestStdinProducers:
    @pytest.mark.parametrize(
        ("command", "index", "expected"),
        [
            ("echo a | bash", 1, [0]),
            ("ssh h < <(echo a | cat); ls", 0, [1, 2]),
            ("exec 3<<<a; ls; bash <&3", 2, [0, 1]),
            ("bash <&0", 0, []),
            ("echo a > p & ls > q; bash < p", 2, [0]),
            ("bash 3< <(echo a)", 0, []),
            ("bash < f", 0, []),
        ],
    )
    def test_finds_every_writer_to_stdin(
        self, command: str, index: int, expected: list[int]
    ) -> None:
        segments = command_segments(command=command)

        assert stdin_producers(segments=segments, index=index, command=command) == expected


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
