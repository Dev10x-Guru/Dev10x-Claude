"""GH-2010: substitution spans match the depth-count scan they replaced."""

from __future__ import annotations

import random

import pytest

from dev10x.core.domain.common.bash_tokens import substitution_bodies, substitution_spans
from tests.validators.psql_corpus import corpus
from tests.work_reference import WORK_FACTOR, timed_against_reference

_ADVERSARIAL_SIZE = 64 * 1024
_RANDOM_SAMPLES = 2000
_RANDOM_ALPHABET = "$()`ab \"'"


def _depth_count_bodies(command: str, *, include_backticks: bool) -> list[str]:
    bodies: list[str] = []
    index = 0
    while index < len(command):
        if command.startswith("$(", index):
            depth = 1
            cursor = index + 2
            while cursor < len(command) and depth:
                if command[cursor] == "(":
                    depth += 1
                elif command[cursor] == ")":
                    depth -= 1
                cursor += 1
            if depth:
                index += 1
                continue
            bodies.append(command[index + 2 : cursor - 1])
            index = cursor
        elif include_backticks and command[index] == "`":
            close = command.find("`", index + 1)
            if close == -1:
                index += 1
                continue
            bodies.append(command[index + 1 : close])
            index = close + 1
        else:
            index += 1
    return bodies


def _random_commands() -> list[str]:
    generator = random.Random(2010)
    return [
        "".join(generator.choice(_RANDOM_ALPHABET) for _ in range(generator.randint(0, 24)))
        for _ in range(_RANDOM_SAMPLES)
    ]


class TestSubstitutionSpans:
    @pytest.mark.parametrize("include_backticks", [True, False])
    def test_bodies_match_the_depth_count_scan(self, include_backticks: bool) -> None:
        commands = [*corpus(), *_random_commands()]

        mismatches = [
            command
            for command in commands
            if substitution_bodies(command, include_backticks=include_backticks)
            != _depth_count_bodies(command, include_backticks=include_backticks)
        ]

        assert mismatches == []

    def test_span_covers_opener_and_closer(self) -> None:
        command = "a $(b (c)) `d`"

        spans = substitution_spans(command, include_backticks=True)

        assert [command[span.start : span.end] for span in spans] == ["$(b (c))", "`d`"]

    @pytest.mark.parametrize("unit", ["$(", "$( (", "`$("])
    def test_unbalanced_openers_stay_linear(self, unit: str) -> None:
        command = unit * (_ADVERSARIAL_SIZE // len(unit))

        with timed_against_reference() as timing:
            substitution_spans(command, include_backticks=True)

        assert timing.references < WORK_FACTOR
