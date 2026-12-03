"""GH-2010 H-E: DX004 judges an untokenizable unit at keyword and runner
positions, not only where `command_position_re` reaches."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import (
    FALLBACK_MAX_ARGS,
    FallbackCall,
    fallback_calls,
)
from dev10x.core.validators.sql_safety import (
    _PG_WRITE_BINARIES,
    DIRECT_PSQL_MSG,
    TOO_COMPLEX_MSG,
    SqlSafetyValidator,
)
from tests.fakers import BashHookInputFaker

_UNCLOSED_DOUBLE = '; echo "x'
_UNCLOSED_SINGLE = "; echo 'x"
_PSQL = frozenset({"psql"})


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


def _message(*, command: str) -> str | None:
    result = SqlSafetyValidator().validate(inp=BashHookInputFaker.build(command=command))
    return getattr(result, "message", None)


_POSITIONS = [
    "if true; then {p}; fi",
    "if false; then :; else {p}; fi",
    "if false; then :; elif {p}; then :; fi",
    "if {p}; then :; fi",
    "while read l; do {p}; done",
    "until {p}; do :; done",
    "for f in a; do {p}; done",
    "! {p}",
    "time {p}",
    "time -p {p}",
    "coproc {p}",
    "coproc W {{ {p}; }}",
    "watch {p}",
    "watch -n 5 {p}",
    "eval {p}",
    "flock /tmp/l {p}",
    "flock -x /tmp/l {p}",
    "find . -exec {p} \\;",
    "find . -name x -execdir {p} \\;",
    "find . -ok {p} \\;",
    "find . -okdir {p} \\;",
    "xargs {p}",
    "xargs -I{{}} {p}",
    "nohup {p}",
    "nice {p}",
    "nice -n 5 {p}",
    "timeout 5 {p}",
    "env -S {p}",
    "setsid {p}",
    "builtin eval {p}",
    "case x in x) {p};; esac",
    "if true\nthen {p}\nfi",
]
_PROGRAMS = [
    "psql -d prod -c 'DROP TABLE x'",
    "/usr/bin/psql -d prod",
    "dropdb prod",
    "createdb prod",
    "pg_restore -d prod x.dump",
    "vacuumdb prod",
    "bq rm ds.t",
    "bq query 'DELETE FROM d.t WHERE true'",
]


class TestKeywordAndRunnerPositions:
    @pytest.mark.parametrize("program", _PROGRAMS)
    @pytest.mark.parametrize("position", _POSITIONS)
    def test_blocks_with_an_unclosed_double_quote(self, position: str, program: str) -> None:
        assert _blocks(command=position.format(p=program) + _UNCLOSED_DOUBLE) is True

    @pytest.mark.parametrize("program", _PROGRAMS)
    @pytest.mark.parametrize("position", _POSITIONS)
    def test_blocks_with_an_unclosed_single_quote(self, position: str, program: str) -> None:
        assert _blocks(command=position.format(p=program) + _UNCLOSED_SINGLE) is True

    @pytest.mark.parametrize("binary", sorted(_PG_WRITE_BINARIES))
    @pytest.mark.parametrize("position", ["if x; then {p}; fi", "watch {p}", "eval {p}"])
    def test_blocks_every_write_binary(self, position: str, binary: str) -> None:
        command = position.format(p=f"{binary} prod") + _UNCLOSED_DOUBLE

        assert _blocks(command=command) is True

    def test_psql_keeps_its_message(self) -> None:
        command = "if x; then psql -d prod; fi" + _UNCLOSED_DOUBLE

        assert _message(command=command) == DIRECT_PSQL_MSG


class TestComputedProgram:
    @pytest.mark.parametrize(
        "command",
        [
            "p=psql; if x; then $p -d prod; fi" + _UNCLOSED_DOUBLE,
            "p=dropdb; while :; do $p prod; done" + _UNCLOSED_DOUBLE,
            "p=bq; watch $p rm ds.t" + _UNCLOSED_DOUBLE,
            "p=bq; if x; then `echo $p` rm ds.t; fi" + _UNCLOSED_DOUBLE,
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestAdversaries:
    @pytest.mark.parametrize(
        "command",
        [
            "if x; then FOO=1 psql -d prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then 2>/dev/null psql -d prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then > out psql -d prod; fi" + _UNCLOSED_DOUBLE,
            'if x; then "psql" -d prod; fi' + _UNCLOSED_SINGLE,
            "sudo -u app watch -n 1 /usr/bin/dropdb prod" + _UNCLOSED_DOUBLE,
            "find . -exec sh -c 'createdb prod' \\;" + _UNCLOSED_DOUBLE,
            "xargs -n1 -P4 pg_restore --dbname=prod" + _UNCLOSED_DOUBLE,
            "eval pg_restore -cd prod x.dump" + _UNCLOSED_DOUBLE,
            "if x; then pg_restore " + "a " * FALLBACK_MAX_ARGS + "-d prod; fi" + _UNCLOSED_DOUBLE,
            "coproc W { createuser x; }" + _UNCLOSED_DOUBLE,
            "! reindexdb prod" + _UNCLOSED_SINGLE,
            "while :; do bq rm -f ds.t; done" + _UNCLOSED_DOUBLE,
            "case $x in a|b) clusterdb prod;; esac" + _UNCLOSED_DOUBLE,
            "if x; then ps''ql -d prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then $'psql' -d prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then \\dropdb prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then psql<<<'DROP TABLE x'; fi" + _UNCLOSED_DOUBLE,
            "if x; then FOO='a b' dropdb prod; fi" + _UNCLOSED_DOUBLE,
            "if x; then FOO='a;b' dropdb prod; fi" + _UNCLOSED_DOUBLE,
            'FOO="a b c" psql -d prod' + _UNCLOSED_SINGLE,
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True

    def test_a_value_with_a_blank_is_not_a_program(self) -> None:
        assert fallback_calls(text="FOO='a psql' x", names=_PSQL) == []

    def test_a_long_unparseable_unit_is_still_too_complex(self) -> None:
        command = "if x; then " + "a " * 3000 + "psql" + _UNCLOSED_DOUBLE

        assert _message(command=command) == TOO_COMPLEX_MSG


class TestFriction:
    @pytest.mark.parametrize(
        "command",
        [
            'echo "then psql',
            "rg 'do psql' src",
            'echo "if x; then bq ls',
            "pg_restore -l x.dump" + _UNCLOSED_DOUBLE,
            "if x; then pg_restore -f out.sql x.dump; fi" + _UNCLOSED_DOUBLE,
            "watch -n 5 bq ls" + _UNCLOSED_DOUBLE,
            "if x; then bq show ds.t; fi" + _UNCLOSED_SINGLE,
            'git commit -m "do not drop the db',
            "for f in *.md; do echo $f; done" + _UNCLOSED_DOUBLE,
        ],
    )
    def test_allows(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestFallbackCalls:
    @pytest.mark.parametrize(
        "text",
        [
            "echo psql",
            "echo sudo psql",
            "echo then psql",
            "git log --grep psql",
            "then > psql x",
            "x=1 && echo psql",
        ],
    )
    def test_finds_no_call_in_argument_position(self, text: str) -> None:
        assert fallback_calls(text=text, names=_PSQL) == []

    @pytest.mark.parametrize(
        ("text", "end"),
        [
            ("psql", 4),
            ("then psql", 9),
            ("A=1 B+=2 psql", 13),
            ("2>/dev/null psql", 16),
            ("> out psql", 10),
            ("'/usr/bin/psql'", 15),
            ("x; ! psql", 9),
            ("find . -exec psql", 17),
            ("nice -n 5 psql", 14),
            ("ps''ql", 6),
            ("then \\psql", 10),
            ("$'psql'", 7),
            ("psql>out", 8),
            ("A='x y' psql", 12),
            ("A='x y'; psql", 13),
            ("A='x;y' psql", 12),
        ],
    )
    def test_reports_where_the_call_ends(self, text: str, end: int) -> None:
        assert [call.end for call in fallback_calls(text=text, names=_PSQL)] == [end]

    def test_collects_the_words_of_the_simple_command(self) -> None:
        calls = fallback_calls(text="then psql -d prod; psql -l", names=_PSQL)

        assert calls == [
            FallbackCall(name="psql", end=9, args=("-d", "prod"), truncated=False),
            FallbackCall(name="psql", end=23, args=("-l",), truncated=False),
        ]

    def test_truncates_past_the_cap(self) -> None:
        text = "psql " + "a " * (FALLBACK_MAX_ARGS + 5)

        calls = fallback_calls(text=text, names=_PSQL)

        assert calls == [
            FallbackCall(name="psql", end=4, args=("a",) * FALLBACK_MAX_ARGS, truncated=True)
        ]

    @pytest.mark.parametrize("text", ["then $p x", "do `echo p` x", "watch '$p' x"])
    def test_reports_a_computed_program(self, text: str) -> None:
        calls = fallback_calls(text=text, names=frozenset(), computed=True)

        assert [call.name for call in calls] == ["$"]

    def test_ignores_a_computed_program_unless_asked(self) -> None:
        assert fallback_calls(text="then $p x", names=frozenset()) == []


class TestLinearWork:
    """The scan copies at most FALLBACK_MAX_ARGS words per call and finds
    at most one call per token, so its work is linear in the text."""

    @staticmethod
    def _work(*, text: str) -> int:
        calls = fallback_calls(text=text, names=_PSQL)
        return len(calls) + sum(len(call.args) for call in calls)

    @pytest.mark.parametrize(
        "unit",
        ["psql ", "xargs psql ", "then psql -d ", "a ", "find -exec psql ", "; psql "],
    )
    def test_work_is_bounded_by_the_token_count(self, unit: str) -> None:
        text = unit * 500

        assert self._work(text=text) <= (FALLBACK_MAX_ARGS + 1) * len(text.split())

    @pytest.mark.parametrize("unit", ["psql ", "xargs psql ", "then psql -d ", "eval psql a "])
    def test_doubling_the_input_at_most_doubles_the_work(self, unit: str) -> None:
        single = self._work(text=unit * 400)
        double = self._work(text=unit * 800)

        # Only the last FALLBACK_MAX_ARGS calls copy fewer words than the
        # cap, so the tail both runs share is at most that squared.
        assert double <= 2 * single + FALLBACK_MAX_ARGS**2
