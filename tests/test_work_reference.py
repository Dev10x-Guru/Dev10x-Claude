"""The relative timing measure still separates linear work from quadratic work.

The quadratic walk is pure Python on purpose: coverage traces it as it
traces the reference walk, so the ratio holds on a CI runner too.
"""

from __future__ import annotations

from tests.work_reference import WORK_FACTOR, timed_against_reference

_SIZE = 14_000


def _linear_walk(*, size: int) -> int:
    return sum(index ^ 1 for index in range(size))


def _quadratic_walk(*, size: int) -> int:
    seen = 0
    for left in range(size):
        for right in range(size):
            seen += left ^ right
    return seen


def test_linear_work_stays_under_the_factor() -> None:
    with timed_against_reference() as timing:
        _linear_walk(size=_SIZE)

    assert timing.references < WORK_FACTOR, timing


def test_quadratic_work_exceeds_the_factor() -> None:
    with timed_against_reference() as timing:
        _quadratic_walk(size=_SIZE)

    assert timing.references > WORK_FACTOR, timing
