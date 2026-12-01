"""Timing bounds that hold under coverage on a loaded CI runner (GH-2017).

A fixed wall-clock bound fails in CI: the floors job traces every line
under coverage, which slows a walk 50-100x against a local run. So a
walk is timed against a reference walk of known linear cost, measured in
the same process, under the same tracer and load, just before and just
after it. A super-linear walk on 64 KiB costs hundreds or thousands of
references; a bounded one costs a few.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from dev10x.core.domain.common.bash_tokens import command_segments

_REFERENCE_SIZE = 64 * 1024
WORK_FACTOR = 40


@dataclass
class Timing:
    elapsed: float = 0.0
    reference: float = 0.0

    @property
    def references(self) -> float:
        return self.elapsed / self.reference


def reference_seconds() -> float:
    """How long a plain 64 KiB command takes to segment, uncached."""
    command = f"echo {time.perf_counter_ns()} " + "a " * (_REFERENCE_SIZE // 2)
    start = time.perf_counter()
    command_segments(command=command)
    return time.perf_counter() - start


@contextmanager
def timed_against_reference() -> Iterator[Timing]:
    timing = Timing()
    before = reference_seconds()
    start = time.perf_counter()
    yield timing
    timing.elapsed = time.perf_counter() - start
    timing.reference = max(before, reference_seconds())
