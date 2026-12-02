"""The relative timing measure still separates linear work from quadratic work.

Asserting where one quadratic size lands against WORK_FACTOR does not
transfer between tracers: the ratio to the reference walk was 3.9 under
local coverage and about 16 on the CI runner. Doubling the size does
transfer, because it divides the machine out: linear work costs twice as
much, quadratic work four times as much, whatever the tracer.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from tests.work_reference import WORK_FACTOR, timed_against_reference

_REPEATS = 5
_LINEAR_SIZE = 20_000
_QUADRATIC_SIZE = 200
_QUADRATIC_FLOOR = 3.0
_LINEAR_CEILING = 2.8


def _linear_walk(*, size: int) -> int:
    return sum(index ^ 1 for index in range(size))


def _quadratic_walk(*, size: int) -> int:
    seen = 0
    for left in range(size):
        for right in range(size):
            seen += left ^ right
    return seen


def _best_seconds(*, walk: Callable[..., int], size: int) -> float:
    best = float("inf")
    for _ in range(_REPEATS):
        start = time.perf_counter()
        walk(size=size)
        best = min(best, time.perf_counter() - start)
    return best


def _doubling_ratio(*, walk: Callable[..., int], size: int) -> float:
    return _best_seconds(walk=walk, size=size * 2) / _best_seconds(walk=walk, size=size)


def test_linear_work_stays_under_the_factor() -> None:
    with timed_against_reference() as timing:
        _linear_walk(size=_LINEAR_SIZE)

    assert timing.references < WORK_FACTOR, timing


def test_doubling_linear_work_costs_about_twice() -> None:
    ratio = _doubling_ratio(walk=_linear_walk, size=_LINEAR_SIZE)

    assert ratio < _LINEAR_CEILING, ratio


def test_doubling_quadratic_work_costs_about_four_times() -> None:
    ratio = _doubling_ratio(walk=_quadratic_walk, size=_QUADRATIC_SIZE)

    assert ratio > _QUADRATIC_FLOOR, ratio
