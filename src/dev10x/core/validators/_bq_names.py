"""Where a command may name bq without spelling it as a word (GH-2019).

DX004's bq guard woke on any ``bq`` followed by a word boundary, so it
read ``abq`` and ``mybq`` and never read ``/usr/bin/b?``,
``p=b; q=q; $p$q`` or ``$(printf '\\x62\\x71')``. These helpers read
both directions:

- :func:`bq_starts_a_word` is the probe: ``bq`` must start a word, where
  a quote, a backslash or a dashed option word (``-c'bq …'``) also
  starts one.
- :func:`bq_shaped_word_in` finds a glob, a brace or a variable
  reference whose assignments in the same command spell bq.

A computed name in general (``read``, ``printf -v``, ``for``, pipes into
``xargs``) is not read here; that class belongs to #2010.
"""

from __future__ import annotations

import fnmatch
import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass

from dev10x.core.domain.common.bash_tokens import without_shell_quoting

_QUOTE_CHARS = frozenset("\"'\\")
_SEPARATORS = frozenset(";&|()<>`")
_BQ_AT_WORD_END_RE = re.compile(r"bq\b")

_C_ESCAPE_RE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|0?([0-7]{1,3}))"
)
_MAX_CODE_POINT = 0x10FFFF
_SURROGATE_FIRST = 0xD800
_SURROGATE_LAST = 0xDFFF
_HEX_BASE = 16
_OCTAL_BASE = 8

_SHAPE_HINT_RE = re.compile(r"[?*\[{$]")
_TOKEN_SEPARATOR_RE = re.compile(r"[\s;&|()<>`]+")
_ASSIGNMENT_RE = re.compile(r"(?<![\w$])([A-Za-z_][A-Za-z0-9_]*)(\+?)=([^\s;&|()<>`]*)")
# `${p:=b}` and `${p=b}` assign when p is unset.
_DEFAULT_ASSIGNMENT_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?=([^}\s$]*)\}")
_REFERENCE_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_UNSET = frozenset({""})
_MAX_VALUES = 16
_MAX_CANDIDATES = 16
_MAX_DEPTH = 2
_MAX_EXPANSIONS = 4096

_GLOB_CHARS_RE = re.compile(r"[?*\[]")
_PURE_WILDCARD_RE = re.compile(r"[?*]+")
_BRACE_GROUP_RE = re.compile(r"\{[^{}]*\}")
_EXTGLOB_RE = re.compile(r"[?*+@!]\(")
_MAX_GLOB_CHARS = 256


def bq_starts_a_word(*, text: str) -> bool:
    """Whether ``bq`` starts a word in ``text`` once quoting is dropped.

    ``abq`` and ``mybq`` name other programs. ``b''q`` and ``b\\q`` still
    run bq, and so do ``-c'bq …'`` and ``-cbq\\ …``, whose option value is
    a command: a quote, a backslash or a dashed word starts a word too.
    """
    kept: list[str] = []
    starts: list[bool] = []
    after_quote = False
    dashed = False
    for char in text:
        if char in _QUOTE_CHARS:
            after_quote = True
            continue
        previous = kept[-1] if kept else " "
        if previous.isspace() or previous in _SEPARATORS:
            dashed = char == "-"
        starts.append(after_quote or dashed or not _is_word_char(char=previous))
        after_quote = False
        kept.append(char)
    stripped = "".join(kept)
    return any(starts[match.start()] for match in _BQ_AT_WORD_END_RE.finditer(stripped))


def _is_word_char(*, char: str) -> bool:
    return char.isalnum() or char in "_."


def decoded_escapes(*, text: str) -> str:
    """``text`` with printf and ``echo -e`` escapes decoded:
    ``printf '\\x62\\x71'`` prints ``bq``."""
    return _C_ESCAPE_RE.sub(_decoded_escape, text)


def _decoded_escape(match: re.Match[str]) -> str:
    hex_digits = match.group(1) or match.group(2) or match.group(3)
    code = int(hex_digits, _HEX_BASE) if hex_digits else int(match.group(4), _OCTAL_BASE)
    if code > _MAX_CODE_POINT or _SURROGATE_FIRST <= code <= _SURROGATE_LAST:
        return match.group(0)
    return chr(code)


Values = Mapping[str, frozenset[str] | None]


