"""GH-2010 H-E: DX004 judges an untokenizable unit at keyword and runner
positions, not only where `command_position_re` reaches."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import (
    _FALLBACK_TOKEN_RE,
    FALLBACK_MAX_ARGS,
    SHAPED_CALL,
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


_COMMENT_QUOTE = " # it's"


class TestReviewRound1:
    """Findings from the first security review of PR #2044."""

    @pytest.mark.parametrize(
        "command",
        [
            "$'\\x70sql' -c 'DROP TABLE t'" + _COMMENT_QUOTE,
            "$'\\160sql' -d prod" + _COMMENT_QUOTE,
            "if x; then $'\\x64ropdb' prod; fi" + _COMMENT_QUOTE,
            "p=$'\\x70sql'; if x; then $p -d prod; fi" + _COMMENT_QUOTE,
            "$'\\x62q' rm ds.t" + _COMMENT_QUOTE,
        ],
    )
    def test_decodes_ansi_c_escapes(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "bash -c psql" + _COMMENT_QUOTE,
            "sh -c 'psql -d prod'" + _COMMENT_QUOTE,
            "runuser -u app -- psql" + _COMMENT_QUOTE,
            "su app -c psql" + _COMMENT_QUOTE,
            "doas -u app dropdb x" + _COMMENT_QUOTE,
            "docker exec c dropdb x" + _COMMENT_QUOTE,
            "docker compose exec db createdb x" + _COMMENT_QUOTE,
            "docker-compose run db dropdb x" + _COMMENT_QUOTE,
            "podman run img vacuumdb x" + _COMMENT_QUOTE,
            "kubectl exec p -- dropdb x" + _COMMENT_QUOTE,
            "kubectl -n ns debug p -- psql" + _COMMENT_QUOTE,
            "oc exec p -- pg_restore -d x f.dump" + _COMMENT_QUOTE,
            "parallel ::: psql" + _COMMENT_QUOTE,
            "sshpass -p x psql" + _COMMENT_QUOTE,
            "at now psql" + _COMMENT_QUOTE,
            "batch psql" + _COMMENT_QUOTE,
            "script -c psql" + _COMMENT_QUOTE,
            "expect -c psql" + _COMMENT_QUOTE,
            "nc -e psql h 1" + _COMMENT_QUOTE,
            "socat - EXEC: psql" + _COMMENT_QUOTE,
            "bash -c 'bq rm ds.t'" + _COMMENT_QUOTE,
        ],
    )
    def test_reads_past_shells_and_launchers(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "sshpass -p x dropdb prod",
            "runuser -u app -- createdb x",
            "nc -e vacuumdb h 1",
            "socat - EXEC:dropdb",
            "script -q -c pg_restore -d prod f.dump",
            "sshpass -p pg_restore dropdb x",
            "docker-compose exec db bq rm ds.t",
            "sshpass -p x bq query 'DELETE FROM d.t WHERE true'",
        ],
    )
    def test_a_tokenized_launcher_starts_its_target(self, command: str) -> None:
        assert _blocks(command=command) is True

    def test_too_many_targets_behind_one_launcher_is_too_complex(self) -> None:
        command = "sshpass " + "psql " * 9

        assert _message(command=command) == TOO_COMPLEX_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "p$()sql -c 'DROP TABLE t'" + _COMMENT_QUOTE,
            "p$(:)sql -d prod" + _COMMENT_QUOTE,
            "if x; then dro$()pdb prod; fi" + _COMMENT_QUOTE,
            "p`:`sql -d prod" + _COMMENT_QUOTE,
            "b$()q rm ds.t" + _COMMENT_QUOTE,
        ],
    )
    def test_joins_a_word_across_a_substitution(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "if x; then {psql,-d,prod}; fi" + _COMMENT_QUOTE,
            "{dropdb,prod}" + _COMMENT_QUOTE,
            "then /usr/bin/{psql,x} -d prod" + _COMMENT_QUOTE,
            "watch {bq,rm,ds.t}" + _COMMENT_QUOTE,
        ],
    )
    def test_reads_a_brace_list(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            'FOO="x \\" y" psql -c x' + _COMMENT_QUOTE,
            'if x; then FOO="a \\" b" dropdb x; fi' + _COMMENT_QUOTE,
            "FOO=a\\'b\\ c psql -c x" + _COMMENT_QUOTE,
            "if x; then FOO=a\\'b dropdb x; fi" + _UNCLOSED_DOUBLE,
            "FOO='a b\\' psql -c x" + _UNCLOSED_DOUBLE,
            "watch FOO=a\\ b\\ c dropdb x" + _UNCLOSED_DOUBLE,
        ],
    )
    def test_an_escaped_quote_does_not_close_a_value(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "shell", ["ash", "rbash", "csh", "tcsh", "ksh93", "mosh", "autossh", "machinectl"]
    )
    def test_reads_past_every_shell_the_walk_knows(self, shell: str) -> None:
        assert _blocks(command=f"{shell} x psql" + _UNCLOSED_DOUBLE) is True

    @pytest.mark.parametrize(
        "command",
        [
            "$'\\x70sql' -d prod" + _UNCLOSED_DOUBLE,
            "if x; then $'\\160sql' -d prod; fi" + _UNCLOSED_DOUBLE,
            "watch $'\\x64ropdb' prod" + _UNCLOSED_DOUBLE,
            "p$()sql -d prod" + _UNCLOSED_DOUBLE,
            "if x; then dro$(:)pdb prod; fi" + _UNCLOSED_DOUBLE,
            "eval p`:`sql -d prod" + _UNCLOSED_DOUBLE,
            "if x; then {psql,-d,prod}; fi" + _UNCLOSED_DOUBLE,
            "watch {dropdb,prod}" + _UNCLOSED_DOUBLE,
            "if x; then {pg_restore,-d,prod,f.dump}; fi" + _UNCLOSED_DOUBLE,
            "if x; then b$()q rm ds.t; fi" + _UNCLOSED_DOUBLE,
            "watch {bq,rm,ds.t}" + _UNCLOSED_DOUBLE,
            "sudo bash -c psql" + _UNCLOSED_DOUBLE,
            "docker compose exec db dropdb x" + _UNCLOSED_DOUBLE,
            "kubectl -n ns exec p -- bq rm ds.t" + _UNCLOSED_DOUBLE,
            'FOO="x \\" y" psql -c x' + _UNCLOSED_SINGLE,
        ],
    )
    def test_reads_shaped_words_in_an_unparseable_unit(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize("command", ["`psql -d prod", "if x; then `dropdb prod; fi"])
    def test_an_unclosed_backquote_still_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestBackslashParity:
    """GH-2010: only a quote after an odd run of backslashes is escaped,
    and inside single quotes a backslash is literal."""

    @pytest.mark.parametrize(
        "command",
        [
            "FOO=a\\\\'b c' psql -c x # it's" + _UNCLOSED_DOUBLE,
            "FOO=a\\\\'b c' psql -c x" + _UNCLOSED_DOUBLE,
            "if x; then FOO=a\\\\'b c' dropdb prod; fi" + _UNCLOSED_DOUBLE,
            'FOO="a\\\\" psql -c x' + _UNCLOSED_SINGLE,
            'watch FOO="a\\\\" dropdb prod' + _UNCLOSED_SINGLE,
            'FOO="a\'b" psql -c x' + _UNCLOSED_DOUBLE,
            "FOO='a\"b' dropdb prod" + _UNCLOSED_DOUBLE,
            "FOO=a\\\\\\'b psql -c x" + _UNCLOSED_DOUBLE,
            "FOO=$'it\\'s' psql -c x" + _UNCLOSED_DOUBLE,
            "FOO=$'a b\\' c' psql -c x" + _UNCLOSED_DOUBLE,
            "FOO=x'a b'\"c d\" bq rm ds.t" + _UNCLOSED_DOUBLE,
        ],
    )
    def test_finds_the_program_after_the_value(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        ("text", "end"),
        [
            ("FOO=a\\\\'b c' psql", 17),
            ('FOO="a\\\\" psql', 14),
            ('FOO="a\'b" psql', 14),
            ("FOO=a\\\\\\'b psql", 15),
            ("FOO=$'it\\'s' psql", 17),
            ("FOO=$'a b\\' c' psql", 19),
            ("FOO='a\\' psql", 13),
            ('FOO="a b\\" c" psql', 18),
            ("FOO=a\\\\ psql", 12),
        ],
    )
    def test_reports_where_the_call_ends(self, text: str, end: int) -> None:
        assert [call.end for call in fallback_calls(text=text, names=_PSQL)] == [end]

    @pytest.mark.parametrize(
        "text",
        [
            "FOO=x'a\" psql' y",
            'FOO="a\\" psql" x',
            "FOO=$'a\\' psql' x",
            "FOO=a\\ psql x",
        ],
    )
    def test_a_value_still_open_is_not_a_program(self, text: str) -> None:
        assert fallback_calls(text=text, names=_PSQL) == []


class TestEscapedOperators:
    """GH-2010 (PR #2046 review): `\\;` is a literal `;` in the word, not an
    operator, so the value ends there and the next word is the program."""

    @pytest.mark.parametrize("operator", [";", "|", "&", "(", ")"])
    @pytest.mark.parametrize(
        "template",
        [
            "FOO=a\\{op} psql -c 'drop table t'" + _UNCLOSED_DOUBLE,
            "if x; then FOO=a\\{op} dropdb prod; fi" + _UNCLOSED_DOUBLE,
            "FOO=\\{op} bq rm ds.t" + _UNCLOSED_SINGLE,
        ],
    )
    def test_finds_the_program_after_the_value(self, template: str, operator: str) -> None:
        assert _blocks(command=template.format(op=operator)) is True

    @pytest.mark.parametrize(
        ("text", "end"),
        [
            ("FOO=a\\; psql", 12),
            ("FOO=a\\\\; psql", 13),
            ("FOO=a\\| psql", 12),
        ],
    )
    def test_reports_where_the_call_ends(self, text: str, end: int) -> None:
        assert [call.end for call in fallback_calls(text=text, names=_PSQL)] == [end]

    def test_an_escaped_backslash_leaves_the_operator(self) -> None:
        assert _FALLBACK_TOKEN_RE.findall("a\\\\;b") == ["a\\\\", ";", "b"]

    @pytest.mark.parametrize(
        ("text", "count"),
        [
            ("\\;" * 200, 1),
            ("a\\\\;" * 200, 400),
            ("\\" * 401, 1),
            ("\\ " * 200, 200),
        ],
    )
    def test_token_count_is_linear(self, text: str, count: int) -> None:
        assert len(_FALLBACK_TOKEN_RE.findall(text)) == count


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
            "docker ps | grep psql # it's",
            "bash -c 'echo hi' # it's",
            "echo {a,b} psql # it's",
            "ls $(pwd) # it's",
            "kubectl get pods # it's",
            "docker exec db bq ls # it's",
            "docker-compose logs db # it's",
            "sshpass -p x ssh h ls",
            "sshpass -p x bq ls",
            "script -q out.log",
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
            FallbackCall(name="psql", end=9, args=("-d", "prod"), truncated=False, word="psql"),
            FallbackCall(name="psql", end=23, args=("-l",), truncated=False, word="psql"),
        ]

    def test_truncates_past_the_cap(self) -> None:
        text = "psql " + "a " * (FALLBACK_MAX_ARGS + 5)

        calls = fallback_calls(text=text, names=_PSQL)

        assert calls == [
            FallbackCall(
                name="psql",
                end=4,
                args=("a",) * FALLBACK_MAX_ARGS,
                truncated=True,
                word="psql",
            )
        ]

    @pytest.mark.parametrize("text", ["then $p x", "do `echo p` x", "watch '$p' x"])
    def test_reports_a_computed_program(self, text: str) -> None:
        calls = fallback_calls(text=text, names=frozenset(), computed=True)

        assert [call.name for call in calls] == ["$"]

    def test_ignores_a_computed_program_unless_asked(self) -> None:
        assert fallback_calls(text="then $p x", names=frozenset()) == []

    @pytest.mark.parametrize(
        ("text", "word"),
        [
            ("then $'\\x70sql' x", "$'\\x70sql'"),
            ("p$()sql -c x", "p$()sql"),
            ("p$( : )sql x", "p$( : )sql"),
            ("p` : `sql x", "p` : `sql"),
            ("then {psql,-d,x}", "{psql,-d,x}"),
            ("{a..c} x", "{a..c}"),
            ("`psql -d x", "`psql"),
        ],
    )
    def test_reports_a_shaped_program_word_whole(self, text: str, word: str) -> None:
        calls = fallback_calls(text=text, names=_PSQL, shaped=True)

        assert [(call.name, call.word) for call in calls] == [(SHAPED_CALL, word)]

    def test_ignores_a_shaped_program_unless_asked(self) -> None:
        assert fallback_calls(text="p$()sql x", names=_PSQL) == []

    @pytest.mark.parametrize(
        "text",
        [
            "docker logs psql",
            "kubectl get pods psql",
            "echo bash psql",
        ],
    )
    def test_a_launcher_without_its_verb_runs_nothing(self, text: str) -> None:
        assert fallback_calls(text=text, names=_PSQL) == []

    @pytest.mark.parametrize(
        ("text", "end"),
        [
            ("docker compose exec db psql", 27),
            ("kubectl -n ns exec p -- psql", 28),
            ('FOO="x \\" y" psql', 17),
            ("FOO=a\\'b\\ c psql", 16),
            ("FOO='a b\\' psql", 15),
            ("FOO=a\\ b\\ c psql", 16),
            ("FOO=$'\\x41' psql", 16),
            ("coproc W { psql", 15),
        ],
    )
    def test_finds_the_program_past_a_verb_or_quote(self, text: str, end: int) -> None:
        assert [call.end for call in fallback_calls(text=text, names=_PSQL)] == [end]


class TestTokenSpans:
    """A span that does not close stops at the next paren, backquote or
    line end, so no stretch of text is re-read by later attempts."""

    @pytest.mark.parametrize(
        ("text", "count"),
        [
            ("$(" * 200, 400),
            ("p$(a " * 200, 600),
            ("`" * 201, 1),
            ("a`b\n" * 200, 400),
        ],
    )
    def test_an_unclosed_span_splits_where_it_stops(self, text: str, count: int) -> None:
        assert len(_FALLBACK_TOKEN_RE.findall(text)) == count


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
