"""GH-2010: DX004 refuses a program name whose value it cannot resolve."""

from __future__ import annotations

import pytest

from dev10x.core.validators._program_names import Unresolved
from dev10x.core.validators.sql_safety import SqlSafetyValidator
from tests.fakers import BashHookInputFaker


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


class TestUnresolvedProgramNames:
    @pytest.mark.parametrize(
        "command",
        [
            "ref=x; x=dropdb; ${!ref} prod",
            "ref=x; x=psql; ${!ref} -d prod",
            "ref=x; x=bq; ${!ref} rm ds.t",
            "arr=(dropdb); ${arr[0]} x",
            "arr=(a dropdb); ${arr[1]} x",
            "arr=(psql -d prod); ${arr[@]}",
            "arr=(bq rm ds.t); ${arr[@]}",
            "declare -a arr=(dropdb); ${arr[0]} x",
            "arr+=(createdb); ${arr[0]} x",
            "read p <<< psql; $p -d prod",
            "read -r p <<< dropdb; $p x",
            "read p <<< bq; $p rm ds.t",
            "printf -v p psql; $p -d prod",
            "printf -v p bq; $p rm ds.t",
            "for p in psql; do $p -d prod; done",
            "for p in dropdb; do $p x; done",
            "for p in b; do ${p}q rm ds.t; done",
            "mapfile -t a <<< psql; ${a[0]} -d prod",
            "readarray a <<< dropdb; $a x",
            "getopts p psql; $p -d prod",
            "declare p=psql; $p -d prod",
            "typeset p=dropdb; $p x",
            "local p=psql; $p -d prod",
            "export p=psql; $p -d prod",
            "declare -n r=p; p=psql; $r -d prod",
            "x=abcq; ${x:1:1}${x:3} rm ds.t",
            "x=xpsqlx; ${x:1:4} -d prod",
            "x=xpsql; ${x#?} -d prod",
            "x=psqlx; ${x%?} -d prod",
            "x=pxql; ${x/x/s} -d prod",
            "x=PSQL; ${x,,} -d prod",
            "x=bq; ${x^^} rm ds.t",
            "d=psql; c=$d; b=$c; a=$b; $a -d prod",
            "eval p=psql; $p -d prod",
            "select p in psql; do $p -d prod; done",
            "IFS=, read a b <<< x,psql; $b -d prod",
            "printf -v p dropdb; $p x",
            "printf -v p '%s%s' drop db; $p x",
            "read p <<< 'drop'; $p''db x",
            "for p in drop; do ${p}db x; done",
            "for p in ps; do ${p}ql -d prod; done",
            "mapfile -t a <<< dropdb; ${a[0]} x",
            "getopts p dropdb; $p x",
            "declare p=createdb; $p x",
            "local p=vacuumdb; $p x",
            "export p=reindexdb; $p x",
            "readonly p=clusterdb; $p x",
            "declare -n r=p; p=dropdb; $r x",
            "set -- dropdb; $1 x",
            "set -- dropdb x; $@",
            'set -- dropdb x; "$@"',
            "set -- bq rm ds.t; $@",
            "ref=x; x=createdb; ${!ref} x",
            "arr=(x pgbench); ${arr[1]} -i",
            "arr=(); arr+=(dropuser); ${arr[0]} x",
            "arr=(pg_restore); ${arr[0]} -d app x.dump",
            "x=xdropdbx; ${x:1:6} mydb",
            "x=dropdbx; ${x%x} mydb",
            "x=DROPDB; ${x,,} mydb",
            "select p in dropdb; do $p x; done",
            "while read p; do $p x; done <<< dropdb",
            "read p <<< dropdb; sudo $p x",
            "read p <<< dropdb; GIT_PAGER=$p git log",
            'read p <<< dropdb; bash -c "$p x"',
            "for d in drop; do /usr/bin/${d}db x; done",
        ],
    )
    def test_blocks_unresolved_program_names(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "for f in *.md; do echo $f; done",
            "for f in a b; do wc -l $f; done",
            "read -r line <<< hi; echo $line",
            "arr=(a b); echo ${arr[0]}",
            "printf -v x '%s' hi; echo $x",
            "$HOME/bin/tool --flag",
            "for t in ruff mypy; do $t src; done",
            "for t in ruff mypy\ndo\n  $t src\ndone",
            'for t in ruff mypy; do echo "$t"; $t src; done',
            "for d in a b; do $d/bin/tool x; done",
            "read p <<< x; $p/dropdb_notes.txt",
            "set -- a b; echo $1",
            '"$@"',
            "${1:-x} y",
            "arr=(a b); printf '%s\\n' \"${arr[@]}\"",
        ],
    )
    def test_allows_commands_that_cannot_run_a_target(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestUnresolvedAdversarial:
    """Spellings that try to slip past the letters rule."""

    @pytest.mark.parametrize(
        "command",
        [
            "arr=(dr do pdb); ${arr[0]}${arr[1]:1}${arr[2]} x",
            "for a in do; do read b <<< rpdb; ${a:0:1}${b:0:1}${a:1}${b:1} x; done",
            "read p <<< drop; $p''db x",
            'read p <<< drop; $p""db x',
            "read p <<< drop; $p\\db x",
            "p=drop; $p''db x",
            "read " + "p" * 80 + " <<< dropdb; $" + "p" * 80 + " x",
            "read p <<< dropdb; ${p} x",
            "read p <<< dropdb; ${p%%x} x",
            "read p <<< dropdb; ${p}/../../usr/bin/${p} x",
            "read p <<< dropdb;$p x",
            "read p <<< dropdb\n$p x",
            "read p <<< dropdb; ${!p} x",
            "read p <<< dropdb; ${p[0]} x",
            "read p <<< dropdb; ${p" + " x",
            "(read p <<< dropdb; $p x)",
            "{ read p <<< dropdb; $p x; }",
            "read p <<< dropdb && $p x",
            "read p <<< dropdb || $p x",
            "read p <<< dropdb | $p x",
            "read p <<< \"$(printf '\\x64\\x72\\x6f\\x70\\x64\\x62')\"; $p x",
            "printf -v p '\\x62\\x71'; $p rm ds.t",
            "while read p; do $p x; done < <(echo dropdb)",
            "echo dropdb | while read p; do $p x; done",
            "set -- dropdb; ${1} x",
            "set -- dropdb; ${@:1:1} x",
            "f() { $1 x; }; f dropdb",
            "read p <<< drop; $p$(echo db) x",
            "read p <<< dr; $p$(echo op)db x",
            "for p in b; do $p$(echo q) rm ds.t; done",
            "bash -c '$1 x' _ dropdb",
            "read p <<< 'x;do'; read q <<< rpdb; ${p:2:1}${q:0:1}${p:3}${q:1} x",
            "read p <<< 'x; do y'; read q <<< rpdb; ${p:3:1}${q:0:1}${p:4:1}${q:1} x",
            "read p <<< x\\;do; read q <<< rpdb; ${p:2:1}${q:0:1}${p:3}${q:1} x",
            'read p <<< "x; do"; read q <<< rpdb; ${p:3:1}${q:0:1}${p:4}${q:1} x',
            "read p <<'EOF'\ndo\nEOF\nread q <<< rpdb; ${p:0:1}${q:0:1}${p:1}${q:1} x",
            "read p <<'EOF'\nx;do\nEOF\nread q <<< rpdb; ${p:2:1}${q:0:1}${p:3}${q:1} x",
            "sh -c '$0 x' dropdb",
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True


class TestUnresolvedSelfReview:
    """Ten slip-past attempts from the resumed worker's self-review."""

    @pytest.mark.parametrize(
        "command",
        [
            "a5=psql; a4=$a5; a3=$a4; a2=$a3; a1=$a2; a0=$a1; $a0 -d prod",
            "a5=b; a4=$a5; a3=$a4; a2=$a3; a1=$a2; ${a1}q rm ds.t",
            "a2=b; a1=$a2; ${a1}q rm ds.t",
            "b=ps; a=$b; ${a}ql -d prod",
            "b=drop; a=$b; ${a}db x",
            "c=dr; b=$c; a=${b}op; ${a}db x",
            "x=zzpsql; ${x: -4} -d prod",
            "x=zzpsql; ${x:(-4)} -d prod",
            "arr=(a psql); i=1; ${arr[i]} -d prod",
            "arr=(a psql); ${arr[$((0+1))]} -d prod",
            "declare -A m=([k]=dropdb); ${m[k]} x",
            "declare -n a=b; declare -n b=c; c=dropdb; $a x",
            "r2=r1; r1=x; x=dropdb; ${!r2} x",
            "x=psql; y=${x}; z=${y:0:4}; $z -d prod",
            "x=abcq; y=${x:1:1}; z=${x:3}; $y$z rm ds.t",
            "x=bbq; ${x#b} rm ds.t",
            "x=bqq; ${x%q} rm ds.t",
            "x=bz; ${x/z/q} rm ds.t",
            "x=Bq; ${x,} rm ds.t",
            "x=xdropdb; ${x:1} x",
            "x=dropdb; ${x@Q} x",
            "x=psql; ${x@L} -d prod",
            "read -a a <<< 'x psql'; ${a[1]} -d prod",
            "read -d '' p <<< dropdb; $p x",
            "printf -v 'p' psql; $p -d prod",
            "let p=1; arr=(x psql); ${arr[p]} -d prod",
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "for f in *.md; do echo $f; done",
            "for t in ruff mypy; do $t src; done",
        ],
    )
    def test_allows_daily_loops(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestUnresolvedImplicitNames:
    """Names bash sets with no operand naming them, and more string operators."""

    @pytest.mark.parametrize(
        "command",
        [
            "read <<< psql; $REPLY -d prod",
            "read <<< dropdb; ${REPLY} x",
            "read <<< dropdb; $REPLY x",
            "mapfile <<< psql; ${MAPFILE[0]} -d prod",
            "mapfile <<< dropdb; $MAPFILE x",
            "readarray <<< bq; ${MAPFILE[0]} rm ds.t",
            "getopts :p: o -p psql; $OPTARG -d prod",
            "getopts :x: y -x dropdb; $OPTARG z",
            "[[ psql =~ (.*) ]]; ${BASH_REMATCH[1]} -d prod",
            "[[ dropdb =~ (.*) ]]; $BASH_REMATCH x",
            "echo psql; $_ -d prod",
            "echo dropdb; $_ x",
            "echo dropdb; ${_} x",
            "select x in psql; do $REPLY -d prod; done",
            "select x in dropdb; do $REPLY y; done",
            "mapfile -d , a <<< 'x,psql'; ${a[1]} -d prod",
            "read -ra a <<< 'x dropdb'; ${a[1]} x",
            "declare -g p=dropdb; $p x",
            "typeset -a a=(x bq); ${a[1]} rm ds.t",
            "printf -v 'a[1]' psql; ${a[1]} -d prod",
            "x=sqlp; ${x:3}${x:0:3} -d prod",
            "x=pqsl; ${x/qs/sq} -d prod",
            "x=QB; y=${x,,}; ${y:1}${y:0:1} rm ds.t",
            "x=bq; y=${x^^}; ${y,,} rm ds.t",
            "x=PsQl; ${x,,} -d prod",
            "x=psql; ${x[0]} -d prod",
            "x=psql; ${x[@]:0:1} -d prod",
            "declare -n a=b b=c c=d; d=psql; $a -d prod",
            "x=dropdb; : ${y:=$x}; $y z",
            "read p < <(printf psql); $p -d prod",
            'IFS= read -r p <<< dropdb; "$p" x',
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "for f in *.md; do echo $f; done",
            "for t in ruff mypy; do $t src; done",
            'read -r line < file; echo "$line"',
        ],
    )
    def test_allows_daily_builtins(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestUnresolvedSecurityReview:
    """Findings from the PR #2040 security review."""

    @pytest.mark.parametrize(
        "command",
        [
            "x=$(echo psql); ${x} -c 'DROP TABLE t'",
            "x=$(echo dropdb); $x prod",
            "x=$(echo bq); $x rm ds.t",
            "x=`echo psql`; $x -d prod",
            'x="$(printf psql)"; "$x" -d prod',
            "x=a$(echo dropdb); ${x:1} prod",
            "a=(\ncase\nfor\nuntil\nselect\n)\n"
            "${a[0]:0:1}${a[1]:2:1}${a[0]:3:1}${a[0]:1:1}${a[2]:2:1}${a[0]:3:1}"
            "${a[2]:0:1}${a[0]:2:1}${a[0]:3:1}${a[1]:2:1} x",
            "x=$'\\'; do '; read q <<< rpb; ${x:3:1}${q:0:1}${x:4:1}${q:1:1}${x:3:1}${q:2:1} y",
            "set -- /usr/bin dropdb; $1/$2 x",
            "x=$(echo psql); y=$x; $y -d prod",
            "x+=$(echo psql); $x -d prod",
            "x=${u:-$(echo psql)}; $x -d prod",
            "x='a psql'; ${x:2} -d prod",
            "x=${u:-'a psql'}; ${x:2} -d prod",
            "x=${u:-\ncase\nfor\nuntil\nselect\n}\n"
            "${x:1:1}${x:7:1}${x:4:1}${x:2:1}${x:11:1}${x:4:1}"
            "${x:10:1}${x:3:1}${x:4:1}${x:7:1} x",
        ],
    )
    def test_blocks(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "x=$(git rev-parse HEAD); echo $x",
            "a=(\nfoo\nbar\n)\nfor t in ruff mypy; do $t src; done",
            "echo $'it\\'s'; for t in ruff mypy; do $t src; done",
            # A path ending in `/` names a directory, which cannot be run.
            "set -- /usr/bin dropdb; $1/$2/ x",
        ],
    )
    def test_allows(self, command: str) -> None:
        assert _blocks(command=command) is False

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("x=$'\\'; do '", frozenset({"od"})),
            ("x=$'a\\\\'; do y", frozenset()),
            ("x=\\$'a'; do y", frozenset()),
            ("x=\"$\"'a'; do y", frozenset()),
            ("a=(\ndo\n)", frozenset({"od"})),
            ("x=${u:-\ndo\n}", frozenset({"od"})),
            ("a=(x)\ndo y", frozenset()),
            ("x=${u}\ndo y", frozenset()),
        ],
    )
    def test_keeps_keywords_that_are_data(self, command: str, expected: frozenset[str]) -> None:
        names = frozenset({"od"})

        assert Unresolved.of(command=command, names=names).spelled == expected


_CREATEUSER_SLICES = (
    "${a[0]:0:1}${a[1]:2:1}${a[0]:3:1}${a[0]:1:1}${a[2]:2:1}${a[0]:3:1}"
    "${a[2]:0:1}${a[0]:2:1}${a[0]:3:1}${a[1]:2:1} x"
)


class TestUnresolvedNestedOpeners:
    """A bracket nested in an array or `${…}` must not end it early."""

    @pytest.mark.parametrize(
        "opener",
        [
            "$(:)",
            "$((1))",
            "(x)",
            "$( $(:) )",
            "${u}",
            "$(case x in a) :;; esac)",
            "# )",
            "`case x in a) :;; esac`",
            "# ;",
            "# &",
            "# |",
            "# <",
            "`:;`",
            "`:&`",
            "`:|`",
            "`:<x`",
            "x\\",
            'x"$u"',
            '"`:`"',
            "x>y",
            "{x}",
        ],
    )
    def test_blocks_createuser_poc(self, opener: str) -> None:
        command = f"a=( {opener}\ncase\nfor\nuntil\nselect\n)\n{_CREATEUSER_SLICES}"

        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "a=( $(:)\ndo\n)",
            "a=( $((1))\ndo\n)",
            "a=( (x)\ndo\n)",
            "a=( $( $(:) )\ndo\n)",
            "x=${u:-${v}\ndo\n}",
            "a=(\ndo",
            "x=${u:-\ndo",
            "a=( # )\ndo\n)",
            "a=(`case x in a) :;; esac`\ndo\n)",
            "a=( x; )\ndo\n)",
            'a=( "$(:)"\ndo\n)',
        ],
    )
    def test_keeps_keywords_after_a_nested_opener(self, command: str) -> None:
        names = frozenset({"od"})

        assert Unresolved.of(command=command, names=names).spelled == names

    @pytest.mark.parametrize(
        "command",
        [
            # A path ending in `/` names a directory: a file there cannot run.
            "read p <<< /usr/bin/dropdb; $p/ x",
            "a=(x)\nfor t in ruff mypy; do $t src; done",
            "a=(x-1 'k z' \"m n\" [k]=v.yml)\nfor t in ruff mypy; do $t src; done",
            "x=${u:-a/b.c}; for t in ruff mypy; do $t src; done",
        ],
    )
    def test_allows(self, command: str) -> None:
        assert _blocks(command=command) is False


class TestUnresolvedPrefixes:
    """Quote removal joins a name to the literal after it: `$p''db` → `$pdb`."""

    _DROPDB = frozenset({"dropdb"})

    @pytest.mark.parametrize(
        ("command", "word", "expected"),
        [
            ("read p <<< dropdb", "$pdb", True),
            ("p=drop; x=dropdb", "$pdb", True),
            ("read p <<< dropdb", "$qdb", False),
            ("pdb=x; read p <<< dropdb", "$pdb", False),
            ("read p <<< dropdb", "$" + "q" * 33, True),
        ],
    )
    def test_reads_a_prefix_as_the_name(self, command: str, word: str, expected: bool) -> None:
        unresolved = Unresolved.of(command=command, names=self._DROPDB)

        assert unresolved.may_hide(word=word, names=self._DROPDB) is expected
