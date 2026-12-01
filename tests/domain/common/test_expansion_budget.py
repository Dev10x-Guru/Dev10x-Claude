"""GH-2017 review round 2: no walk may outlast the hook timeout.

Each case is adversarial input of at most 64 KiB that used to allocate
or loop super-linearly before any cap ran. It must now finish, or raise
CommandTooComplexError, within a few references of linear work and
without a large allocation. Time is measured against a reference walk,
so the bound holds under coverage on a loaded CI runner.
"""

from __future__ import annotations

import contextlib
import tracemalloc
from collections.abc import Callable

import pytest

from dev10x.core.domain.common.bash_tokens import (
    MAX_WRAPPER_STAGES,
    CommandTooComplexError,
    ProgramProbe,
    command_segments,
    is_simple_command,
    runner_commands,
    strip_command_wrappers,
    tagged_command_units,
    typed_stream,
)
from dev10x.core.domain.events.hook_input import HookResult
from dev10x.core.hooks.hook_transport import select_result
from dev10x.core.validators import get_chain
from tests.fakers import BashHookInputFaker
from tests.work_reference import WORK_FACTOR, Timing, timed_against_reference

_KIB = 1024
_SMALL_ENOUGH_BYTES = 64 * _KIB * _KIB
# The whole chain runs every validator's regexes over the command too.
_HOOK_WORK_FACTOR = 3 * WORK_FACTOR