def assigned_values(*, text: str) -> dict[str, frozenset[str] | None]:
    """Every value each name is assigned in ``text``, quoting dropped.

    ``None`` marks a name with more values than are worth trying.
    """
    values: dict[str, frozenset[str] | None] = {}
    found = [match.groups() for match in _ASSIGNMENT_RE.finditer(text)]
    found += [(name, "", value) for name, value in _DEFAULT_ASSIGNMENT_RE.findall(text)]
    for name, appends, value in found:
        known = values.get(name, frozenset())
        if known is None:
            continue
        added = {old + value for old in known or _UNSET} if appends else {value}
        merged = known | added
        values[name] = frozenset(merged) if len(merged) <= _MAX_VALUES else None
    return values


@dataclass
class NameExpansionBudget:
    """Expansions tried across one command, so many words stay linear."""

    remaining: int = _MAX_EXPANSIONS

    def spend(self) -> bool:
        self.remaining -= 1
        return self.remaining >= 0


def program_may_be_bq(*, word: str, values: Values, budget: NameExpansionBudget) -> bool:
    """Whether ``word`` run as a program may run bq: it globs to bq, or
    the values its references are assigned in this command spell bq."""
    candidates = _expansions(word=word, values=values, budget=budget, depth=0)
    if candidates is None:
        return True
    return any(name_may_be_bq(name=candidate.split(" ", 1)[0]) for candidate in candidates)


def _expansions(
    *,
    word: str,
    values: Values,
    budget: NameExpansionBudget,
    depth: int,
) -> list[str] | None:
    """What ``word`` may expand to; ``None`` when too many to try."""
    if "$" not in word:
        return [word]
    if depth == _MAX_DEPTH:
        return []
    pieces = _REFERENCE_RE.split(word)
    literals = pieces[0::3]
    if any("$" in literal for literal in literals):
        return []
    names = [braced or bare for braced, bare in zip(pieces[1::3], pieces[2::3], strict=True)]
    choices: list[frozenset[str]] = []
    total = 1
    for name in names:
        options = values.get(name, _UNSET)
        if options is None:
            return None
        total *= len(options)
        if total > _MAX_CANDIDATES:
            return None
        choices.append(options)
    found: list[str] = []
    for combination in itertools.product(*choices):
        if not budget.spend():
            return None
        text = literals[0] + "".join(
            value + literal for value, literal in zip(combination, literals[1:], strict=True)
        )
        nested = _expansions(word=text, values=values, budget=budget, depth=depth + 1)
        if nested is None:
            return None
        found.extend(nested)
        if len(found) > _MAX_CANDIDATES:
            return None
    return found


def name_may_be_bq(*, name: str) -> bool:
    """Whether a program named ``name`` may be bq once globbed.

    A pattern made only of ``*`` and ``?`` names whatever sorts first in
    its directory, so it carries no bq-shaped evidence.
    """
    base = name.rsplit("/", 1)[-1]
    if base == "bq":
        return True
    if not _SHAPE_HINT_RE.search(base):
        return False
    if len(base) > _MAX_GLOB_CHARS:
        return True
    base = _BRACE_GROUP_RE.sub(_brace_as_wildcard, base)
    if not _GLOB_CHARS_RE.search(base) or _PURE_WILDCARD_RE.fullmatch(base):
        return False
    if "[:" in base or _EXTGLOB_RE.search(base) or "{" in base:
        return True
    return fnmatch.fnmatchcase("bq", base.replace("[^", "[!"))


def _brace_as_wildcard(match: re.Match[str]) -> str:
    body = match.group(0)
    if ".." in body or ("," in body and ("b" in body or "q" in body)):
        return "*"
    return body


def bq_shaped_word_in(*, command: str) -> bool:
    """Whether any word of ``command`` globs to bq or expands to it.

    A cheap text scan that gates the structured check, which then asks
    whether that word is the program a segment runs.
    """
    if not _SHAPE_HINT_RE.search(command):
        return False
    stripped = without_shell_quoting(text=command)
    values = assigned_values(text=stripped)
    budget = NameExpansionBudget()
    return any(
        program_may_be_bq(word=word, values=values, budget=budget)
        for word in _TOKEN_SEPARATOR_RE.split(stripped)
        if _SHAPE_HINT_RE.search(word)
    )
