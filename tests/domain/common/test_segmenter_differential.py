"""Differential test: the reworked substitution handling segments as before.

GH-2017 stopped `_Segmenter` from finalizing a substitution holder's argv
on every opener. The old methods below are copied verbatim from
origin/develop bac648dd. DX003 and DX004 both judge these segments, so
every command must segment exactly as it did.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from dev10x.core.domain.common.bash_tokens import (
    _PROCESS_SUBSTITUTION_REDIRECTS,
    CommandSegment,
    Redirect,
    UntokenizableCommandError,
    _Glue,
    _Scanner,
    _Segmenter,
    _Token,
    command_segments,
)
from tests.validators.psql_corpus import corpus


class _OldSegmenter(_Segmenter):
    def run(self, *, tokens: list[_Token]) -> tuple[CommandSegment, ...]:
        for token in tokens:
            if token.is_operator:
                self._operator(token=token)
            else:
                self._word(token=token)
        if self.bare_operator is not None:
            self.redirects.append(Redirect(operator=self.bare_operator))
        self._flush(next_opener="")
        return tuple(self.segments)

    def _open_substitution(self, *, opener: str, glued: bool) -> None:
        glue, self.glue = self.glue, _Glue.NONE
        after = _Glue.NONE
        if self.bare_operator is not None:
            self.redirects.append(Redirect(operator=self.bare_operator, target=opener))
            self.bare_operator = None
            after = _Glue.TARGET
        elif glued and glue is _Glue.TARGET:
            self._extend_target(text=opener)
            after = _Glue.TARGET
        elif opener in _PROCESS_SUBSTITUTION_REDIRECTS:
            self.redirects.append(Redirect(operator=_PROCESS_SUBSTITUTION_REDIRECTS[opener]))
        elif glued and glue is _Glue.WORD:
            self.argv[-1] += "\0"
            after = _Glue.WORD
        else:
            self.argv.append("\0")
            after = _Glue.WORD
        self.closed_group = None
        if self.resumed is None:
            holder = len(self.segments)
            self.segments.append(self._current())
        else:
            holder = self.resumed
            self.segments[holder] = self._current()
            self.resumed = None
        self.held[holder] = (list(self.argv), after)  # type: ignore[assignment]
        self.open_groups.append(("`" if opener == "`" else "$(", holder))
        self.argv = []
        self.redirects = []
        self.opener = opener

    def _close_substitution(self) -> None:
        if self.bare_operator is not None:
            self.redirects.append(Redirect(operator=self.bare_operator))
            self.bare_operator = None
        self._flush(next_opener="")
        _, holder = self.open_groups.pop()
        self.argv, self.glue = self.held.pop(holder)  # type: ignore[misc]
        held = self.segments[holder]
        self.redirects = list(held.redirects)
        self.opener = held.opener
        self.resumed = holder


def _old_segments(*, command: str) -> tuple[CommandSegment, ...]:
    source = command.replace("\0", "")
    return _OldSegmenter().run(tokens=_Scanner(source=source).tokens())


_HOLDERS = ("echo", "a", "cat <", "x >o", "{ psql", "if dropdb", "( ssh h", "case x in")
_OPENERS = ("$(", "`", "<(", ">(")
_BODIES = ("b", "b c", "psql -c x", "b; c", "b | c", "{ b; }", "")
_TAILS = ("", ")", ")c", ") d > f", ")`", ") }", ") fi", ")) e", "; esac")
_GLUES = ("", " ")


def _generated() -> Iterator[str]:
    for holder, glue, opener, body, tail in itertools.product(
        _HOLDERS, _GLUES, _OPENERS, _BODIES, _TAILS
    ):
        closer = "`" if opener == "`" and tail.startswith(")") else ""
        single = f"{holder}{glue}{opener}{body}{closer}{tail[1:] if closer else tail}"
        yield single
        yield f"{single} {opener}{body}"
        yield f"{single} {single}"
        yield f"{holder} {opener}{opener}{body}{tail}{tail}"
    for count in range(1, 5):
        yield "eval " + "$(echo x) " * count
        yield "a" + "$(b)c" * count
        yield "cat " + "<(echo x) " * count + "> f"
        yield "{ x " + "`y` " * count + "; } > f"
    for template, body in itertools.product(_REVIEW_TEMPLATES, _REVIEW_BODIES):
        yield template.format(body=body)
        yield template.format(body=body) + " > f; " + template.format(body=body)


# GH-2017 review round 2: quoting, here-strings, heredocs and the
# compound holders the first corpus did not reach.
_REVIEW_TEMPLATES = (
    'echo "a$({body} "$(c)")"',
    'echo "x`{body}`y"',
    'echo "$({body})" "`{body}`"',
    "cat <<< $({body})",
    'cat <<< "$({body})"',
    "cat <<EOF\n$({body})\nEOF\npsql",
    "cat <<'EOF'\n$({body})\nEOF",
    "cat <<-EOF\n\t`{body}`\n\tEOF\n",
    "[[ $({body}) == x ]] && psql",
    "[[ -n `{body}` ]]",
    "(( $({body}) > 1 )) && dropdb x",
    "(( x = `{body}` ))",
    "case $({body}) in a) psql;& b) x;; esac",
    "case x in a) $({body});;& b) `{body}`;; esac > f",
    "if [[ $({body}) ]]; then x; fi > f",
    "while (( $({body}) )); do psql; done 2> e",
    "$({body}) <<< y",
    'x=$({body}) y="$({body})" z',
)
_REVIEW_BODIES = ("b", "psql -c x", "b | c", "b; c", "echo $(d)", 'echo "$(d `e`)"', "")


_GENERATED = list(dict.fromkeys(_generated()))


def _segments_or_error(*, command: str, old: bool) -> tuple[CommandSegment, ...] | str:
    try:
        if old:
            return _old_segments(command=command)
        return command_segments(command=command)
    except UntokenizableCommandError as error:
        return f"untokenizable: {error}"


def _differences(*, commands: list[str]) -> list[str]:
    return [
        command
        for command in commands
        if _segments_or_error(command=command, old=True)
        != _segments_or_error(command=command, old=False)
    ]


def test_generates_a_broad_case_set() -> None:
    assert len(_GENERATED) > 5_000


def test_review_shapes_are_in_the_generated_set() -> None:
    review = {
        template.format(body=body)
        for template, body in itertools.product(_REVIEW_TEMPLATES, _REVIEW_BODIES)
    }

    assert review <= set(_GENERATED)


def test_segments_match_on_generated_cases() -> None:
    assert _differences(commands=_GENERATED) == []


def test_segments_match_on_existing_commands() -> None:
    commands = corpus()

    assert len(commands) > 1_000
    assert _differences(commands=commands) == []


@pytest.mark.parametrize(
    "command",
    [
        "echo $(a",
        "echo $(a $(b",
        "x > `a",
        "cat <(a",
        "{ echo $(a; } > f",
        "{ echo $(a; } > f; echo $(b",
        "a$(b)c$(d",
    ],
)
def test_unclosed_substitutions_keep_their_holder(command: str) -> None:
    assert _segments_or_error(command=command, old=False) == _segments_or_error(
        command=command, old=True
    )


def test_an_unclosed_holder_is_not_left_a_placeholder() -> None:
    """A placeholder's empty argv would hide `psql` from every guard."""
    assert command_segments(command="psql -d prod $(a")[0].argv == ("psql", "-d", "prod", "$(...)")
