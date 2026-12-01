"""PR #2030 review: `_SCRIPT_RUNNER_RE` stops re-spanning newline runs.

Its `.` alternative read `\\s*` after an anchor, so every `\\n` in a run of
newlines rescanned the rest of the run. Each line is anchored by its own
`\\n`, so `[^\\S\\n]*` finds the same commands in linear time.
"""

from __future__ import annotations

import itertools
import re

import pytest

from dev10x.core.domain.common.bash_tokens import without_shell_quoting
from dev10x.core.validators import sql_safety
from dev10x.core.validators.sql_safety import SqlSafetyValidator
from tests.fakers import BashHookInputFaker
from tests.validators.psql_corpus import corpus
from tests.work_reference import WORK_FACTOR, timed_against_reference

_DEVELOP_RE = re.compile(
    r"\b(?:eval|source|bash|sh|zsh|dash|ksh|csh|tcsh|fish|ash|rbash|mksh)\s"
    r"|(?:^|[;&|(\n])\s*\.\s"
)
_ANCHORS = ("", ";", "&", "|", "(", "\n", "a", "echo $(true)")
_GAPS = ("", " ", "\t", "\n", "\r", "\r\n", "\n\n", " \n \r\n\t", "\n\r")
_TAILS = (". x", ".\tx", ".\nx", ".x", "source x", "..", ". ")
_GENERATED = ["".join(parts) for parts in itertools.product(_ANCHORS, _GAPS, _TAILS)]


def _found(*, pattern: re.Pattern[str], command: str) -> bool:
    return pattern.search(without_shell_quoting(text=command)) is not None


@pytest.mark.parametrize("command", [*corpus(), *_GENERATED])
def test_finds_what_develop_found(command: str) -> None:
    assert _found(pattern=sql_safety._SCRIPT_RUNNER_RE, command=command) == _found(
        pattern=_DEVELOP_RE, command=command
    )


@pytest.mark.parametrize("run", ["\n", "\n \t", "\r\n"])
def test_newline_runs_finish_in_linear_time(run: str) -> None:
    command = "$(true)" + run * (64 * 1024 // len(run)) + "x"

    with timed_against_reference() as timing:
        SqlSafetyValidator().should_run(inp=BashHookInputFaker.build(command=command))

    assert timing.references < WORK_FACTOR
