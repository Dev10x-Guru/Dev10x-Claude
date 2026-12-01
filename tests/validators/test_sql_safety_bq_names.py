"""GH-2019: DX004's bq guard reads disguised names and stops over-blocking."""

from __future__ import annotations

import pytest

from dev10x.core.validators import sql_safety
from dev10x.core.validators.sql_safety import SqlSafetyValidator
from tests.fakers import BashHookInputFaker
from tests.work_reference import WORK_FACTOR, timed_against_reference

_ADVERSARIAL_SIZE = 64 * 1024


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


def _wakes(*, command: str) -> bool:
    return SqlSafetyValidator().should_run(inp=BashHookInputFaker.build(command=command))


def _assignments(*, name: str, count: int) -> str:
    return "".join(f"{name}={index}; " for index in range(count))


class TestBqShapedProgramNames:
    """HIGH A: a program name that never spells `bq` but runs it."""

    @pytest.mark.parametrize(
        "command",
        [
            "/usr/bin/b[q] rm ds.t",
            "/usr/bin/b? rm ds.t",
            "b? rm ds.t",
            "b* rm ds.t",
            "[b]q rm ds.t",
            "[a-c]q rm ds.t",
            "[^a]q rm ds.t",
            "?q rm ds.t",
            "b{q,} rm ds.t",
            "{a..c}q rm ds.t",
            "{x,{b,c}}q rm ds.t",
            "[[:alpha:]]q rm ds.t",
            "sudo /usr/bin/b? rm ds.t",
            "bash -c 'b? rm ds.t'",
            "p=b; q=q; $p$q rm ds.t",
            "p=/usr/bin/b; q=q; ${p}${q} rm ds.t",
            "p='/usr/bin/b?'; $p rm ds.t",
            "export p=b q=q; $p$q rm ds.t",
            "$(printf '\\x62\\x71') rm ds.t",
            "$(printf '\\142\\161') rm ds.t",
            "$(echo -e 'b\\x71') rm ds.t",
            "`printf '\\x62\\x71'` rm ds.t",
            "$'\\x62q' rm ds.t",
            "{bq,rm,ds.t}",
        ],
    )
    def test_blocks_bq_shaped_programs(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "ls b?",
            "cat [b]q.md",
            "echo b*",
            "p=b; q=q; echo $p$q",
            "p=b; q=x; $p$q rm ds.t",
            "printf '\\x62\\x71'",
            "ls ?q*",
        ],
    )
    def test_allows_globs_and_values_that_run_no_bq(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "x=abq; ${x:1} rm ds.t",
            "x=docs/bq.md; ${x:5:2} rm ds.t",
            "IFS=.; x=bq.rm; $x ds.t",
            "read <<< bq; $REPLY rm ds.t",
            ": bq; $_ rm ds.t",
            "set -- bq; $1 rm ds.t",
            "p=bq; $p rm ds.t",
            "`echo bq` rm ds.t",
        ],
    )
    def test_keeps_develops_computed_program_refusals(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            _assignments(name="p", count=17) + "p=b; $p rm ds.t",
            _assignments(name="p", count=5) + _assignments(name="q", count=4) + "$p$q rm ds.t",
            _assignments(name="q", count=17) + "p=$q; $p rm ds.t",
            "".join(f"p=${{q}}{index}; " for index in range(16)) + "q=x; q=y; $p rm ds.t",
            "b?" + "x" * 300 + " rm ds.t",
            "b? rm ds.t; echo '",
        ],
    )
    def test_fails_closed_past_what_it_can_read(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "a=$b; b=$c; c=x; $a rm ds.t",
            "{x,y}z rm ds.t",
            'ls b?; bash -c "echo \'"',
        ],
    )
    def test_allows_what_it_reads_as_no_bq(self, command: str) -> None:
        assert _blocks(command=command) is False

    def test_wakes_when_expansions_run_out(self) -> None:
        command = (
            _assignments(name="p", count=4)
            + _assignments(name="q", count=4)
            + "echo"
            + " $p$q" * 300
        )

        assert _wakes(command=command) is True
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "b" + "?" * _ADVERSARIAL_SIZE + " rm ds.t",
            "b" + "*" * _ADVERSARIAL_SIZE + "q rm ds.t",
            "[" * _ADVERSARIAL_SIZE + "q rm ds.t",
            "{a," * (_ADVERSARIAL_SIZE // 3) + " rm ds.t",
            "p=b; " * (_ADVERSARIAL_SIZE // 5) + "$p$p rm ds.t",
            "$p" * (_ADVERSARIAL_SIZE // 2) + " rm ds.t",
            "$(printf '" + "\\x62" * (_ADVERSARIAL_SIZE // 4) + "')",
            "p=b; q=q; " + "$p$q " * (_ADVERSARIAL_SIZE // 5),
            "${a=" * (_ADVERSARIAL_SIZE // 4) + " rm ds.t",
        ],
    )
    def test_adversarial_names_finish_in_linear_time(self, command: str) -> None:
        with timed_against_reference() as timing:
            _blocks(command=command)

        assert timing.references < WORK_FACTOR


class TestComputedProgramInUnreadableText:
    """HIGH B: a computed program in a unit the lexer cannot split."""

    @pytest.mark.parametrize(
        "command",
        [
            "p=bq; $p rm ds.t; echo '",
            "p=bq; command $p rm ds.t; echo '",
            "p=bq; exec $p rm ds.t; echo '",
            "p=bq; builtin $p rm ds.t; echo '",
            "p=bq; ${p} rm ds.t; echo '",
            "p=bq; `echo $p` rm ds.t; echo '",
            "p=bq; command $p rm ds.t",
            "p=bq; exec $p rm ds.t",
            "p=bq; builtin $p rm ds.t",
            "builtin command bq rm ds.t",
            "builtin eval 'bq rm ds.t'",
        ],
    )
    def test_blocks_computed_programs(self, command: str) -> None:
        assert _blocks(command=command) is True

    def test_leaves_an_unreadable_bq_read_alone(self) -> None:
        assert _blocks(command="bq ls 'ds") is False

    def test_adversarial_unreadable_text_finishes_in_linear_time(self) -> None:
        command = "bq ls; " + "$p " * (_ADVERSARIAL_SIZE // 3) + "'"

        with timed_against_reference() as timing:
            _blocks(command=command)

        assert timing.references < WORK_FACTOR


class TestQuoteSwallowPayload:
    """Comment 2: a `'` inside a double-quoted string swallowed `;`."""

    def test_blocks_the_payload_through_the_shared_lexer(self) -> None:
        command = (
            "bq query --nouse_legacy_sql 'SELECT \"'\"'\"'\"; "
            'EXECUTE/**/IMMEDIATE CONCAT("DEL","ETE FROM p.d.t"); '
            "SELECT \"'\"'\"'\"'"
        )

        assert _blocks(command=command) is True


class TestProbeBoundary:
    """`abq` and `mybq` name other programs, so they no longer wake DX004."""

    @pytest.mark.parametrize("command", ["ls abq", "cat mybq", "cat src/mybq.py"])
    def test_does_not_wake_on_a_word_ending_in_bq(self, command: str) -> None:
        assert _wakes(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "*bq rm ds.t",
            "{b,}q rm ds.t",
            "x=abq; $[0]${x:1} rm ds.t",
            "x=abq; (( 1 )); ${x#a} rm ds.t",
        ],
    )
    def test_globs_and_arithmetic_cannot_rebuild_bq_unseen(self, command: str) -> None:
        """Round 5: what can turn an `abq`-style word into bq carries a `$`,
        a glob or a brace, and each of those still wakes the probe."""
        assert _wakes(command=command) is True
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command", ["((x)); abq rm ds.t", "?bq rm ds.t", "{a,}bq rm ds.t", "echo {HOME}; bq ls"]
    )
    def test_names_that_cannot_be_bq_stay_allowed(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "su u -c'bq rm ds.t'",
            "su u -c'b''q rm ds.t'",
            "su u -cbq\\ rm\\ ds.t",
            "x=abq; ${x:1} rm ds.t",
            "a=mybq; ${a#my} rm ds.t",
        ],
    )
    def test_still_wakes_and_blocks_where_bq_can_run(self, command: str) -> None:
        assert _wakes(command=command) is True
        assert _blocks(command=command) is True

    def test_adversarial_probe_input_finishes_in_linear_time(self) -> None:
        command = "-x" + "bq." * (_ADVERSARIAL_SIZE // 3)

        with timed_against_reference() as timing:
            _wakes(command=command)

        assert timing.references < WORK_FACTOR


class TestHomeAndFlagsAssignments:
    """Any HOME or FLAGS_ mention in a command that names bq is refused,
    as on develop: four review rounds each reopened a write through an
    operand exemption (PR #2030)."""

    @pytest.mark.parametrize(
        "command",
        [
            "grep HOME docs/bq/README.md",
            "rg FLAGS_ src/bq.py",
            'git commit -m "Fix HOME handling for bq"',
            "bq ls HOME",
            "cat FLAGS_list.txt; bq ls",
            "cat HOME-x; bq ls",
            "echo $[ HOME-- ]; bq query 'select 1'",
            "echo $[ FLAGS_x-- ]; bq ls",
            "bash -c $'HO\\x4dE=/x bq ls'",
        ],
    )
    def test_refuses_home_and_flags_as_plain_words(self, command: str) -> None:
        assert _blocks(command=command) is True

    def test_allows_a_decoded_surrogate_beside_a_bq_read(self) -> None:
        assert _blocks(command="echo '\\ud800'; bq ls") is False

    @pytest.mark.parametrize(
        "command",
        [
            "HOME=/tmp/h; bq ls",
            "HOME+=/x; bq ls",
            "read HOME <<< /tmp/h; bq ls",
            "IFS= read -r HOME <<< /tmp/h; bq ls",
            "printf -v HOME /tmp/h; bq ls",
            "for HOME in /tmp/h; do bq ls; done",
            "while read HOME; do bq ls; done < f",
            "select HOME in /tmp/h; do bq ls; done",
            "declare HOME=/tmp/h; bq ls",
            "local HOME=/tmp/h; bq ls",
            "readonly HOME=/tmp/h; bq ls",
            "mapfile -t HOME < f; bq ls",
            "getopts o HOME; bq ls",
            "wait -p HOME; bq ls",
            ": ${HOME:=/tmp/h}; bq ls",
            ": ${HOME=/tmp/h}; bq ls",
            "declare -n h=HOME; h=/tmp/h; bq ls",
            "eval HOME=/tmp/h; bq ls",
            "export {HOME,X}=/tmp/h; bq ls",
            "sudo HOME=/tmp/h bq ls",
            "builtin export HOME=/tmp/h; bq ls",
            "command export HOME=/tmp/h; bq ls",
            "bash -c 'HOME=/tmp/h bq ls'",
            "trap 'HOME=/tmp/h' DEBUG; bq ls",
            "systemd-run --setenv=HOME=/tmp/h bq ls",
            "bwrap --setenv HOME /tmp/h bq ls",
            "env $(echo HOME=/tmp/h) bq ls",
            'echo \'import os; os.environ["HOME"]="/x"\' | python3; bq ls',
            "python3 <<'EOF'\nHOME = '/x'\nEOF\nbq ls",
            "echo HOME=/x > /tmp/e; BASH_ENV=/tmp/e bq ls",
            "git -c core.pager='HOME=/x bq ls' log",
            "git rebase -x 'HOME=/x bq ls' HEAD~1",
            "rg --pre ./pre HOME src/bq.py",
            "/usr/local/bin/grep HOME bq.md",
            "git --HOME; bq ls",
            "git config HOME; bq ls",
            "FLAGS_replace=1 bq query 'SELECT 1'",
            "read FLAGS_replace <<< 1; bq query 'SELECT 1'",
            "grep HOME bq.md '",
        ],
    )
    def test_blocks_home_and_flags_assignments(self, command: str) -> None:
        assert _blocks(command=command) is True

    def test_adversarial_home_words_finish_in_linear_time(self) -> None:
        command = "grep " + "HOME " * (_ADVERSARIAL_SIZE // 5) + "bq.md"

        with timed_against_reference() as timing:
            _blocks(command=command)

        assert timing.references < WORK_FACTOR


class TestComputedProgramsStayRefused:
    """Any computed program in a command that names bq is refused, as on
    develop: a configured `$EDITOR` cannot be told from one the command
    sets (PR #2030 review)."""

    def test_allows_a_substitution_that_runs_bq(self) -> None:
        assert _blocks(command='echo "$(command -v bq)"') is False

    @pytest.mark.parametrize(
        "command",
        [
            "$EDITOR docs/bq.md",
            "${VISUAL} docs/bq.md",
            "$PAGER docs/bq/README.md",
            "EDITOR=bq; $EDITOR rm ds.t",
            "export EDITOR=bq; $EDITOR rm ds.t",
            "read EDITOR <<< bq; $EDITOR rm ds.t",
            "printf -v EDITOR bq; $EDITOR rm ds.t",
            "eval EDI$'\\x54'OR=bq; $EDITOR rm ds.t",
            "for EDITOR in bq; do $EDITOR rm ds.t; done",
            "declare -n e=EDITOR; e=bq; $EDITOR rm ds.t",
            "mapfile -t EDITOR <<< bq; $EDITOR rm ds.t",
            "source ./bq.env; $EDITOR rm ds.t",
            ". ./bq.env; $EDITOR rm ds.t",
            "${EDITOR:-bq} rm ds.t",
            "${EDITOR=bq} rm ds.t",
            "$EDITOR$x rm ds.t; x=bq",
            "$(which bq) rm ds.t",
            'x=EDI; y=TOR; trap "$x$y=bq" DEBUG; $EDITOR rm ds.t # bq',
            "x=EDITOR; ${!x=bq}; $EDITOR rm ds.t",
        ],
    )
    def test_blocks_a_configured_program_the_command_can_set(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestReviewRoundTwoWrites:
    """PR #2030 review: real bq writes the first round let through."""

    @pytest.mark.parametrize(
        "command",
        [
            ": ${EDITOR:=bq}; $EDITOR rm ds.t",
            ": ${PAGER=bq}; $PAGER rm ds.t",
            ": ${VISUAL:=bq}; $VISUAL rm ds.t",
            "env -S 'HOME=/tmp/x bq query' 'SELECT 1'",
            "env -S 'HOME=/tmp/x bq' ls",
            "env -S 'FLAGS_replace=1 bq query' 'SELECT 1'",
            "ag --pag='HOME=/x bq ls' HOME; bq ls",
            "ack --pag='HOME=/x bq ls' HOME; bq ls",
            "sort --comp=./c HOME; bq ls",
            "git grep -O'HOME=/x bq ls' x; bq ls",
            "git grep --open-files-in-pager=./p HOME; bq ls",
            "rg --hostname-bin=./h HOME; bq ls",
            "rg --pre=./p HOME src; bq ls",
            ": ${p:=b} ${q:=q}; $p$q rm ds.t",
            "sort FLAGS_list.txt; bq ls",
            "rg -z HOME src; bq ls",
            "bash -c 'git grep -OHOME=/x x'; bq ls",
        ],
    )
    def test_blocks_the_write(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "echo $[HOME=5]; bq query 'SELECT 1'",
            "echo ${a[HOME=5]}; bq ls",
            "echo $((HOME=5)); bq ls",
            "echo ${HOME[0]}; bq ls",
            "echo HOME[0]=x; bq ls",
            "echo `HOME=5`; bq ls",
            "cat HOME=x; bq ls",
            'echo "HOME is $HOME"; bq ls',
            "echo ${HOME[0]:=/x}; bq ls",
            "((cat + FLAGS_x++)); bq query 'SELECT 1'",
            "((FLAGS_x=1)); bq ls",
            "let FLAGS_x=1; bq ls",
            "cat FLAGS_x++; bq ls",
            "[[ FLAGS_x=1 ]]; bq ls",
            "[[ -v HOME ]] && bq ls",
            "cat -HOME; bq ls",
            "cat HOME%x; bq ls",
            "git -c core.x log HOME; bq ls",
        ],
    )
    def test_refuses_a_mention_that_is_not_a_literal_word(self, command: str) -> None:
        """Round 3: arithmetic and subscripts assign HOME inside an operand."""
        assert _blocks(command=command) is True

    def test_long_substitution_body_is_too_complex(self) -> None:
        command = "echo $(echo " + "a " * 3000 + "); bq ls"

        result = SqlSafetyValidator().validate(inp=BashHookInputFaker.build(command=command))

        assert result is not None
        assert result.message == sql_safety.TOO_COMPLEX_MSG

    def test_dashed_rc_name_scan_is_linear(self) -> None:
        command = "bash -c x; bq ls -" + "a" * _ADVERSARIAL_SIZE

        with timed_against_reference() as timing:
            _blocks(command=command)

        assert timing.references < WORK_FACTOR

    def test_long_substitution_is_too_complex(self) -> None:
        command = "echo $(ssh " + "-o a " * (_ADVERSARIAL_SIZE // 5) + "x); bq ls"

        with timed_against_reference() as timing:
            result = SqlSafetyValidator().validate(inp=BashHookInputFaker.build(command=command))

        assert result is not None
        assert timing.references < WORK_FACTOR