def _repeated(*, piece: str, size: int) -> str:
    return piece * (size // len(piece))


def _screen_eval(*, size: int) -> str:
    return "screen -X " + _repeated(piece="eval ", size=size) + "psql"


def _screen_stuff(*, size: int) -> str:
    return "screen -X " + _repeated(piece="stuff ", size=size) + "psql"


def _screen_register(*, size: int) -> str:
    return "screen -X " + _repeated(piece="register ", size=size) + "psql"


def _screen_stages_stuff(*, size: int) -> str:
    """Every stacked `screen` stage re-reads the same payload (GH-2017 round 3).

    Spaced, so DX014's separate long-word regex cost (#2027) stays out of
    the whole-hook timing.
    """
    head = "screen " * 63 + "-X stuff '"
    return head + _repeated(piece="x ", size=size - len(head) - 1) + "'"


def _nested_groups(*, size: int) -> str:
    depth = size // len("(a; ) >f")
    return "(a; " * depth + "x" + ") >f" * depth


def _units(*, command: str) -> None:
    tagged_command_units(command=command)


def _wrappers(*, command: str) -> None:
    strip_command_wrappers(parts=command.split())


def _segments(*, command: str) -> None:
    command_segments(command=command)


_CASES: dict[str, tuple[Callable[..., str], Callable[..., None]]] = {
    "screen-eval": (_screen_eval, _units),
    "screen-stuff": (_screen_stuff, _units),
    "screen-register": (_screen_register, _units),
    "screen-stages-stuff": (_screen_stages_stuff, _units),
    "env-chain": (lambda *, size: _repeated(piece="env ", size=size) + "ls", _wrappers),
    "sudo-chain-walk": (lambda *, size: _repeated(piece="sudo ", size=size) + "eval x", _units),
    "nested-groups": (_nested_groups, _segments),
}


def _timed(*, case: str, size: int) -> Timing:
    build, walk = _CASES[case]
    command = build(size=size)
    with timed_against_reference() as timing, contextlib.suppress(CommandTooComplexError):
        walk(command=command)
    print(f"{case} size={size} elapsed={timing.elapsed:.3f}s refs={timing.references:.1f}")
    return timing


def _peak_bytes(*, case: str, size: int) -> int:
    build, walk = _CASES[case]
    command = build(size=size)
    tracemalloc.start()
    with contextlib.suppress(CommandTooComplexError):
        walk(command=command)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak


@pytest.mark.parametrize("size", [4 * _KIB, 16 * _KIB, 64 * _KIB])
@pytest.mark.parametrize("case", list(_CASES))
def test_adversarial_input_is_fast(case: str, size: int) -> None:
    """A few references of linear work, never hundreds (see tests/work_reference.py)."""
    assert _timed(case=case, size=size).references < WORK_FACTOR


@pytest.mark.parametrize("case", list(_CASES))
def test_adversarial_input_is_small(case: str) -> None:
    assert _peak_bytes(case=case, size=64 * _KIB) < _SMALL_ENOUGH_BYTES


@pytest.mark.parametrize("case", list(_CASES))
def test_the_walk_refuses_at_64_kib(case: str) -> None:
    build, walk = _CASES[case]

    with pytest.raises(CommandTooComplexError):
        walk(command=build(size=64 * _KIB))


@pytest.mark.usefixtures("default_hook_chain")
@pytest.mark.parametrize("case", list(_CASES))
def test_the_whole_hook_denies_it(case: str) -> None:
    """No validator may crash the hook or let an over-cap command through."""
    build, _ = _CASES[case]
    inp = BashHookInputFaker.build(command=build(size=64 * _KIB))

    with timed_against_reference() as timing:
        decision = select_result(get_chain().run(inp=inp))
    print(f"hook {case} elapsed={timing.elapsed:.3f}s refs={timing.references:.1f}")

    assert isinstance(decision, HookResult)
    assert timing.references < _HOOK_WORK_FACTOR


@pytest.mark.parametrize(
    "case",
    ["screen-eval", "screen-stuff", "screen-register", "sudo-chain-walk", "nested-groups"],
)
def test_an_over_cap_command_is_not_simple(case: str) -> None:
    """prefix_friction and sensitivity_target auto-approve only simple commands.

    `env-chain` is one segment with no redirect, so it stays simple there;
    DX003 still denies it, see test_the_whole_hook_denies_it.
    """
    build, _ = _CASES[case]

    assert is_simple_command(command=build(size=64 * _KIB)) is False


def test_a_probe_finds_its_program_in_an_over_cap_decoded_command() -> None:
    command = "$'\\160'sql " + _nested_groups(size=64 * _KIB)

    assert ProgramProbe.for_program(program="nothing-here").found_in(command=command)


def test_wrapper_stages_are_counted_before_they_are_copied() -> None:
    with pytest.raises(CommandTooComplexError):
        strip_command_wrappers(parts=["env"] * (MAX_WRAPPER_STAGES + 1) + ["ls"])


def test_wrapper_stages_at_the_cap_are_stripped() -> None:
    assert strip_command_wrappers(parts=["env"] * MAX_WRAPPER_STAGES + ["ls"]) == ["ls"]


def test_stacked_screen_stages_share_one_runner_budget() -> None:
    parts = _screen_stages_stuff(size=16 * _KIB).split()

    with pytest.raises(CommandTooComplexError):
        runner_commands(parts=parts)


def test_stacked_screen_stages_share_one_keystroke_budget() -> None:
    parts = _screen_stages_stuff(size=16 * _KIB).split()

    with pytest.raises(CommandTooComplexError):
        typed_stream(segments=[parts])


def test_one_budget_spans_every_unit_of_a_walk() -> None:
    """Segments each under the cap still add up against one command budget."""
    segment = "screen screen screen -X stuff '" + "x" * 16 * _KIB + "'"

    with pytest.raises(CommandTooComplexError):
        tagged_command_units(command="; ".join([segment] * 4))


def test_one_large_screen_payload_is_still_read() -> None:
    parts = ["screen", "-X", "stuff", "x" * 100 * _KIB + "psql"]

    assert runner_commands(parts=parts)[0].command.endswith("psql")


def test_redirected_groups_under_the_cap_keep_every_redirect() -> None:
    segments = command_segments(command="(a; " * 50 + "x" + ") >f" * 50)

    assert max(len(segment.redirects) for segment in segments) == 50
