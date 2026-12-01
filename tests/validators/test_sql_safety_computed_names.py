"""GH-2010: DX004 judges computed program names and blank-valued env prefixes."""

from __future__ import annotations

import tracemalloc

import pytest

from dev10x.core.domain.common.bash_tokens import (
    CommandSegment,
    CommandTooComplexError,
    UntokenizableCommandError,
    command_segments,
)
from dev10x.core.validators import sql_safety
from dev10x.core.validators.sql_safety import SqlSafetyValidator
from tests.fakers import BashHookInputFaker
from tests.validators.psql_corpus import corpus
from tests.work_reference import WORK_FACTOR, timed_against_reference

_ADVERSARIAL_SIZE = 64 * 1024
_MAX_PEAK_BYTES = 16 * 1024 * 1024


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


class TestBlankValuedEnvPrefix:
    """A quoted assignment value with a blank hid the program behind it."""

    @pytest.mark.parametrize(
        "command",
        [
            "FOO='a b' dropdb mydb",
            'FOO="x y" dropdb mydb',
            "FOO='a b' createdb mydb",
            "FOO='a b' vacuumdb mydb",
            "FOO='a b' pg_restore -d app x.dump",
            "FOO='a b' BAR='c d' dropdb mydb",
            "FOO='a b' sudo dropdb mydb",
            "sudo FOO='a b' dropdb mydb",
            "env FOO='a b' dropdb mydb",
            "FOO='a b' timeout 5 dropdb mydb",
            "FOO='a b' ssh db01 dropdb mydb",
            "FOO='a b' bash -c 'dropdb mydb'",
            "ls; FOO='a b' dropdb mydb",
            "FOO='a b' psql -d mydb",
            'FOO="x y" psql -d mydb',
            "FOO='a b' ssh db01 psql -d mydb",
            "FOO='a b' bq rm ds.t",
            "FOO+=x dropdb mydb",
            "FOO+='a b' createdb mydb",
            "FOO=$(echo a b) ssh h dropdb x",
            "FOO=$(echo a b) bash -c 'dropdb x'",
            "FOO=`echo a b` ssh h dropdb x",
            "FOO=`echo a b` bash -c 'dropdb x'",
            "FOO=${x:-a b} ssh h dropdb x",
            "FOO=${x:-a b} bash -c 'dropdb x'",
            "FOO=$'a b' ssh h dropdb x",
            "FOO=$(echo a b) dropdb x",
        ],
    )
    def test_blocks_program_behind_blank_valued_assignment(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "FOO='a b' pg_restore x.dump",
            "FOO='a b' ls",
        ],
    )
    def test_allows_programs_that_do_not_write(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "FOO='a b' echo psql",
            "FOO='a b' rg psql src",
            "op run -- FOO='a b' psql -d prod",
            "FOO='psql -d x' echo hi",
            "FOO='a b' docker exec c psql -d prod",
        ],
    )
    def test_keeps_develop_refusals_an_exemption_would_lift(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestComputedProgramNames:
    """A program name built by a substitution, glob, brace or variable."""

    @pytest.mark.parametrize(
        "command",
        [
            "$(echo ps)ql -d mydb",
            "GIT_PAGER=$(echo ps)ql git log",
            "$(rev <<< lqsp) -d mydb",
            "$(printf psql) -d prod -c 'DROP TABLE x'",
            "`printf psql` -d prod",
            "p$(echo sql) -d prod",
            "{psql,-d,prod,-c,'DROP TABLE x'}",
            "p${u}sql -d prod",
            "/usr/bin/p?ql -d prod",
            "/usr/bin/p[s]ql -d prod",
            "p=ps; q=ql; $p$q -d prod",
            "p=psql; $p -d prod",
            "sudo $(echo ps)ql -d prod",
            "bash -c '$(echo ps)ql -d prod'",
            "$(echo drop)db mydb",
            "$(rev <<< bdpord) mydb",
            "{dropdb,mydb}",
            "drop${u}db mydb",
            "/usr/bin/drop?b mydb",
            "p=dropdb; $p mydb",
            "p=drop; q=db; $p$q mydb",
            "GIT_PAGER=$(echo drop)db git log",
            "$(echo create)db mydb",
            "$(echo pg_res)tore -d app x.dump",
            "pg_res${u}tore -d app x.dump",
            "$(echo ps)ql -d mydb; echo '",
            "/usr/bin/p?ql -d mydb; echo '",
            "{ps,{l}}ql -d mydb",
            "{pg_restore,-d,app,x.dump}",
            "\x019\x01$(echo ps)ql -d mydb",
            "p=$(echo ps)ql; $p -d mydb",
            "{psql," + "a," * 200 + "b} -d mydb",
            '"$(echo /usr/bin)"/psql -d mydb',
            "$(echo /usr/bin)/p?ql -d mydb",
        ],
    )
    def test_blocks_computed_names(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "$(git rev-parse --show-toplevel)/bin/check.sh",
            "$(echo pg_res)tore x.dump",
            "ls /usr/bin/p?ql",
            "echo $(echo ps)ql",
            "x=1; $x",
            "echo $HOME/psql_notes '",
            "{a,}psql_notes x",
            'op run -- psql -d "$DB"',
        ],
    )
    def test_allows_computed_names_that_cannot_run_a_target(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestUnreadableExpansions:
    """A name past the expansion depth, or a parameter form other than a
    bare reference, may be the target."""

    @pytest.mark.parametrize(
        "command",
        [
            "c=drop; d=db; b=$c$d; a=$b; $a x",
            "c=p; d=sql; b=$c$d; a=$b; $a -d x",
            "c=b; d=q; e=$c$d; a=$e; $a rm ds.t",
            "${x:-dropdb} mydb",
            "${x:-drop}${y:-db} mydb",
            "${x:=psql}",
            "${x/a/psql} -d x",
            "${x:-p}sql -d x",
            "${a:-${b:-psql}} -d x",
            "p=ps; ${p}${q:-ql} -d x",
            "${x:-bq} rm ds.t",
            "${x:-b}${y:-q} rm ds.t",
            "${x:-/usr/bin/createdb} mydb",
        ],
    )
    def test_blocks_names_the_expansion_cannot_read(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            '"${EDITOR:-vi}" notes.txt',
            "${1:-x} y",
            '"$@"',
            "DIR=$HOME/x; BIN=$DIR/bin; $BIN/tool --flag",
        ],
    )
    def test_allows_forms_that_cannot_spell_a_target(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "".join(f"p={index}; " for index in range(17)) + "${p:-x} rm ds.t",
            "".join(f"$a{index}" for index in range(257)) + "${z:-x} rm ds.t",
            "p=" + "a" * 30000 + "; " + "p+=b; " * 15 + "${p:-x} rm ds.t",
        ],
    )
    def test_blocks_past_the_operand_caps(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestForgedMasks:
    """A command that spells the substitution mask itself (`\\x01`)."""

    _FORGED = "$(echo " + "p" * 32 * 1024 + ") ; " + "\x010\x01" * 2000 + "sql -d x"

    def test_forged_masks_block(self) -> None:
        assert _blocks(command=self._FORGED) is True

    def test_forged_masks_stay_linear_and_small(self) -> None:
        tracemalloc.start()
        try:
            with timed_against_reference() as timing:
                _blocks(command=self._FORGED)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert timing.references < WORK_FACTOR
        assert peak < _MAX_PEAK_BYTES

    def test_one_word_past_the_printed_cap_is_too_complex(self) -> None:
        unit = sql_safety._MaskedUnit(text="", bodies=("p" * (64 * 1024),))

        with pytest.raises(sql_safety._TooComplexError):
            unit.spelled(word="\x010\x01ql")

    def test_a_command_past_the_spelled_budget_is_too_complex(self) -> None:
        names = sql_safety._ComputedNames(values={}, spelled_chars=256 * 1024)
        unit = sql_safety._MaskedUnit(text="", bodies=("echo ps",))

        with pytest.raises(sql_safety._TooComplexError):
            names.target_run(words=["\x010\x01ql"], unit=unit)


def _loop_only_filter(*, parts: list[str]) -> list[str]:
    kept: list[str] = []
    open_braces = 0
    for token in parts:
        if open_braces:
            open_braces = max(0, open_braces + token.count("{") - token.count("}"))
            continue
        if sql_safety._is_unskipped_assignment(token=token):
            continue
        if sql_safety._UNSKIPPED_ASSIGNMENT_RE.match(token):
            open_braces = max(0, token.count("{") - token.count("}"))
            if open_braces:
                continue
        kept.append(token)
    return kept


class TestAssignmentFilterFastPath:
    """The joined-token regex changes no reading the token loop makes."""

    @pytest.mark.parametrize(
        "parts",
        [
            [],
            ["-q"] * 50 + ["ls"],
            ["FOO=a b", "dropdb", "x"],
            ["FOO+=x", "dropdb"],
            ["FOO=${x:-a", "b}", "bash", "-c", "dropdb x"],
            ["FOO=1", "--project_id=p", "ls"],
            ["FOO=a\0 b", "dropdb"],
            ["a\0FOO=x y", "dropdb"],
            ["x=y{", "z}", "w"],
            ["echo", "x=a b"],
        ],
    )
    def test_matches_the_token_loop(self, parts: list[str]) -> None:
        assert sql_safety._without_unskipped_assignments(parts=parts) == _loop_only_filter(
            parts=parts
        )

    def test_matches_the_token_loop_on_the_corpus(self) -> None:
        argvs = [
            list(segment.argv)
            for command in corpus()
            for segment in _segments_or_none(command=command)
        ]

        mismatches = [
            parts
            for parts in argvs
            if sql_safety._without_unskipped_assignments(parts=parts)
            != _loop_only_filter(parts=parts)
        ]

        assert mismatches == []


def _segments_or_none(*, command: str) -> tuple[CommandSegment, ...]:
    try:
        return command_segments(command=command)
    except (UntokenizableCommandError, CommandTooComplexError):
        return ()


class TestComputedNameCost:
    """Each new loop stays linear on adversarial 64 KiB input."""

    @pytest.mark.parametrize(
        "unit",
        [
            "$(echo ps)ql -d x; ",
            "p${u}sql ",
            "FOO='a b' ",
            "FOO+=x ",
            "{a,",
            "{psql,",
            "$(",
            "p=ps; q=ql; ",
            "/usr/bin/p?ql ",
            "$(rev <<< bdpord) ",
            "x$(y)/",
            "=b",
            "=b'",
            "a+=",
            "=$(",
            "=`",
            "A=${x ",
            "A=${x { ",
        ],
    )
    def test_stays_linear(self, unit: str) -> None:
        command = unit * (_ADVERSARIAL_SIZE // len(unit)) + " dropdb x"

        with timed_against_reference() as timing:
            _blocks(command=command)

        assert timing.references < WORK_FACTOR

    @pytest.mark.parametrize(
        "command",
        [
            "FOO='a b' " * 4096 + "dropdb x",
            "p${u}sql " * 4096,
            "$(echo ps)ql; " * 4096,
        ],
    )
    def test_long_commands_still_block(self, command: str) -> None:
        assert _blocks(command=command) is True
