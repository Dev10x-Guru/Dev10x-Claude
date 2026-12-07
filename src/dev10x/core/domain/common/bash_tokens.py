"""Shared regexes for recognising bash command tokens.

Several validators and the permission-audit model each need to
recognise the same shell-token shapes (leading env-var assignments,
``git -C <dir>`` prefixes). Defining these patterns once here keeps
their semantics unambiguous — previously ``ENV_VAR_RE`` was duplicated
across three validators and two ``GIT_C_RE`` regexes with *different*
semantics shared a single name in separate modules (GH-583, N24).
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import lru_cache
from itertools import permutations

# Both lexing entry points are pure, and one hook process asks several
# validators (and several checks inside DX003) about the same strings.
_LEX_CACHE_SIZE = 256

# A single leading environment-variable assignment token, e.g. ``FOO=bar``.
# Matched against one already-split argv token — anchored at both ends.
# Uppercase-only by design, and pinned by test_bash_tokens.py: callers use
# it to recognise the conventional exported-variable spelling.
ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*=\S*$")

# The same token shape, but case-insensitive (GH-1084). Deliberately a
# SEPARATE name rather than a widened ENV_VAR_RE, because the two have
# genuinely different jobs and GH-583/N24 is this module's cautionary tale
# about one name carrying two semantics:
#
#   ENV_VAR_RE           — "does this look like an env assignment?"
#   ANY_CASE_ENV_VAR_RE  — "is this token something OTHER than the program
#                           being run?", used to skip past prefixes while
#                           resolving a command's executable.
#
# For the second job, under-matching is the dangerous direction: POSIX
# permits lowercase names, so `foo=bar ./guarded.sh` would otherwise
# resolve its executable to `foo=bar` and let the guarded script through.
ANY_CASE_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")


@dataclass(frozen=True)
class _Wrapper:
    """A process wrapper that runs the rest of argv as a command.

    ``value_options`` consume the next token; ``positionals`` counts the
    operands taken before the wrapped command (``timeout``'s duration).
    """

    value_options: frozenset[str] = frozenset()
    positionals: int = 0
    # Options whose value is itself a command line, split into words in
    # place: `env -S 'python -c x'` runs `python -c x` (GH-1798).
    split_options: frozenset[str] = frozenset()


_COMMAND_WRAPPERS: dict[str, _Wrapper] = {
    "env": _Wrapper(
        value_options=frozenset({"-u", "--unset", "-C", "--chdir"}),
        split_options=frozenset({"-S", "--split-string"}),
    ),
    "timeout": _Wrapper(
        value_options=frozenset({"-s", "--signal", "-k", "--kill-after"}), positionals=1
    ),
    "nice": _Wrapper(value_options=frozenset({"-n", "--adjustment"})),
    "stdbuf": _Wrapper(value_options=frozenset({"-i", "-o", "-e"})),
    "nohup": _Wrapper(),
    "exec": _Wrapper(value_options=frozenset({"-a"})),
    "command": _Wrapper(),
    "time": _Wrapper(value_options=frozenset({"-f", "--format", "-o", "--output"})),
    # Runners that execute the command named in their arguments (GH-1774).
    "sudo": _Wrapper(
        value_options=frozenset(
            {
                "-u",
                "--user",
                "-g",
                "--group",
                "-h",
                "--host",
                "-p",
                "--prompt",
                "-C",
                "--close-from",
                "-D",
                "--chdir",
                "-R",
                "--chroot",
                "-T",
                "--command-timeout",
                "-U",
                "--other-user",
                "-r",
                "--role",
                "-t",
                "--type",
            }
        )
    ),
    "doas": _Wrapper(value_options=frozenset({"-u", "-C"})),
    # More runners that execute the rest of argv (GH-1798). chroot's
    # positional is the new root; its own options use the `=` form.
    "setsid": _Wrapper(),
    "pkexec": _Wrapper(value_options=frozenset({"--user"})),
    "chroot": _Wrapper(value_options=frozenset({"--userspec", "--groups"}), positionals=1),
    "nsenter": _Wrapper(
        value_options=frozenset({"-t", "--target", "-S", "--setuid", "-G", "--setgid"})
    ),
    # Tracers, schedulers and terminal helpers that exec the rest of argv
    # (GH-1998). taskset's and chrt's positional is the mask or priority.
    "strace": _Wrapper(
        value_options=frozenset(
            {"-o", "-e", "-p", "-s", "-u", "-E", "-a", "-b", "-I", "-O", "-S", "-P", "-X", "-U"}
            | {"--output", "--trace", "--signal", "--attach", "--string-limit", "--user"}
            | {"--env", "--columns", "--detach-on", "--interruptible", "--overhead"}
            | {"--summary-sort-by", "--trace-path", "--const-print-style", "--summary-columns"}
        )
    ),
    "ltrace": _Wrapper(
        value_options=frozenset(
            {"-o", "-e", "-p", "-s", "-u", "-a", "-n", "-l", "-L", "-x", "-A", "-D", "-F"}
            | {"--output", "--align", "--indent", "--library", "--config"}
        )
    ),
    "valgrind": _Wrapper(),
    "ionice": _Wrapper(value_options=frozenset({"-c", "--class", "-n", "--classdata"})),
    "taskset": _Wrapper(positionals=1),
    "chrt": _Wrapper(
        value_options=frozenset(
            {"-T", "-P", "-D", "--sched-runtime", "--sched-period", "--sched-deadline"}
        ),
        positionals=1,
    ),
    "unbuffer": _Wrapper(),
    # rlwrap's -a, -i, -m, -n, -o and -p take only an attached optional
    # value, so they are flags here.
    "rlwrap": _Wrapper(
        value_options=frozenset(
            {"-b", "-C", "-D", "-e", "-f", "-g", "-H", "-l", "-O", "-P", "-q"}
            | {"-s", "-S", "-t", "-w", "-z"}
        )
    ),
    "systemd-run": _Wrapper(
        value_options=frozenset(
            {"-u", "--unit", "-p", "--property", "-E", "--setenv", "--uid", "--gid"}
            | {"--nice", "--slice", "--description", "-M", "--machine", "-H", "--host"}
            | {"--working-directory", "--service-type", "--path-property", "--socket-property"}
            | {"--timer-property", "--on-active", "--on-boot", "--on-startup"}
            | {"--on-unit-active", "--on-unit-inactive", "--on-calendar"}
        )
    ),
    "firejail": _Wrapper(),
    "screen": _Wrapper(
        value_options=frozenset({"-S", "-c", "-e", "-h", "-p", "-s", "-t", "-T", "-X"})
    ),
    "xargs": _Wrapper(
        value_options=frozenset(
            {
                "-I",
                "-E",
                "-L",
                "-n",
                "-P",
                "-s",
                "-d",
                "-a",
                "--arg-file",
                "--delimiter",
                "--eof",
                "--max-args",
                "--max-chars",
                "--max-lines",
                "--max-procs",
                "--process-slot-var",
            }
        )
    ),
}


# The one redirect grammar (GH-1798): an optional fd number, then the
# operator. Whatever follows the operator in the same word is its target;
# a bare operator takes the next word. The scanner matches it against raw
# source, so a quoted or escaped `>` never reads as a redirect;
# `strip_command_wrappers` matches it against already-split tokens.
_REDIRECT_OPERATOR_RE = re.compile(r"\d*(?:<<<|<<-|<<|<>|<&|<|>>|>&|>\||>)|&>>|&>")
_HEREDOC_OPERATORS = frozenset({"<<", "<<-"})


def _bundle_value_index(*, token: str, value_options: frozenset[str]) -> int | None:
    """Index in ``token`` of a short-option bundle's first value letter.

    getopt ends a bundle at its first value-taking letter, and the rest of
    the token is that letter's value. ``None`` when ``token`` is not a
    bundle or carries no value letter.
    """
    if token.startswith("--") or not token.startswith("-") or len(token) < 2:
        return None
    for position, letter in enumerate(token[1:], start=1):
        if f"-{letter}" in value_options:
            return position
    return None


def _bundle_takes_next_value(*, token: str, value_options: frozenset[str]) -> bool:
    """True when a short-option bundle ends on a value option.

    ``sudo -iu postgres dropdb`` bundles ``-i`` with ``-u``; the bundle's
    last letter takes the next token. A value letter mid-bundle has its
    value attached (``-u5``), so nothing more is consumed.
    """
    if len(token) < 3:
        return False
    position = _bundle_value_index(token=token, value_options=value_options)
    return position == len(token) - 1


def _skip_options(*, parts: list[str], idx: int, value_options: frozenset[str]) -> int:
    while idx < len(parts) and parts[idx].startswith("-") and parts[idx] != "-":
        token = parts[idx]
        idx += 1
        if token == "--":
            break
        if token in value_options or _bundle_takes_next_value(
            token=token, value_options=value_options
        ):
            idx += 1
    return idx


def _split_string_value(
    *, token: str, following: str, wrapper: _Wrapper
) -> tuple[str, int] | None:
    """The command string ``token`` carries for a split option, and the
    number of words it spans, or ``None`` when it is not one.

    Covers ``--split-string X``, ``--split-string=X``, ``-S X``, ``-SX``
    and a bundle ending in or attaching to ``-S`` (``-iS X``, ``-iSX``).
    A bundle ends at its first value letter of any kind, so ``-uSTATE``
    unsets ``STATE`` rather than splitting ``TATE``.
    """
    options = wrapper.split_options
    if token.startswith("--"):
        name, equals, value = token.partition("=")
        if name not in options:
            return None
        return (value, 1) if equals else (following, 2)
    position = _bundle_value_index(token=token, value_options=wrapper.value_options | options)
    if position is None or f"-{token[position]}" not in options:
        return None
    attached = token[position + 1 :]
    return (attached, 1) if attached else (following, 2)


def _splice_split_strings(*, parts: list[str], idx: int, wrapper: _Wrapper) -> list[str]:
    """``parts`` with the first ``env -S`` string replaced by its words.

    Scans the wrapper's options from ``idx``. The spliced words are read
    as the wrapper's own arguments again, as ``env`` itself does.
    """
    scan = idx
    while scan < len(parts) and parts[scan].startswith("-") and parts[scan] != "--":
        token = parts[scan]
        following = parts[scan + 1] if scan + 1 < len(parts) else ""
        split = _split_string_value(token=token, following=following, wrapper=wrapper)
        if split is not None:
            command, consumed = split
            return [*parts[:scan], *split_tokens(command=command), *parts[scan + consumed :]]
        scan += 2 if token in wrapper.value_options else 1
    return parts


def _skip_wrapper_options(*, parts: list[str], idx: int, wrapper: _Wrapper) -> int:
    idx = _skip_options(parts=parts, idx=idx, value_options=wrapper.value_options)
    return min(idx + wrapper.positionals, len(parts))


def strip_command_wrappers(*, parts: list[str]) -> list[str]:
    """``parts`` from the program actually run, past env, wrappers and runners.

    ``FOO=1 timeout 30 nice -n 5 python -c …`` yields ``["python", "-c", …]``.
    Guards that judge ``parts[0]`` otherwise see ``timeout`` and abstain,
    which is the evasion GH-1630's review found for DX003 and DX004.
    ``sudo``, ``doas`` and ``xargs`` unwrap the same way (GH-1774), so
    ``sudo -u app python -c …`` is judged as the ``python`` call it is,
    and so do ``setsid``, ``pkexec``, ``chroot``, ``nsenter`` and the
    string ``env -S`` splits (GH-1798).
    A redirect may precede the program too: ``>/dev/null python -c …``.

    Raises :class:`CommandTooComplexError` past :data:`MAX_WRAPPER_STAGES`
    stacked wrappers; the caller must treat the command as unjudgeable.
    """
    return _wrapper_walk(parts=parts)[0]


def _wrapper_walk(*, parts: list[str]) -> tuple[list[str], list[list[str]]]:
    """The program's argv, and the argv from each wrapper stripped on the way.

    Each stage copies the rest of ``parts``, so a chain of ``k`` wrappers
    costs ``O(k²)``. Past :data:`MAX_WRAPPER_STAGES` the walk raises
    :class:`CommandTooComplexError` before copying another (GH-2017).
    """
    stages: list[list[str]] = []
    idx = 0
    while idx < len(parts):
        token = parts[idx]
        if ANY_CASE_ENV_VAR_RE.match(token):
            idx += 1
            continue
        redirect = _REDIRECT_OPERATOR_RE.match(token)
        if redirect:
            # A bare operator (`>`, `2>`) takes the next word as its target.
            idx += 1 if token[redirect.end() :] else 2
            continue
        wrapper = _COMMAND_WRAPPERS.get(token.rsplit("/", 1)[-1])
        if wrapper is None:
            break
        if len(stages) == MAX_WRAPPER_STAGES:
            raise CommandTooComplexError(f"over {MAX_WRAPPER_STAGES} stacked wrappers")
        if wrapper.split_options:
            parts = _splice_split_strings(parts=parts, idx=idx + 1, wrapper=wrapper)
        stages.append(parts[idx:])
        idx = _skip_wrapper_options(parts=parts, idx=idx + 1, wrapper=wrapper)
    return parts[idx:], stages


def split_tokens(*, command: str) -> list[str]:
    """Shell-split ``command``, falling back to whitespace on bad quoting.

    ``shlex.split`` raises on an unbalanced quote. Treating that as
    "cannot tokenize, therefore skip the check" would hand back an
    evasion, so callers get a best-effort token list instead.
    """
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


# Single- and double-quoted spans, quote-aware (GH-1350). A double-quoted
# span honours backslash-escaped quotes (`\"`) so it doesn't end early on
# `"she said \"hi\""`; both alternatives are DOTALL so a span embedding a
# real newline (a multi-line `-m` message, inline JSON/YAML) is captured
# whole rather than truncated at line end.
#
# Deliberately NOT used to feed command-substitution-depth checks: `$(...)`
# still executes inside double quotes in bash, so a caller counting nested
# substitutions must scan the ORIGINAL text there — this helper is for
# statement-separator counting (`;`, bare newline), where a literal
# separator character embedded in a quoted string is never a real shell
# boundary.
QUOTED_SPAN_RE = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", re.DOTALL)

LINE_CONTINUATION_RE = re.compile(r"\\\n")


def strip_quoted_spans(*, command: str) -> str:
    """Replace every single- or double-quoted span with an empty pair.

    See ``QUOTED_SPAN_RE`` for why this is scoped to statement-separator
    counting rather than command-substitution detection.
    """
    return QUOTED_SPAN_RE.sub("''", command)


def strip_line_continuations(*, command: str) -> str:
    """Collapse a backslash-newline continuation into a single space.

    A command wrapped across lines with a trailing ``\\`` is one logical
    statement, not a bare-newline chain — join the halves before any
    newline-based separator counting runs.
    """
    return LINE_CONTINUATION_RE.sub(" ", command)


# ``git -C <dir>`` at the start of a command — a boolean prefix probe.
# Used by the permission-audit model to classify a poisoned prefix.
GIT_C_PREFIX_RE = re.compile(r"^git\s+-C\s+")

# ``git -C <dir>`` anywhere in a command, capturing the directory argument
# (with optional single/double quotes). Used to rewrite the command back to
# a bare ``git`` invocation. Distinct semantics from GIT_C_PREFIX_RE: this
# one searches and captures rather than anchoring and probing.
GIT_C_DIR_RE = re.compile(r'\bgit\s+-C\s+("(?:[^"]+)"|\'(?:[^\']+)\'|\S+)')


def substitution_bodies(command: str, *, include_backticks: bool) -> list[str]:
    """Bodies of the command substitutions in ``command``.

    Depth-aware, so a nested substitution does not truncate its parent:
    ``$(python3 -c "$(echo x)")`` yields the whole ``python3 …`` body, not
    just the inner ``echo x``. A regex cannot do this — ``\\$\\(([^()]*)\\)``
    stops at the first inner paren and silently hands back only the
    innermost body, which is a detection gap for any caller checking what
    a substitution actually runs.

    Only the outermost bodies are returned; a caller that also wants the
    nested ones re-scans each result (see :func:`command_units`).

    ``include_backticks`` selects whether legacy `` `…` `` spans count.
    The interpreter guard wants them; DX001's subshell allow-list is
    specified against ``$( … )`` only and passes ``False`` so its
    behaviour is unchanged.

    An unbalanced opener is skipped rather than treated as extending to
    end-of-string — a truncated tail is not a command anyone ran.
    """
    return [
        command[span.start + span.opener : span.end - 1]
        for span in substitution_spans(command, include_backticks=include_backticks)
    ]


@dataclass(frozen=True)
class SubstitutionSpan:
    """Where an outermost substitution sits: ``command[start:end]`` is the
    whole ``$(…)`` or `` `…` ``, and ``opener`` is its opener's length."""

    start: int
    end: int
    opener: int


def substitution_spans(command: str, *, include_backticks: bool) -> list[SubstitutionSpan]:
    """The spans :func:`substitution_bodies` reads its bodies from.

    Each ``(`` is matched to its ``)`` in one pass, so a run of unbalanced
    ``$(`` openers stays linear instead of rescanning the tail from each
    one (GH-2010). A ``(`` closes where a depth count started at it first
    returns to zero, which is what a stack match finds.
    """
    closers = _matching_parens(command=command)
    spans: list[SubstitutionSpan] = []
    index = 0
    while index < len(command):
        if command.startswith("$(", index):
            close = closers.get(index + 1)
            if close is None:
                index += 1
                continue
            spans.append(SubstitutionSpan(start=index, end=close + 1, opener=2))
            index = close + 1
        elif include_backticks and command[index] == "`":
            close = command.find("`", index + 1)
            if close == -1:
                index += 1
                continue
            spans.append(SubstitutionSpan(start=index, end=close + 1, opener=1))
            index = close + 1
        else:
            index += 1
    return spans


def _matching_parens(*, command: str) -> dict[int, int]:
    """Each ``(``'s index mapped to its matching ``)``; an unclosed one is absent."""
    matches: dict[int, int] = {}
    open_parens: list[int] = []
    for index, char in enumerate(command):
        if char == "(":
            open_parens.append(index)
        elif char == ")" and open_parens:
            matches[open_parens.pop()] = index
    return matches


@lru_cache(maxsize=_LEX_CACHE_SIZE)
def command_units(*, command: str, include_remote: bool = True) -> tuple[str, ...]:
    """``command`` plus every command it nests in a substitution (GH-986).

    A substitution runs its body as its own command, so each body is a
    unit a guard must judge on its own terms. Flatten once per check: the
    guards run on every Bash call under a CI latency benchmark, so
    re-deriving units per sub-check repeats the scan on ordinary commands.

    The sweep re-scans every body because ``substitution_bodies`` returns
    only the outermost ones; that is what reaches a nested
    ``$(python3 -c "$(echo x)")``. Shared by DX003 and DX004 (GH-1732).

    A runner that executes a command given as an argument (``ssh host
    '…'``, ``su -c '…'``, ``docker run img …``, ``find -exec …``) nests a
    unit the same way a substitution does (GH-1774). ``include_remote=False``
    leaves out what runs on another host or in a container, and everything
    nested inside it, for checks that judge local paths.
    """
    return tuple(
        unit.command
        for unit in tagged_command_units(command=command)
        if include_remote or not unit.remote
    )


class CommandTooComplexError(Exception):
    """``command`` nests more than one hook call can expand in time (GH-2017).

    Not a :class:`ValueError`: callers skip an untokenizable command, and
    a command too complex to expand must be blocked, never skipped.
    """


# What one tagged_command_units call may expand beyond the command
# itself. A hook killed at its timeout is not a block (GH-2017).
MAX_NESTED_UNITS = 1024
MAX_NESTED_CHARS = 1024 * 1024
MAX_WRAPPER_STAGES = 64
# Per screen argv: what its `stuff`, `register` and `eval` arguments may
# expand to. A screen stage is scanned once per stacked wrapper.
MAX_SCREEN_CHARS = 128 * 1024
# Redirect slots one command may copy onto the segments of its groups.
MAX_GROUP_REDIRECT_SLOTS = 1024 * 1024


@dataclass
class ExpansionBudget:
    """Units and characters one walk may expand; past either it raises.

    A caller walking one command shares a single :func:`screen_budget`
    across every unit and wrapper stage it reads screen keys from: each
    stacked ``screen`` re-reads the same payload (GH-2017).
    """

    max_units: int = MAX_NESTED_UNITS
    max_chars: int = MAX_NESTED_CHARS
    units: int = 0
    chars: int = 0

    def charge(self, *, size: int) -> None:
        self.units += 1
        self.chars += size
        if self.units > self.max_units or self.chars > self.max_chars:
            raise CommandTooComplexError(
                f"over {self.max_units} nested commands or {self.max_chars} characters"
            )


def screen_budget() -> ExpansionBudget:
    """A fresh budget for the screen keys one command may type."""
    return ExpansionBudget(max_chars=MAX_SCREEN_CHARS)


def _budget_or_new(*, budget: ExpansionBudget | None) -> ExpansionBudget:
    return screen_budget() if budget is None else budget


@lru_cache(maxsize=_LEX_CACHE_SIZE)
def tagged_command_units(*, command: str) -> tuple[NestedCommand, ...]:
    """:func:`command_units`, each tagged with whether it runs remotely.

    One pass (GH-1798): a guard that needs both every unit and the remote
    flag used to flatten twice. A unit is remote when every path to it
    goes through ``ssh`` or a container; one local path makes it local,
    which is what flattening without the remote bodies used to decide.

    Every nested command found is charged, repeats included, so the walk
    is bounded by :data:`MAX_NESTED_UNITS` and :data:`MAX_NESTED_CHARS`.

    Raises :class:`CommandTooComplexError` past either cap; the caller
    must block the command.
    """
    budget = ExpansionBudget()
    screen = screen_budget()
    remote_by_unit = {command: False}
    pending = [command]
    while pending:
        unit = pending.pop()
        parent_remote = remote_by_unit[unit]
        bodies = [
            *(
                NestedCommand(command=body, remote=parent_remote)
                for body in substitution_bodies(unit, include_backticks=True)
            ),
            *(
                NestedCommand(command=nested.command, remote=parent_remote or nested.remote)
                for nested in _runner_bodies(unit=unit, screen_budget=screen)
            ),
        ]
        for body in bodies:
            if not body.command.strip():
                continue
            budget.charge(size=len(body.command))
            known = remote_by_unit.get(body.command)
            if known is None or (known and not body.remote):
                remote_by_unit[body.command] = body.remote
                pending.append(body.command)
    return tuple(
        NestedCommand(command=unit, remote=remote) for unit, remote in remote_by_unit.items()
    )


_PIPE_OPERATORS = frozenset({"|", "|&"})
# Openers the scanner emits as operator tokens, so the segmenter never
# guesses a substitution from the word before a `(`. A backtick both
# opens and closes; the segmenter tells the two apart.
_SUBSTITUTION_OPENERS = frozenset({"$(", "<(", ">(", "`"})
_PAREN_SUBSTITUTION_OPENERS = ("$(", "<(", ">(")
_PROCESS_SUBSTITUTION_REDIRECTS = {"<(": "<", ">(": ">"}
# How argv spells a word that is only a command substitution: its text is
# unknown until it runs, and the leading `$` tells a path guard so.
SUBSTITUTION_WORD = "$(...)"
# Where a substitution sits inside a raw argv word, until the segment is
# finalized. No shell word can hold a NUL, so command_segments drops any
# from its input and `$'\0'` decodes to nothing.
_SUBSTITUTION_MARK = "\0"
# Characters that start an operator ending one command (GH-1773). An
# unquoted newline ends a command the way `;` does.
_OPERATOR_CHARS = ";&|()\n"
_TWO_CHAR_OPERATORS = frozenset({";;", "&&", "||", "|&"})
# A set, not a string: after a quoted part `last_unquoted` is "", and
# `"" in "<>"` is True, which glued a background `&` onto `'a'&`.
_REDIRECT_CHARS = frozenset("<>")
# Not `\r`: bash does not split on it, so `git\rstatus` is one word.
_BLANKS = " \t"
_ANSI_C_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "e": "\x1b"}
_OCTAL_DIGITS = frozenset("01234567")
_OCTAL_ESCAPE_MAX_DIGITS = 3
# `$'\160ython3'` and `$'\x70ython3'` run python3, and only the scanner
# decodes them, so a probe that misses the raw text looks again at the
# decoded words.
_OCTAL_ESCAPE = re.compile(r"\\(?:[0-7]|[xuU][0-9A-Fa-f])")
_HEX_ESCAPE_WIDTHS = {"x": 2, "u": 4, "U": 8}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_MAX_CODE_POINT = 0x10FFFF
_SURROGATE_FIRST = 0xD800
_SURROGATE_LAST = 0xDFFF
_DOUBLE_QUOTE_ESCAPES = '$`"\\\n'

# Reserved words that may open a segment without being the program it
# runs: `if dropdb x; then …` and `do ruff check $f` both run the word
# after the keyword. Process wrappers (`time`, `exec`, `command`) are not
# here; `strip_command_wrappers` owns them, options and all.
SHELL_KEYWORDS = frozenset({"!", "{", "}", "if", "then", "else", "elif", "while", "until", "do"})

# Compound commands a redirect can follow (GH-1876): `while …; done > f`
# writes `f` from every command inside. `for` and `case` stay in argv as
# their segment's first word; a closer is dropped like `}`, so the
# redirect lands on a program-less segment and reaches the enclosed ones.
_COMPOUND_OPENERS = {"if": "if", "while": "do", "until": "do", "for": "do", "case": "case"}
_COMPOUND_CLOSERS = {"fi": "if", "done": "do", "esac": "case"}


class UntokenizableCommandError(ValueError):
    """Raised when a command cannot be split into segments.

    Callers decide explicitly whether that fails closed (a safety guard
    falls back to :func:`command_position_re`) or abstains (a friction
    rule has no invocation to anchor on).
    """


@dataclass(frozen=True)
class Redirect:
    """One redirection: its operator (fd number included) and target word.

    A heredoc's target is its delimiter; its body never reaches argv and
    is kept in ``body`` for a guard that judges what a shell reads.
    """

    operator: str
    target: str = ""
    body: str = field(default="", compare=False)

    @property
    def writes(self) -> bool:
        """True for an output redirect (``>``, ``2>>``, ``&>``, ``>&2``)."""
        return ">" in self.operator

    @property
    def feeds_inline_text(self) -> bool:
        """True for a heredoc or here-string: stdin is text in the command."""
        return self.operator.lstrip("0123456789").startswith("<<")

    @property
    def touches_no_file(self) -> bool:
        """True for ``/dev/null`` or an fd duplicate (``2>&1``, ``>&-``).

        An auto-approval (GH-1795) may vouch only for these: any other
        redirect reads or writes a file no allow-rule named.
        """
        operator = self.operator.lstrip("0123456789")
        if operator in (">&", "<&"):
            return self.target.isdigit() or self.target == "-"
        return not self.feeds_inline_text and self.target == "/dev/null"


@dataclass(frozen=True)
class CommandSegment:
    """One simple command: its argv, its redirects, and its opener.

    Redirect words and their targets are kept out of ``argv`` (GH-1798),
    wherever they sit, so ``python >/dev/null -c x`` and ``>/dev/null
    python -c x`` give the same argv.
    """

    argv: tuple[str, ...]
    opener: str = ""
    redirects: tuple[Redirect, ...] = ()

    @property
    def is_piped(self) -> bool:
        """True when the segment reads the previous segment's output."""
        return self.opener in _PIPE_OPERATORS


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    is_operator: bool = False
    redirect: str = ""
    # Any quote or backslash escape in the word. A quoted word is never a
    # reserved word to the shell: `'}'` is a command, not a group close.
    quoted: bool = False
    # No blank between this token and the previous one: `a$(b)c` is one
    # shell word made of three tokens.
    glued: bool = False
    # The lines a heredoc delimiter word introduces.
    heredoc_body: str = ""


class _Glue(Enum):
    """What a token glued to the previous one continues."""

    NONE = auto()
    WORD = auto()
    TARGET = auto()


class _WordState(Enum):
    START = auto()
    FD = auto()
    OPERATOR = auto()
    TARGET = auto()
    WORD = auto()
    BREAK = auto()


@dataclass
class _Scanner:
    """A quote-aware shell word scanner (GH-1773 review).

    shlex hands back ``';'`` and ``\\;`` as the same ``;`` token as a
    real operator, so a quoted or escaped operator split commands it
    did not end. This scanner marks a token as an operator only when
    the shell would: unquoted, unescaped, outside a word-internal
    redirect (``2>&1``, ``&>f``, ``>|f``). It also drops comments and
    heredoc bodies, which the shell never runs as commands here.
    """

    source: str
    index: int = 0

    def tokens(self) -> list[_Token]:
        tokens: list[_Token] = []
        heredocs: list[tuple[str, bool, int]] = []
        awaiting_delimiter: bool | None = None
        previous_end = -1
        while self.index < len(self.source):
            char = self.source[self.index]
            glued = self.index == previous_end
            if char in _BLANKS:
                self.index += 1
                continue
            if char == "\\" and self.source.startswith("\\\n", self.index):
                self.index += 2
                if glued:
                    previous_end = self.index
                continue
            if char == "#":
                self._skip_comment()
                continue
            if char == "`" or self.source.startswith(_PAREN_SUBSTITUTION_OPENERS, self.index):
                opener = "`" if char == "`" else self.source[self.index : self.index + 2]
                self.index += len(opener)
                tokens.append(_Token(text=opener, is_operator=True, glued=glued))
            elif char in _OPERATOR_CHARS and not self._is_redirect_ampersand():
                operator = self._operator()
                tokens.append(_Token(text=operator, is_operator=True, glued=glued))
                if operator == "\n" and heredocs:
                    self._read_heredoc_bodies(heredocs=heredocs, tokens=tokens)
                    heredocs = []
            else:
                redirect = _REDIRECT_OPERATOR_RE.match(self.source, self.index)
                operator = redirect.group() if redirect else ""
                word, quoted = self._word()
                tokens.append(_Token(text=word, redirect=operator, quoted=quoted, glued=glued))
                heredoc_operator = operator.lstrip("0123456789")
                if awaiting_delimiter is not None:
                    heredocs.append((word, awaiting_delimiter, len(tokens) - 1))
                    awaiting_delimiter = None
                elif heredoc_operator in _HEREDOC_OPERATORS:
                    strip_tabs = heredoc_operator == "<<-"
                    delimiter = word[len(operator) :]
                    if delimiter:
                        heredocs.append((delimiter, strip_tabs, len(tokens) - 1))
                    else:
                        awaiting_delimiter = strip_tabs
            previous_end = self.index
        return tokens

    @staticmethod
    def _advance(*, state: _WordState, char: str) -> _WordState:
        if char in _REDIRECT_CHARS:
            if state in (_WordState.START, _WordState.FD, _WordState.OPERATOR):
                return _WordState.OPERATOR
            return _WordState.BREAK
        if char in "&|":
            # Only a glued `&`/`|` gets here: `&>` opens a word, `>&` and
            # `>|` continue an operator, and `a&>f` starts a new word.
            if state in (_WordState.START, _WordState.OPERATOR):
                return _WordState.OPERATOR
            return _WordState.BREAK
        if char.isdigit() and state in (_WordState.START, _WordState.FD):
            return _WordState.FD
        if state in (_WordState.OPERATOR, _WordState.TARGET):
            return _WordState.TARGET
        return _WordState.WORD

    def _skip_comment(self) -> None:
        end = self.source.find("\n", self.index)
        self.index = len(self.source) if end == -1 else end

    def _is_redirect_ampersand(self) -> bool:
        return self.source.startswith("&>", self.index)

    def _operator(self) -> str:
        pair = self.source[self.index : self.index + 2]
        if pair in _TWO_CHAR_OPERATORS:
            self.index += 2
            return pair
        self.index += 1
        return self.source[self.index - 1]

    def _word(self) -> tuple[str, bool]:
        """The next word with its quoting removed, and whether any was removed."""
        chars: list[str] = []
        last_unquoted = ""
        quoted = False
        # Where the word stands against the redirect grammar: still at its
        # start, inside a leading fd number, inside the operator, or past
        # it. An unquoted `<`/`>` after anything else ends the word, the
        # way bash reads `echo a>f` as `echo a` plus `>f` (GH-1798).
        state = _WordState.START
        while self.index < len(self.source):
            char = self.source[self.index]
            if char in _BLANKS or char == "`" or self.source.startswith("$(", self.index):
                break
            if char in _OPERATOR_CHARS:
                glued = (
                    char == "&"
                    and (last_unquoted in _REDIRECT_CHARS or self._is_redirect_ampersand())
                ) or (char == "|" and last_unquoted == ">")
                if not glued:
                    break
            state = self._advance(state=state, char=char)
            if state is _WordState.BREAK:
                break
            if char == "\\":
                if self.source.startswith("\\\n", self.index):
                    self.index += 2
                    continue
                chars.append(self.source[self.index + 1 : self.index + 2])
                self.index += 2
                last_unquoted = ""
                quoted = True
            elif char == "$" and self.source.startswith("$'", self.index):
                chars.append(self._ansi_c_quoted())
                last_unquoted = ""
                quoted = True
            elif char == "'":
                chars.append(self._single_quoted())
                last_unquoted = ""
                quoted = True
            elif char == '"':
                chars.append(self._double_quoted())
                last_unquoted = ""
                quoted = True
            else:
                chars.append(char)
                self.index += 1
                last_unquoted = char
        return "".join(chars), quoted

    def _single_quoted(self) -> str:
        end = self.source.find("'", self.index + 1)
        if end == -1:
            raise UntokenizableCommandError("unterminated single quote")
        text = self.source[self.index + 1 : end]
        self.index = end + 1
        return text

    def _ansi_c_quoted(self) -> str:
        """``$'…'``: a backslash escapes the next character, ``\\'`` included.

        Reading it as a plain single-quoted span ends it at ``\\'``, and the
        quote parity then disagrees with bash: ``$'\\''; rm -rf ~; $'\\''``
        is two operators to bash and one argument to a naive scanner
        (GH-1795 review). Escapes are decoded only as far as a guard needs.
        A NUL ends the word, as it does for bash: ``$'rm\\0junk'`` runs
        ``rm``. No shell word can hold a NUL, and the segmenter uses NUL
        as its own substitution mark.
        """
        chars: list[str] = []
        truncated = False
        self.index += 2
        while self.index < len(self.source):
            char = self.source[self.index]
            if char == "'":
                self.index += 1
                return "".join(chars)
            if char == "\\" and self.index + 1 < len(self.source):
                decoded = self._ansi_c_escape()
            else:
                decoded = char
                self.index += 1
            truncated = truncated or decoded == "\0"
            if not truncated:
                chars.append(decoded)
        raise UntokenizableCommandError("unterminated ANSI-C quote")

    def _ansi_c_escape(self) -> str:
        escaped = self.source[self.index + 1]
        if escaped in _HEX_ESCAPE_WIDTHS:
            return self._ansi_c_hex_escape(width=_HEX_ESCAPE_WIDTHS[escaped])
        if escaped not in _OCTAL_DIGITS:
            self.index += 2
            return _ANSI_C_ESCAPES.get(escaped, escaped)
        end = self.index + 1
        limit = min(end + _OCTAL_ESCAPE_MAX_DIGITS, len(self.source))
        while end < limit and self.source[end] in _OCTAL_DIGITS:
            end += 1
        digits = self.source[self.index + 1 : end]
        self.index = end
        return chr(int(digits, 8) & 0xFF)

    def _ansi_c_hex_escape(self, *, width: int) -> str:
        """``\\xHH``, ``\\uHHHH`` or ``\\UHHHHHHHH``: ``$'\\x62q'`` is ``bq``
        (GH-2019). With no hex digit, bash keeps the escape as written."""
        start = self.index + 2
        end = start
        limit = min(start + width, len(self.source))
        while end < limit and self.source[end] in _HEX_DIGITS:
            end += 1
        self.index = end
        if end == start:
            return self.source[start - 2 : start]
        code = int(self.source[start:end], 16)
        if _SURROGATE_FIRST <= code <= _SURROGATE_LAST:
            raise UntokenizableCommandError("lone surrogate in an ANSI-C quote")
        return chr(code) if code <= _MAX_CODE_POINT else "�"

    def _double_quoted(self) -> str:
        chars: list[str] = []
        self.index += 1
        while self.index < len(self.source):
            char = self.source[self.index]
            if char == '"':
                self.index += 1
                return "".join(chars)
            following = self.source[self.index + 1 : self.index + 2]
            if char == "\\" and following and following in _DOUBLE_QUOTE_ESCAPES:
                chars.append("" if following == "\n" else following)
                self.index += 2
                continue
            chars.append(char)
            self.index += 1
        raise UntokenizableCommandError("unterminated double quote")

    def _read_heredoc_bodies(
        self, *, heredocs: list[tuple[str, bool, int]], tokens: list[_Token]
    ) -> None:
        """Consume each pending heredoc body and attach it to its delimiter token."""
        for delimiter, strip_tabs, position in heredocs:
            lines: list[str] = []
            while self.index < len(self.source):
                end = self.source.find("\n", self.index)
                line_end = len(self.source) if end == -1 else end
                line = self.source[self.index : line_end]
                self.index = line_end + 1 if end != -1 else line_end
                if strip_tabs:
                    line = line.lstrip("\t")
                if line == delimiter:
                    break
                lines.append(line)
            tokens[position] = replace(tokens[position], heredoc_body="\n".join(lines))


@lru_cache(maxsize=_LEX_CACHE_SIZE)
def command_segments(*, command: str) -> tuple[CommandSegment, ...]:
    """Split ``command`` into simple commands on every shell operator (GH-1773).

    Quote-aware: an operator that is quoted or escaped (``';'``, ``\\;``)
    stays an argument, and ``&`` inside a redirect (``2>&1``, ``&>f``)
    stays part of it. Splits on ``;``, ``&``, ``&&``, ``|``, ``||``,
    ``|&``, ``(``, ``)`` and newlines, drops comments and heredoc bodies,
    and drops a leading reserved word (:data:`SHELL_KEYWORDS`).
    Redirects go to :attr:`CommandSegment.redirects`, never to ``argv``.
    A redirect on a command group or subshell — ``{ echo hi; } > f``,
    ``(cat a b) > f`` — is also attributed to every segment inside the
    group (GH-1816): the shell applies it to the group as a whole, and a
    guard judging the verb would otherwise see a program-less trailing
    segment and nothing on ``echo``. The trailing segment stays, so a
    caller counting segments sees the same shape as before. A compound
    command is a group the same way (GH-1876): ``if …; fi > f``,
    ``while``/``until``/``for …; done > f`` and ``case …; esac > f``
    attribute ``f`` to every segment from the opening keyword's on,
    and ``fi``/``done``/``esac`` leave ``argv`` like ``}`` does.
    The scanner emits ``$(``, ``<(``, ``>(`` and backticks as operators
    (GH-1876). The command holding a substitution is one segment, before
    the body's: the words and redirects after the substitution continue
    it, so ``echo $(date) more > f`` is one ``echo`` writing ``f``. How a
    command substitution reads in ``argv`` is set by
    :func:`_finalized_argv`. A process substitution is kept as a
    target-less redirect (``cat <(a)``), and a substitution after a
    redirect operator is part of its target (``cat < <(a)`` reads
    ``<(``). A reserved word in case-pattern position is a pattern
    (``a|if)``). A closer with no matching opener, a quoted brace or
    keyword, and a ``)`` that ends a ``case`` pattern attribute nothing.
    Substitution bodies are not unwrapped here; :func:`command_units`
    hands each one over as its own command.

    Raises :class:`UntokenizableCommandError` on an unbalanced quote.
    Skipping such input silently was the evasion this function replaces,
    so every caller must choose its fallback.
    """
    source = command.replace(_SUBSTITUTION_MARK, "")
    return _Segmenter().run(tokens=_Scanner(source=source).tokens())


@dataclass
class _Held:
    """A substitution holder's state, kept unfinalized while its body is read.

    Finalizing the holder's argv on every opener made a command with
    ``k`` substitutions cost ``O(k²)`` (GH-2017). ``argv`` keeps a
    :data:`_SUBSTITUTION_MARK` where the substitution sits; ``glue`` is
    what a glued token after it extends.
    """

    argv: list[str]
    redirects: list[Redirect]
    glue: _Glue


@dataclass
class _Segmenter:
    """The state machine behind :func:`command_segments`."""

    segments: list[CommandSegment] = field(default_factory=list)
    argv: list[str] = field(default_factory=list)
    redirects: list[Redirect] = field(default_factory=list)
    opener: str = ""
    bare_operator: str | None = None
    # Open groups, innermost last: the opener and the index of the first
    # segment inside it. A substitution entry (`$`, or a backtick)
    # carries the index of the command that holds it instead. `if`, `do`
    # and `case` entries are compound commands; `case` also tells a
    # pattern's `)` apart from a subshell close.
    open_groups: list[tuple[str, int]] = field(default_factory=list)
    closed_group: tuple[int, int] | None = None
    # The command a closed substitution sits in. The words and redirects
    # after it continue that command: `echo $(date) more > f` runs `echo`
    # with `more` and writes `f` through it.
    resumed: int | None = None
    # Per open substitution's holder, what it had when the substitution
    # opened. Its segment is a placeholder until then (GH-2017).
    held: dict[int, _Held] = field(default_factory=dict)
    # What a token glued to the previous one extends: `a$(b)c` is one argv
    # word, `>o$(b)` one redirect target.
    glue: _Glue = _Glue.NONE
    # The next word is a case pattern, where `if)` names a pattern and
    # opens nothing; only `esac` keeps its meaning there.
    case_pattern: bool = False
    # The current segment is a case pattern list, so `|` starts another
    # pattern: `a|if)`.
    pattern_list: bool = False
    last_operator: str = ""
    group_redirect_budget: ExpansionBudget = field(
        default_factory=lambda: ExpansionBudget(
            max_units=MAX_GROUP_REDIRECT_SLOTS, max_chars=MAX_GROUP_REDIRECT_SLOTS
        )
    )

    def run(self, *, tokens: list[_Token]) -> tuple[CommandSegment, ...]:
        for token in tokens:
            if token.is_operator:
                self._operator(token=token)
            else:
                self._word(token=token)
        if self.bare_operator is not None:
            self.redirects.append(Redirect(operator=self.bare_operator))
        self._flush(next_opener="")
        for holder, held in self.held.items():
            placeholder = self.segments[holder]
            self.segments[holder] = CommandSegment(
                argv=_finalized_argv(argv=held.argv),
                opener=placeholder.opener,
                redirects=(*held.redirects, *placeholder.redirects),
            )
        return tuple(self.segments)

    def _current(self) -> CommandSegment:
        return CommandSegment(
            argv=_finalized_argv(argv=self.argv),
            opener=self.opener,
            redirects=tuple(self.redirects),
        )

    def _flush(self, *, next_opener: str) -> None:
        if self.redirects and self.closed_group is not None and not self.argv:
            _attribute_group_redirects(
                segments=self.segments,
                group=self.closed_group,
                redirects=self.redirects,
                budget=self.group_redirect_budget,
            )
        self.closed_group = None
        self.pattern_list = False
        if self.resumed is not None:
            self.segments[self.resumed] = self._current()
            self.resumed = None
        elif self.argv or self.redirects:
            self.segments.append(self._current())
        elif self.opener in _PIPE_OPERATORS:
            return
        self.argv = []
        self.redirects = []
        self.opener = next_opener

    def _operator(self, *, token: _Token) -> None:
        if token.text == "`" and self._innermost_group() == "`":
            self._close_substitution()
            return
        if token.text in _SUBSTITUTION_OPENERS:
            self.case_pattern = False
            self._open_substitution(opener=token.text, glued=token.glued)
            return
        self.glue = _Glue.NONE
        if self.bare_operator is not None:
            self.redirects.append(Redirect(operator=self.bare_operator))
            self.bare_operator = None
        if token.text == ")" and self._innermost_group() == "$(":
            self.case_pattern = False
            self._close_substitution()
            return
        # A newline ends a command the way `;` does.
        operator = ";" if token.text == "\n" else token.text
        self.case_pattern = self._pattern_follows(operator=operator)
        self.last_operator = operator
        self._flush(next_opener=operator)
        if operator == "(":
            self.open_groups.append(("(", len(self.segments)))
        elif operator == ")":
            self.closed_group = _close_group(
                open_groups=self.open_groups, closers=("(",), end=len(self.segments)
            )

    def _innermost_group(self) -> str:
        return self.open_groups[-1][0] if self.open_groups else ""

    def _pattern_follows(self, *, operator: str) -> bool:
        """True when the word after ``operator`` is a case pattern.

        A pattern follows ``;;``, ``;&`` and ``;;&``, the ``|`` of a
        pattern list, a ``case … in`` header, and the ``(`` that may open
        a pattern. A blank line between them changes nothing.
        """
        nothing_pending = not self.argv and not self.redirects
        header = self.argv[:1] == ["case"] and self.argv[2:3] == ["in"]
        if operator == "|":
            return self.pattern_list or (header and len(self.argv) > 3)
        if self._innermost_group() != "case":
            return False
        if operator == ";;":
            return True
        if operator == "&":
            return nothing_pending and self.last_operator in (";", ";;")
        if operator in (";", "("):
            ends_header = header and len(self.argv) == 3
            return ends_header or (nothing_pending and self.case_pattern)
        return False

    def _open_substitution(self, *, opener: str, glued: bool) -> None:
        """Store the command holding the substitution, then read its body.

        The holder is written now, so the body's segments follow it. A
        substitution right after a redirect operator, or glued to its
        target, is part of that target (``cat < <(a)``, ``>o$(a)``).
        Anywhere else a process substitution is a file the command reads
        or writes, kept as a target-less redirect, and a command
        substitution is a word (see :func:`_finalized_argv`).
        """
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
            self.argv[-1] += _SUBSTITUTION_MARK
            after = _Glue.WORD
        else:
            self.argv.append(_SUBSTITUTION_MARK)
            after = _Glue.WORD
        self.closed_group = None
        placeholder = CommandSegment(argv=(), opener=self.opener)
        if self.resumed is None:
            holder = len(self.segments)
            self.segments.append(placeholder)
        else:
            holder = self.resumed
            self.segments[holder] = placeholder
            self.resumed = None
        self.held[holder] = _Held(argv=self.argv, redirects=self.redirects, glue=after)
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
        held = self.held.pop(holder)
        placeholder = self.segments[holder]
        self.argv, self.glue = held.argv, held.glue
        self.redirects = [*held.redirects, *placeholder.redirects]
        self.opener = placeholder.opener
        self.resumed = holder

    def _extend_target(self, *, text: str) -> None:
        last = self.redirects[-1]
        self.redirects[-1] = replace(last, target=last.target + text)

    def _word(self, *, token: _Token) -> None:
        glue, self.glue = self.glue, _Glue.NONE
        case_pattern, self.case_pattern = self.case_pattern, False
        if self.bare_operator is not None:
            self.redirects.append(
                Redirect(operator=self.bare_operator, target=token.text, body=token.heredoc_body)
            )
            self.bare_operator = None
            self.glue = _Glue.TARGET
            return
        if token.glued and glue is _Glue.TARGET and not token.redirect:
            self._extend_target(text=token.text)
            self.glue = _Glue.TARGET
            return
        if token.redirect:
            target = token.text[len(token.redirect) :]
            if target:
                self.redirects.append(
                    Redirect(operator=token.redirect, target=target, body=token.heredoc_body)
                )
                self.glue = _Glue.TARGET
            else:
                self.bare_operator = token.redirect
            return
        # A reserved word counts only where a command starts: unquoted,
        # first in its segment, and not continuing a command after a
        # substitution (`echo $(date) case` passes `case` to echo).
        starts_command = (
            not self.argv
            and not token.quoted
            and self.resumed is None
            and not (case_pattern and token.text != "esac")
        )
        if starts_command and token.text in _COMPOUND_CLOSERS:
            self.closed_group = _close_group(
                open_groups=self.open_groups,
                closers=(_COMPOUND_CLOSERS[token.text],),
                end=len(self.segments),
            )
            return
        if starts_command and token.text in _COMPOUND_OPENERS:
            self.open_groups.append((_COMPOUND_OPENERS[token.text], len(self.segments)))
        if starts_command and token.text in SHELL_KEYWORDS:
            if token.text == "{":
                self.open_groups.append(("{", len(self.segments)))
            elif token.text == "}":
                self.closed_group = _close_group(
                    open_groups=self.open_groups, closers=("{",), end=len(self.segments)
                )
            return
        self.closed_group = None
        if token.glued and glue is _Glue.WORD:
            self.argv[-1] += token.text
        else:
            self.argv.append(token.text)
        self.pattern_list = self.pattern_list or case_pattern
        self.glue = _Glue.WORD


def _finalized_argv(*, argv: list[str]) -> tuple[str, ...]:
    """``argv`` with each command substitution spelled for a guard.

    A substitution's output is unknown, so a guard is shown the literal
    text it can still judge. A word that is only substitutions becomes
    :data:`SUBSTITUTION_WORD` and keeps its slot (``cp $(a) dest`` has two
    operands). One glued inside a word keeps the marker (``docs/$(a).py``
    still ends in ``.py``), while one at a word's edge is dropped
    (``$(a)psql`` runs ``psql``, ``x.py$(a)`` writes ``x.py``). Leading
    substitution-only words are dropped too, so ``$(a) cp x y`` is judged
    as the ``cp`` it may well run.
    """
    start = 0
    while start < len(argv) and argv[start] and not argv[start].strip(_SUBSTITUTION_MARK):
        start += 1
    return tuple(_finalized_word(word=word) for word in argv[start:])


def _finalized_word(*, word: str) -> str:
    if _SUBSTITUTION_MARK not in word:
        return word
    literal = word.strip(_SUBSTITUTION_MARK)
    if not literal:
        return SUBSTITUTION_WORD
    return literal.replace(_SUBSTITUTION_MARK, SUBSTITUTION_WORD)


def _close_group(
    *, open_groups: list[tuple[str, int]], closers: tuple[str, ...], end: int
) -> tuple[int, int] | None:
    """Pop the innermost group when ``closers`` names its opener.

    Returns the segment range a redirect after the closer applies to. A
    closer with no matching opener — a stray ``}``, a ``)`` closing a
    ``{``, or the ``)`` that ends a ``case`` pattern — pops nothing and
    returns None.
    """
    if not open_groups or open_groups[-1][0] not in closers:
        return None
    _, start = open_groups.pop()
    return start, end


def _attribute_group_redirects(
    *,
    segments: list[CommandSegment],
    group: tuple[int, int],
    redirects: list[Redirect],
    budget: ExpansionBudget,
) -> None:
    """Add a group's redirects to every segment the group encloses.

    Over-approximates on purpose: ``{ a | b; } > f`` redirects only
    ``b``'s stdout, but a guard that sees the redirect on ``a`` too can
    only block more, never less (GH-1816).

    Nested redirected groups copy ever longer redirect tuples, cubic in
    the depth, so the slots are charged to ``budget`` first (GH-2017).
    """
    start, end = group
    added = tuple(redirects)
    budget.charge(
        size=sum(len(segments[index].redirects) + len(added) for index in range(start, end))
    )
    for index in range(start, end):
        segment = segments[index]
        segments[index] = replace(segment, redirects=segment.redirects + added)


def is_simple_command(*, command: str) -> bool:
    """True when ``command`` runs exactly one command and touches no file.

    The precondition for an auto-approval that matched a rule against the
    whole string (GH-1795): `foo && rm -rf ~` starts with an allowed `foo`
    but runs two commands, and `foo > ~/.bashrc` writes a file the rule
    never named. One segment, no substitution, no runner body, only
    redirects that touch no file, and tokenizable, or it is not simple.
    A command too complex to expand is not simple either (GH-2017).
    """
    try:
        if len(command_units(command=command)) != 1:
            return False
        segments = command_segments(command=command)
    except (UntokenizableCommandError, CommandTooComplexError):
        return False
    return len(segments) == 1 and all(r.touches_no_file for r in segments[0].redirects)


def segment_programs(*, command: str) -> list[tuple[CommandSegment, list[str]]]:
    """Each segment of ``command`` with the argv of the program it runs.

    Wrappers, runners and env assignments are stripped
    (:func:`strip_command_wrappers`), and a segment that runs nothing
    (``FOO=1``, ``> f``) is skipped. This is the loop every guard used to
    write for itself (GH-1798).

    Raises :class:`UntokenizableCommandError` like :func:`command_segments`,
    so a caller picks its own fallback.
    """
    return [
        (segment, parts)
        for segment in command_segments(command=command)
        if (parts := strip_command_wrappers(parts=list(segment.argv)))
    ]


# A command boundary: start of input, a shell operator, or the opening
# quote of a word (the command string `su -c '…` or `ssh host '…` runs).
_COMMAND_BOUNDARY = r"(?:^|[|;&(\n{]|\s['\"])\s*"
_ENV_ASSIGNMENTS = r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
# Redirects ahead of the program, attached (`2>/dev/null`) or bare
# (`> out`), as `strip_command_wrappers` skips them on the tokenized path.
_LEADING_REDIRECTS = r"(?:(?:\d+|&)?[<>][<>&|]*(?:\S+|\s+\S+)\s+)*"
_WRAPPER_NAMES = "|".join(sorted(_COMMAND_WRAPPERS))
_DIRECTORY = r"(?:[\w./~-]*/)?"
# An option with at most one value word, so `sudo -u app` and
# `timeout 30` are both seen past. Over-reading a word is the safe
# direction here: the program can still match after it.
# Neither a value nor an ssh host starts with a digit or is a bare
# wrapper name: such a word already parses as an option or as
# the next wrapper. With one parse per word, a failed search is linear
# instead of 2^n (GH-2005 review). The ssh host is optional, which only
# widens what matches: the fail-closed direction.
_NOT_A_WRAPPER = rf"(?!{_DIRECTORY}(?:{_WRAPPER_NAMES}|ssh)\s)"
_WRAPPER_VALUE = rf"{_NOT_A_WRAPPER}[^\s|;&\d-]\S*\s+"
_SSH_HOST = rf"{_NOT_A_WRAPPER}[^\s|;&\d-]\S*\s+"
_WRAPPER_OPTIONS = rf"(?:(?:-\S*|\d\S*)\s+(?:{_WRAPPER_VALUE})?)*"
_WRAPPER_PREFIX = (
    rf"(?:{_DIRECTORY}(?:{_WRAPPER_NAMES})\s+{_WRAPPER_OPTIONS}"
    rf"|{_DIRECTORY}ssh\s+{_WRAPPER_OPTIONS}(?:{_SSH_HOST}{_WRAPPER_OPTIONS})?)*"
)


def command_position_re(*, program: str, word_end: bool = True) -> re.Pattern[str]:
    """Match ``program`` in command position, not as an argument (GH-971).

    ``program`` is a regex fragment, followed by a word boundary unless
    ``word_end`` is false: ``[$`]`` starts a computed name, and no word
    boundary follows a ``$``. The match must follow a command
    boundary, optionally behind env assignments, wrappers, runners and
    their option values (``sudo -u app``, ``timeout 30``, ``ssh host``)
    and a directory prefix (``/bin/sh``). A bare word search would also
    match a filename argument such as ``bin/x.sh``.

    This is the fail-closed fallback for :class:`UntokenizableCommandError`,
    which is why it also treats an opening quote as a boundary: an
    unbalanced quote usually sits in the command string a runner was
    handed (``su -c 'dropdb x``). It over-matches by design.
    """
    return re.compile(
        _COMMAND_BOUNDARY
        + _LEADING_REDIRECTS
        + _ENV_ASSIGNMENTS
        + _WRAPPER_PREFIX
        + _DIRECTORY
        + r"(?:"
        + program
        + (r")\b" if word_end else ")")
    )


# Words after which the next word is still in command position. `time`
# takes options, so it is read as a runner instead.
_FALLBACK_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "!", "coproc", "}"}
)
# The runners whose later words may be the program they run,
# `_FALLBACK_RUNNERS`, are derived from the stdin readers further down,
# so the tokenized walk and this fallback cannot drift apart.
# Container CLIs run the words after one of these verbs.
_FALLBACK_VERB_RUNNERS = frozenset(
    {"docker", "podman", "kubectl", "lxc", "incus", "crictl", "nerdctl", "oc", "docker-compose"}
)
_FALLBACK_RUNNER_VERBS = frozenset({"exec", "run", "debug"})
_FALLBACK_EXEC_OPTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# A word runs on across `$(…)` and a backquoted span (`p$()sql`), and a
# `{` opens a group only as a word of its own (`{psql,-d,x}` is a word).
# A span that does not close stops at the next paren or line end, so no
# character is read by more than two attempts.
# A backslash takes the next non-blank character into the word, so `a\;`
# is one word and `a\\;` ends before the `;` (GH-2010). Every alternative
# of the word loop starts on a distinct character class, except the
# escape pair, which is tried before the lone backslash; the loop never
# has to give characters back, so the scan stays linear.
_FALLBACK_TOKEN_RE = re.compile(
    r"[|;&()\n]|\{(?=\s|$)|(?:\$\([^()\n]*\)|`[^`\n]*`|\\\S|\\|[^\s|;&()\\])+"
)
# A program word the caller must read by decoding or by its letters:
# escapes, substitutions and brace lists (GH-2010).
_FALLBACK_SHAPE_RE = re.compile(r"\\|\$\(|`|\{|\.\.")
SHAPED_CALL = "?"
_FALLBACK_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_FALLBACK_REDIRECT_RE = re.compile(r"\d*[<>]")
_FALLBACK_BARE_REDIRECT_RE = re.compile(r"\d*[<>]+[&|]?")
_FALLBACK_REDIRECT_CHAR_RE = re.compile(r"[<>]")
FALLBACK_MAX_ARGS = 32


@dataclass(frozen=True)
class FallbackCall:
    """A program word :func:`fallback_calls` found, and the words after it.

    ``args`` holds at most :data:`FALLBACK_MAX_ARGS` words. ``truncated``
    says the simple command went on past them. ``word`` is the program
    word as written; a :data:`SHAPED_CALL` is left to the caller to read.
    """

    name: str
    end: int
    args: tuple[str, ...]
    truncated: bool
    word: str = ""


def _fallback_bare(*, word: str) -> str:
    """``word`` without its quoting: ``ps''ql``, ``"psql"``, ``$'psql'``
    and ``\\psql`` all run psql."""
    if word[:2] in ("$'", '$"'):
        word = word[1:]
    return word.replace("'", "").replace('"', "").replace("\\", "")


# An assigned value that runs on into the next word: `FOO=a\ b psql`.
_ESCAPED_BLANK = "\\"
_ANSI_C_QUOTE = "$'"


def _open_value(*, word: str, quote: str = "") -> str:
    """What keeps an assigned value open past ``word``: the quote it is
    still inside, :data:`_ESCAPED_BLANK` when it ends on an escaped blank,
    or nothing. ``quote`` is the quote the value was inside before ``word``.

    A backslash escapes the next character outside quotes, inside double
    quotes and inside ``$'…'``, so only a quote after an odd run of them is
    escaped (GH-2010). Inside single quotes a backslash is literal.
    """
    escaped = False
    previous = ""
    for char in word:
        if escaped:
            escaped = False
            previous = ""
            continue
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote[-1] else quote
        elif char == "'":
            quote = _ANSI_C_QUOTE if previous == "$" else char
        elif char == '"':
            quote = char
        previous = char
    if escaped and not quote:
        return _ESCAPED_BLANK
    return quote


@dataclass
class _OpenCall:
    name: str
    end: int
    args: list[str]
    word: str

    def closed(self, *, truncated: bool) -> FallbackCall:
        return FallbackCall(
            name=self.name,
            end=self.end,
            args=tuple(self.args),
            truncated=truncated,
            word=self.word,
        )


def fallback_calls(
    *,
    text: str,
    names: frozenset[str],
    computed: bool = False,
    shaped: bool = False,
) -> list[FallbackCall]:
    """Every word of ``text`` in ``names`` that may run as a program.

    The keyword and runner half of the fallback for
    :class:`UntokenizableCommandError` (GH-2010 H-E), next to
    :func:`command_position_re`. A word counts in command position, which
    survives shell keywords (``then``, ``do``, ``!``), env assignments
    and redirects, or anywhere after a runner (``watch``, ``eval``,
    ``flock``, a wrapper, a shell, ``su``, ``docker exec``) or find's
    ``-exec`` in the same simple command. Quotes around a word and its
    directory are ignored. ``computed`` also counts a word that opens on
    ``$`` or a backtick, reported as ``$``. ``shaped`` also counts a word
    holding an escape, a substitution or a brace list, reported as
    :data:`SHAPED_CALL` for the caller to decode or read by its letters.

    One pass over the tokens, and each call copies at most
    :data:`FALLBACK_MAX_ARGS` words, so the work is linear in ``text``.
    """
    calls: list[FallbackCall] = []
    open_calls: list[_OpenCall] = []
    at_command = True
    in_runner = False
    awaits_verb = False
    skip_next = False
    open_quote = ""
    for match in _FALLBACK_TOKEN_RE.finditer(text):
        word = match.group()
        if len(word) == 1 and word in "|;&(){\n":
            calls.extend(call.closed(truncated=False) for call in open_calls)
            open_calls = []
            # An open quote survives: `FOO='a;b' psql` still runs psql.
            at_command, in_runner, awaits_verb, skip_next = True, False, False, False
            continue
        still_open: list[_OpenCall] = []
        for call in open_calls:
            if len(call.args) == FALLBACK_MAX_ARGS:
                calls.append(call.closed(truncated=True))
                continue
            call.args.append(word)
            still_open.append(call)
        open_calls = still_open
        if skip_next:
            skip_next = False
            continue
        if open_quote:
            # The rest of an assigned value with a blank: `FOO='a b' psql`,
            # or one that runs on past an escaped blank: `FOO=a\ b psql`.
            inside = "" if open_quote == _ESCAPED_BLANK else open_quote
            open_quote = _open_value(word=word, quote=inside)
            continue
        bare = _fallback_bare(word=word)
        # A redirect may be glued to the program: `psql<<EOF`.
        name = _FALLBACK_REDIRECT_CHAR_RE.split(bare, maxsplit=1)[0].rsplit("/", 1)[-1]
        if at_command or in_runner:
            call_name = _fallback_call_name(
                word=word, bare=bare, name=name, names=names, computed=computed, shaped=shaped
            )
            if call_name:
                open_calls.append(_OpenCall(name=call_name, end=match.end(), args=[], word=word))
                at_command = False
                continue
        if not at_command:
            in_runner = (
                in_runner
                or bare in _FALLBACK_EXEC_OPTIONS
                or (awaits_verb and bare in _FALLBACK_RUNNER_VERBS)
            )
            continue
        if bare in _FALLBACK_KEYWORDS:
            continue
        if _FALLBACK_ASSIGNMENT_RE.match(bare):
            open_quote = _open_value(word=word)
            continue
        if _FALLBACK_REDIRECT_RE.match(bare):
            skip_next = bool(_FALLBACK_BARE_REDIRECT_RE.fullmatch(bare))
            continue
        at_command = False
        in_runner = name in _FALLBACK_RUNNERS
        awaits_verb = name in _FALLBACK_VERB_RUNNERS
    calls.extend(call.closed(truncated=False) for call in open_calls)
    return calls


def _fallback_call_name(
    *,
    word: str,
    bare: str,
    name: str,
    names: frozenset[str],
    computed: bool,
    shaped: bool,
) -> str | None:
    """The name a program-position word is reported under, if any."""
    if name in names:
        return name
    if computed and bare[:1] in ("$", "`"):
        return "$"
    # `FOO=a\'b` assigns; it is never the program, however it is spelled.
    if shaped and _FALLBACK_SHAPE_RE.search(word) and not _FALLBACK_ASSIGNMENT_RE.match(bare):
        return SHAPED_CALL
    return None


@dataclass(frozen=True)
class NestedCommand:
    """A command a runner executes, and whether it runs on another host.

    ``remote`` marks a command run over ``ssh`` or inside a container,
    where a path names the remote filesystem, not this checkout.
    """

    command: str
    remote: bool = False
    # Typed keystrokes that move the cursor or recall history, so the
    # line the shell runs cannot be rebuilt from `command` (GH-2001).
    opaque: bool = False


_SSH_VALUE_OPTIONS = frozenset(
    {"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m"}
    | {"-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w"}
)
_OP_RUN_VALUE_OPTIONS = frozenset({"--env-file", "--environment"})
# CLIs that run a command in a container or pod. Their subcommands and
# option sets are too many to parse, so every argument suffix that starts
# at a plain word is judged as a candidate command: `docker run --rm img
# dropdb x` yields `dropdb x` among its candidates.
_CONTAINER_CLIS = frozenset({"docker", "podman", "nerdctl", "kubectl", "oc"})
_SU_RUNNERS = frozenset({"su", "runuser"})
_SU_COMMAND_OPTIONS = frozenset({"-c", "--command", "--session-command"})
_FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_EXEC_TERMINATORS = frozenset({";", "+"})
# Runners that re-read their arguments as one shell command line
# (GH-1798): `eval` and `watch` join them; `flock` takes a `-c` string or
# runs the words after its lock file.
_FLOCK_VALUE_OPTIONS = frozenset({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"})
_FLOCK_COMMAND_OPTIONS = frozenset({"-c", "--command"})
_WATCH_VALUE_OPTIONS = frozenset({"-n", "--interval", "-q", "--equexit"})
# Search tools with an option naming a program they run (GH-1809):
# `rg --pre psql pattern` runs psql on every file it searches.
_PROGRAM_OPTIONS: dict[str, frozenset[str]] = {
    "rg": frozenset({"--pre", "--hostname-bin"}),
    "ag": frozenset({"--pager"}),
    "ack": frozenset({"--pager"}),
    "man": frozenset({"-P", "--pager"}),
    # `script -c 'cmd'` runs a command string (GH-1998).
    "script": frozenset({"-c", "--command"}),
}
# tmux subcommands whose trailing words are a shell command (GH-1998).
_TMUX_COMMAND_SUBCOMMANDS = frozenset(
    {"new-session", "new", "new-window", "neww", "split-window", "splitw"}
    | {"respawn-pane", "respawnp", "respawn-window", "respawnw", "run-shell", "run"}
    | {"send-keys", "send"}
)
_TMUX_VALUE_OPTIONS = frozenset(
    {"-c", "-e", "-F", "-n", "-s", "-t", "-x", "-y", "-l", "-f", "-L", "-S", "-N"}
)
# Keystroke runners (GH-2001): `tmux send-keys` and `screen -X stuff`
# type into a shell, so the typed line is a command. tmux's own `-c`
# (before any subcommand) runs a shell command too.
_LEGACY_TMUX_KEY_NAMES = frozenset({"Enter", "C-m", "KPEnter"})
# tmux resolves an alias, a full name or an unambiguous prefix
# (`send-k`) to a command, so names are canonicalized before matching.
_TMUX_ALIASES = {
    "send": "send-keys",
    "new": "new-session",
    "neww": "new-window",
    "splitw": "split-window",
    "respawnp": "respawn-pane",
    "respawnw": "respawn-window",
    "run": "run-shell",
    "setb": "set-buffer",
    "loadb": "load-buffer",
    "pasteb": "paste-buffer",
    "popup": "display-popup",
    "if": "if-shell",
    "pipep": "pipe-pane",
    "bind": "bind-key",
    "confirm": "confirm-before",
    "menu": "display-menu",
    "source": "source-file",
}
_TMUX_COMMAND_NAMES = frozenset(_TMUX_ALIASES.values()) | {
    "command-prompt",
    "set-hook",
    "load-buffer",
    "source-file",
}
_TMUX_SHELL_COMMANDS = frozenset(
    {"new-session", "new-window", "split-window", "respawn-pane", "respawn-window", "run-shell"}
)
_TMUX_SEND_KEYS = "send-keys"
_TMUX_SET_BUFFER = "set-buffer"
_TMUX_SEND_VALUE_OPTIONS = frozenset({"-c", "-N", "-t"})
_TMUX_SET_BUFFER_VALUE_OPTIONS = frozenset({"-b", "-n", "-t"})
# An unparseable -H word: typed as a control key, so the line turns opaque.
_UNKNOWN_KEY = "\x00"
_TMUX_GLOBAL_COMMAND_OPTIONS = frozenset({"-c"})
_TMUX_GLOBAL_VALUE_OPTIONS = frozenset({"-c", "-f", "-L", "-S", "-T"})
_TMUX_SERVER_OPTIONS = frozenset({"-L", "-S"})
_TMUX_TARGET_OPTIONS = frozenset({"-t", "-b"})
_SCREEN_TARGET_OPTIONS = frozenset({"-S", "-p", "-r", "-x"})
# Commands that move the focus, so a later piece typed without `-t`
# lands in a pane the reader cannot name (GH-2010).
_TMUX_FOCUS_ALIASES = {
    "selectp": "select-pane",
    "selectw": "select-window",
    "next": "next-window",
    "prev": "previous-window",
    "last": "last-window",
    "lastp": "last-pane",
    "switchc": "switch-client",
    "swapp": "swap-pane",
    "swapw": "swap-window",
    "rotatew": "rotate-window",
    "joinp": "join-pane",
    "movep": "move-pane",
    "breakp": "break-pane",
    "killp": "kill-pane",
    "killw": "kill-window",
    "attach": "attach-session",
    "neww": "new-window",
    "splitw": "split-window",
    "new": "new-session",
    "findw": "find-window",
    "linkw": "link-window",
    "unlinkw": "unlink-window",
    "movew": "move-window",
}
_TMUX_FOCUS_COMMANDS = frozenset(_TMUX_FOCUS_ALIASES.values()) | {
    "copy-mode",
    "choose-tree",
    "choose-window",
    "choose-session",
    "choose-client",
    "kill-session",
    "kill-server",
}
_SCREEN_FOCUS_COMMANDS = frozenset(
    {"select", "next", "prev", "other", "focus", "screen", "split", "remove", "kill", "only"}
    | {"at", "source"}
)
_UNKNOWN_TARGET = "?"
# A target computed at run time cannot be compared with another one.
_UNREADABLE_TARGET_MARKS = ("$", "`")
# tmux commands that run tmux commands given as arguments (GH-2010).
_TMUX_BIND_KEY = "bind-key"
_TMUX_BIND_VALUE_OPTIONS = frozenset({"-T", "-N"})
_TMUX_SOURCE_FILE = "source-file"
_TMUX_CARRIERS = frozenset(
    {"if-shell", "confirm-before", "command-prompt", "set-hook", _TMUX_BIND_KEY}
    | {"display-menu", "run-shell"}
)
# What a terminal multiplexer reads from the environment to pick its
# server, session or pane; setting or unsetting it retargets the keys.
_TERMINAL_ENV_RE = re.compile(
    r"^(?:-[uEe]|--unset=?|--setenv=|--env=)?(?:TMUX\w*|STY|SCREENDIR)(?:\+?=|$)"
)
# Wrappers that start the program with a reset environment, or in another
# namespace, machine or sandbox where another server answers.
_ENV_RESETTING_WRAPPERS = frozenset(
    {"sudo", "doas", "su", "runuser", "pkexec", "sg", "chroot"}
    | {"nsenter", "systemd-run", "firejail"}
)
_ENV_CLEARING_LONG_OPTION = "--ignore-environment"
_ENV_CLEARING_LETTER = "i"
_ENV_VALUE_OPTIONS = (
    _COMMAND_WRAPPERS["env"].value_options | _COMMAND_WRAPPERS["env"].split_options
)
# An assignment whose name is computed may set any variable (GH-2010).
_COMPUTED_NAME_RE = re.compile(r"^[^=]*[$`][^=]*=")
_EXPORTING_BUILTINS = frozenset({"export", "declare", "typeset", "local", "readonly"})
# Units are visited in stack order, not text order, so up to this many
# typing units are replayed in every order (4! = 24 lines at most).
_MAX_REORDERED_UNITS = 4
_TMUX_SEPARATOR = ";"
_ESCAPED_TMUX_SEPARATOR = f"\\{_TMUX_SEPARATOR}"
_LINE_END_KEYS = frozenset(
    {"Enter", "C-m", "C-M", "C-j", "C-J", "KPEnter", "^M", "^J", "\n", "\r"}
)
_BLANK_KEYS = {"Space": " ", "Tab": "\t", "C-i": "\t", "^I": "\t", "\t": "\t"}
_ERASE_KEYS = frozenset({"BSpace", "C-h", "C-H", "^H", "C-?", "^?", "\b", "\x7f"})
_KILL_LINE_KEYS = frozenset({"C-c", "C-C", "C-u", "C-U", "^C", "^U", "\x03", "\x15"})
_NAMED_KEYS = frozenset(
    {"Up", "Down", "Left", "Right", "Home", "End", "Escape", "BTab", "DC", "IC"}
    | {"Delete", "Insert", "NPage", "PPage", "PageDown", "PageUp", "PgDn", "PgUp"}
)
_MODIFIED_KEY_RE = re.compile(r"^(?:[CMS]-)+.+$|^\^.$|^F\d{1,2}$")
_SCREEN_STUFF = "stuff"
_SCREEN_EVAL = "eval"
_SCREEN_REGISTER = "register"
_SCREEN_REGISTER_VALUE_OPTIONS = frozenset({"-e"})
_SCREEN_ESCAPE_RE = re.compile(r"\\([0-7]{1,3})|\\(.)|\^(.)", re.DOTALL)
_SCREEN_BACKSLASH_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "e": "\x1b", "a": "\a"}
_ASCII_CONTROL_MASK = 0x1F
_HEX_BASE = 16
_OCTAL_BASE = 8
_PARALLEL_VALUE_OPTIONS = frozenset(
    {"-j", "--jobs", "-S", "--sshlogin", "-a", "--arg-file", "-d", "--delimiter"}
    | {"-E", "-I", "--colsep", "-C", "--joblog", "--results", "--tmpdir", "-n", "-N"}
    | {"-L", "-P", "--timeout", "--delay"}
)
_PARALLEL_SEPARATORS = frozenset({":::", "::::", ":::+", "::::+"})
_RUNNER_NAMES = "|".join(
    sorted(
        {
            "ssh",
            "op",
            "find",
            "eval",
            "watch",
            "flock",
            "gdb",
            "tmux",
            "screen",
            "git",
            "parallel",
            *_CONTAINER_CLIS,
            *_SU_RUNNERS,
            *_PROGRAM_OPTIONS,
        }
    )
)
_SHELL_QUOTING = str.maketrans("", "", "\"'\\")


def without_shell_quoting(*, text: str) -> str:
    """``text`` minus quote and escape characters, for word probes.

    ``s''sh`` and ``b\\q`` run ``ssh`` and ``bq`` while the raw text names
    neither, so a probe that gates a check must search this instead.
    """
    return text.translate(_SHELL_QUOTING)


@dataclass(frozen=True)
class ProgramProbe:
    """A cheap gate: could ``command`` run ``program`` at all? (GH-1798)

    Each guard used to pick its own spelling: a raw substring
    (``"python" in command``), a ``\\b…\\b`` regex, or a quote-stripped
    search. The rule lives here instead:

    - quoting is dropped first, so ``p''ython`` and ``b\\q`` are seen;
    - no leading boundary, because ``su u -c'bq query'`` reads ``-cbq``
      once its quotes are gone;
    - a trailing boundary, so ``bq`` does not wake on ``bqtool``.

    A probe only decides whether the structured check runs, so an
    over-match costs one lexer pass and never a false block.
    """

    pattern: re.Pattern[str]

    @classmethod
    def for_program(cls, *, program: str) -> ProgramProbe:
        """Probe for ``program``, a regex fragment (alternatives allowed)."""
        return cls(pattern=re.compile(rf"(?:{program})\b"))

    def found_in(self, *, command: str) -> bool:
        if self.pattern.search(without_shell_quoting(text=command)):
            return True
        return _has_ansi_c_octal_escape(command=command) and self._found_in_decoded(
            command=command
        )

    def _found_in_decoded(self, *, command: str) -> bool:
        try:
            segments = command_segments(command=command)
        except (UntokenizableCommandError, CommandTooComplexError):
            return True
        return any(self.pattern.search(word) for segment in segments for word in segment.argv)


def _has_ansi_c_octal_escape(*, command: str) -> bool:
    start = command.find("$'")
    return start != -1 and _OCTAL_ESCAPE.search(command, start + 2) is not None


_RUNNER_PROBE = ProgramProbe.for_program(program=_RUNNER_NAMES)


def _ssh_command(*, parts: list[str]) -> str:
    idx = _skip_options(parts=parts, idx=1, value_options=_SSH_VALUE_OPTIONS)
    # OpenSSH accepts options after the host too: `ssh db01 -t cmd`.
    idx = _skip_options(parts=parts, idx=idx + 1, value_options=_SSH_VALUE_OPTIONS)
    return " ".join(parts[idx:])


def _op_run_command(*, parts: list[str]) -> str:
    idx = _skip_options(parts=parts, idx=1, value_options=_OP_RUN_VALUE_OPTIONS)
    if idx >= len(parts) or parts[idx] != "run":
        return ""
    idx = _skip_options(parts=parts, idx=idx + 1, value_options=_OP_RUN_VALUE_OPTIONS)
    return shlex.join(parts[idx:])


def _container_commands(*, parts: list[str]) -> list[str]:
    if "--" in parts:
        tail = parts[parts.index("--") + 1 :]
        return [shlex.join(tail)] if tail else []
    words = parts[1:]
    starts = [
        start for start, word in enumerate(words) if not word.startswith("-") and "=" not in word
    ]
    tails = _tail_chars(words=words)
    if sum(tails[start] for start in starts) > MAX_NESTED_CHARS:
        raise CommandTooComplexError(f"container command suffixes over {MAX_NESTED_CHARS} chars")
    return [shlex.join(words[start:]) for start in starts]


def _tail_chars(*, words: list[str]) -> list[int]:
    """How long ``" ".join(words[i:])`` is, roughly, for every ``i``.

    Each suffix copies the words after it, so building one per word costs
    ``O(k²)`` characters; summing these first keeps a refusal linear
    (GH-2017). The extra entry at ``len(words)`` is the empty suffix.
    """
    tails = [0] * (len(words) + 1)
    for index in range(len(words) - 1, -1, -1):
        tails[index] = tails[index + 1] + len(words[index]) + 1
    return tails


def _su_command(*, parts: list[str]) -> str:
    for idx, token in enumerate(parts[1:], start=1):
        following = parts[idx + 1] if idx + 1 < len(parts) else ""
        if token in _SU_COMMAND_OPTIONS:
            return following
        name, _, value = token.partition("=")
        if value and name in _SU_COMMAND_OPTIONS:
            return value
        position = _bundle_value_index(token=token, value_options=_SU_COMMAND_OPTIONS)
        if position is not None:
            # `-lc 'cmd'` bundles `-c` last; `-c'cmd'` attaches its value.
            return token[position + 1 :] or following
    return ""


def _flock_command_option(*, token: str, following: str) -> str | None:
    if token in _FLOCK_COMMAND_OPTIONS:
        return following
    name, _, value = token.partition("=")
    if value and name in _FLOCK_COMMAND_OPTIONS:
        return value
    return None


def _flock_command(*, parts: list[str]) -> str:
    idx = 1
    while idx < len(parts) and parts[idx].startswith("-") and parts[idx] != "-":
        token = parts[idx]
        idx += 1
        following = parts[idx] if idx < len(parts) else ""
        command = _flock_command_option(token=token, following=following)
        if command is not None:
            return command
        if token == "--":
            break
        if token in _FLOCK_VALUE_OPTIONS:
            idx += 1
    # The lock file, then either `-c 'cmd'` or the command's own words.
    rest = parts[idx + 1 :]
    if rest:
        command = _flock_command_option(token=rest[0], following=rest[1] if len(rest) > 1 else "")
        if command is not None:
            return command
    return shlex.join(rest)


def _watch_command(*, parts: list[str]) -> str:
    idx = _skip_options(parts=parts, idx=1, value_options=_WATCH_VALUE_OPTIONS)
    return " ".join(parts[idx:])


def _attached_short_value(*, token: str, options: frozenset[str]) -> str | None:
    """``psql`` for ``-Ppsql`` when ``-P`` is a short option in ``options``."""
    if token.startswith("--") or len(token) <= 2:
        return None
    return token[2:] if token[:2] in options else None


def _program_option_commands(*, parts: list[str], options: frozenset[str]) -> list[str]:
    commands: list[str] = []
    for idx, token in enumerate(parts[1:], start=1):
        attached = _attached_short_value(token=token, options=options)
        if attached is not None:
            commands.append(attached)
            continue
        name, equals, value = token.partition("=")
        if name not in options:
            continue
        if equals:
            commands.append(value)
        elif idx + 1 < len(parts):
            commands.append(parts[idx + 1])
    return commands


def _gdb_command(*, parts: list[str]) -> str:
    if "--args" not in parts:
        return ""
    return shlex.join(parts[parts.index("--args") + 1 :])


@dataclass
class _TypedLine:
    """The text a terminal holds after a stream of keystrokes."""

    text: list[str]
    opaque: bool = False

    def press(self, *, key: str) -> None:
        if key in _LINE_END_KEYS:
            self.text.append("\n")
        elif key in _BLANK_KEYS:
            self.text.append(_BLANK_KEYS[key])
        elif key in _ERASE_KEYS:
            if self.text and self.text[-1] != "\n":
                self.text.pop()
        elif key in _KILL_LINE_KEYS:
            while self.text and self.text[-1] != "\n":
                self.text.pop()
        elif key in _NAMED_KEYS or _MODIFIED_KEY_RE.match(key) or _is_control(key=key):
            self.opaque = True
        else:
            self.text.extend(key)

    def nested(self) -> NestedCommand:
        return NestedCommand(command="".join(self.text), opaque=self.opaque)


def _is_control(*, key: str) -> bool:
    return len(key) == 1 and (ord(key) <= _ASCII_CONTROL_MASK or key == "\x7f")


def _typed(*, keys: list[str]) -> NestedCommand:
    line = _TypedLine(text=[])
    for key in keys:
        line.press(key=key)
    return line.nested()


def _hex_keys(*, words: list[str]) -> list[str]:
    keys: list[str] = []
    for word in words:
        try:
            keys.append(chr(int(word, _HEX_BASE)))
        except (ValueError, OverflowError):
            keys.append(_UNKNOWN_KEY)
    return keys


def tmux_command_name(*, token: str) -> str:
    """tmux's command for ``token``: an alias, a name or a unique prefix (GH-2001)."""
    if token in _TMUX_ALIASES:
        return _TMUX_ALIASES[token]
    matches = [name for name in _TMUX_COMMAND_NAMES if token and name.startswith(token)]
    return matches[0] if len(matches) == 1 else token


def _tmux_send_flags(*, chunk: list[str], subcommand: int) -> tuple[int, str]:
    """Where a ``send-keys`` chunk's key words start, and its flag letters.

    A bundle's letters end at its first value letter: the ``l`` in
    ``-tdevel`` names the target and does not turn on literal mode.
    """
    idx = _skip_options(parts=chunk, idx=subcommand + 1, value_options=_TMUX_SEND_VALUE_OPTIONS)
    letters: list[str] = []
    position = subcommand + 1
    while position < idx:
        token = chunk[position]
        position += 1
        value_at = _bundle_value_index(token=token, value_options=_TMUX_SEND_VALUE_OPTIONS)
        letters.append(token[1:value_at])
        if value_at == len(token) - 1:
            position += 1
    return idx, "".join(letters)


def _tmux_chunk_keys(*, chunk: list[str], subcommand: int) -> tuple[list[str], list[str]] | None:
    """Keys a ``send-keys`` or ``set-buffer`` chunk types, and its words.

    tmux sends each word as a key name or as literal text, with no blank
    between words, so ``ps ql Enter`` types ``psql``. Under ``-l`` every
    word is literal text, so ``C-c`` types three letters (GH-2010).
    ``set-buffer`` data is counted as typed, since ``paste-buffer`` types
    it into a pane. ``None`` for any other chunk.
    """
    name = tmux_command_name(token=chunk[subcommand])
    if name == _TMUX_SET_BUFFER:
        idx = _skip_options(
            parts=chunk, idx=subcommand + 1, value_options=_TMUX_SET_BUFFER_VALUE_OPTIONS
        )
        return list("".join(chunk[idx:])), chunk[idx:]
    if name != _TMUX_SEND_KEYS:
        return None
    idx, flags = _tmux_send_flags(chunk=chunk, subcommand=subcommand)
    words = chunk[idx:]
    if "H" in flags:
        return _hex_keys(words=words), words
    if "l" in flags:
        return list("".join(words)), words
    return words, words


def _tmux_command_index(*, chunk: list[str], first: bool) -> int:
    """Index of the chunk's command word: past tmux's global options in
    the first chunk, the first word in any later one."""
    if not first:
        return 0
    return _skip_options(parts=chunk, idx=0, value_options=_TMUX_GLOBAL_VALUE_OPTIONS)


def _tmux_subcommand(*, chunk: list[str], first: bool) -> int | None:
    """Index of the chunk's command, when it is one that runs or types.

    Only the first word after tmux's global options names the command,
    so an option value (`-L ru`) is never read as a prefix (GH-2001).
    """
    idx = _tmux_command_index(chunk=chunk, first=first)
    wanted = _TMUX_SHELL_COMMANDS | {_TMUX_SEND_KEYS, _TMUX_SET_BUFFER}
    if idx < len(chunk) and tmux_command_name(token=chunk[idx]) in wanted:
        return idx
    return None


def _option_values(*, parts: list[str], options: frozenset[str]) -> str:
    """Every value ``options`` take in ``parts``, joined: spaced, attached,
    or ending a short-option bundle (``-dS name``, ``-2L x``; GH-2010)."""
    values: list[str] = []
    for idx, token in enumerate(parts):
        following = parts[idx + 1] if idx + 1 < len(parts) else ""
        if token in options:
            values.append(following)
            continue
        position = _bundle_value_index(token=token, value_options=options)
        if position is not None:
            values.append(token[position + 1 :] or following)
    return "|".join(values)


def _is_unreadable(*, value: str) -> bool:
    return any(mark in value for mark in _UNREADABLE_TARGET_MARKS)


def _tmux_pieces(*, parts: list[str]) -> list[tuple[str, list[str]]]:
    """``(target, keys)`` for each chunk that types; the target names the
    server, pane or buffer the keys go to.

    An empty piece with an unknown target is added when a chunk may send
    later keys elsewhere (a focus change, a carrier, a command string, a
    sourced file, ``send-keys -K``) or a target is computed (GH-2010).
    """
    server = _option_values(parts=parts, options=_TMUX_SERVER_OPTIONS)
    unknown = _is_unreadable(value=server)
    pieces: list[tuple[str, list[str]]] = []
    for position, chunk in enumerate(_tmux_chunks(parts=parts)):
        first = position == 0
        subcommand = _tmux_subcommand(chunk=chunk, first=first)
        typed = (
            None if subcommand is None else _tmux_chunk_keys(chunk=chunk, subcommand=subcommand)
        )
        if subcommand is None or typed is None:
            unknown = unknown or _tmux_hides_a_target(
                chunk=chunk, idx=_tmux_command_index(chunk=chunk, first=first)
            )
            continue
        target = _option_values(parts=chunk[subcommand:], options=_TMUX_TARGET_OPTIONS)
        _, flags = _tmux_send_flags(chunk=chunk, subcommand=subcommand)
        unknown = unknown or _is_unreadable(value=target) or "K" in flags
        pieces.append((f"tmux:{server}:{target}", typed[0]))
    if unknown:
        pieces.append((f"tmux:{server}:{_UNKNOWN_TARGET}", []))
    return pieces


def _tmux_hides_a_target(*, chunk: list[str], idx: int) -> bool:
    if idx >= len(chunk):
        return False
    token = chunk[idx]
    if any(blank in token for blank in " \t\n"):
        return True
    name = tmux_command_name(token=token)
    # Any focus prefix counts: over-reading only adds the letters line.
    return (
        name in _TMUX_CARRIERS
        or name == _TMUX_SOURCE_FILE
        or token in _TMUX_FOCUS_ALIASES
        or any(focus.startswith(token) for focus in _TMUX_FOCUS_COMMANDS)
    )


def _tmux_carried_commands(*, chunk: list[str], idx: int) -> list[NestedCommand]:
    """What a chunk hands to tmux's own parser (GH-2010).

    ``tmux 'send-keys ps'`` is a command string. ``if-shell``,
    ``confirm-before``, ``set-hook``, ``bind-key`` and the other carriers
    run tmux commands given as arguments, and some run a shell command,
    so each argument is read both ways.
    """
    if idx >= len(chunk):
        return []
    token = chunk[idx]
    if any(blank in token for blank in " \t\n"):
        rest = shlex.join(chunk[idx + 1 :])
        return [NestedCommand(command=f"tmux {_tmux_script(text=token)} {rest}".rstrip())]
    name = tmux_command_name(token=token)
    if name not in _TMUX_CARRIERS:
        return []
    carried = [
        _carried_command(text=word)
        for word in chunk[idx + 1 :]
        if word.strip() and not word.startswith("-")
    ]
    if name == _TMUX_BIND_KEY:
        start = _skip_options(parts=chunk, idx=idx + 1, value_options=_TMUX_BIND_VALUE_OPTIONS)
        if start + 1 < len(chunk):
            carried.append(_carried_command(text=shlex.join(chunk[start + 1 :])))
    return carried


def _carried_command(*, text: str) -> NestedCommand:
    """``text`` as tmux runs it: a tmux command when it opens with one,
    otherwise a shell command (``if-shell``'s condition, ``run-shell``)."""
    words = split_tokens(command=text)
    name = tmux_command_name(token=words[0]) if words else ""
    if name in _TMUX_COMMAND_NAMES or name in _TMUX_FOCUS_COMMANDS:
        return NestedCommand(command=f"tmux {_tmux_script(text=text)}")
    return NestedCommand(command=text)


def _tmux_script(*, text: str) -> str:
    """``text``, a tmux command string, as shell words for one tmux call.

    tmux splits a string on an unquoted ``;`` or ``\\;``, so ``send-keys ps ;
    send-keys ql`` is two commands. Each is rejoined with an escaped ``;``,
    which the shell reading hands to tmux as its separator (GH-2010).
    """
    chunks = _tmux_chunks(parts=["tmux", *split_tokens(command=text)])
    return f" {_ESCAPED_TMUX_SEPARATOR} ".join(shlex.join(chunk) for chunk in chunks if chunk)


def _legacy_tmux_command(*, parts: list[str]) -> str:
    """GH-1998's reading, kept so every command it judged is judged still."""
    subcommand = next(
        (idx for idx, token in enumerate(parts) if token in _TMUX_COMMAND_SUBCOMMANDS), None
    )
    if subcommand is None:
        return ""
    # `send-keys -l` is a flag, not an option taking the next word.
    value_options = (
        _TMUX_SEND_VALUE_OPTIONS
        if tmux_command_name(token=parts[subcommand]) == _TMUX_SEND_KEYS
        else _TMUX_VALUE_OPTIONS
    )
    idx = _skip_options(parts=parts, idx=subcommand + 1, value_options=value_options)
    words = [word for word in parts[idx:] if word not in _LEGACY_TMUX_KEY_NAMES]
    return " ".join(words)


def _tmux_chunks(*, parts: list[str]) -> list[list[str]]:
    """tmux's argv split into its ``;``-separated commands."""
    chunks: list[list[str]] = [[]]
    for word in parts[1:]:
        if word == _TMUX_SEPARATOR:
            chunks.append([])
        elif word.endswith(_TMUX_SEPARATOR) and not word.endswith(f"\\{_TMUX_SEPARATOR}"):
            chunks[-1].append(word[:-1])
            chunks.append([])
        else:
            chunks[-1].append(word)
    return chunks


def _tmux_commands(*, parts: list[str]) -> list[NestedCommand]:
    commands = [NestedCommand(command=_legacy_tmux_command(parts=parts))]
    for position, chunk in enumerate(_tmux_chunks(parts=parts)):
        commands.extend(
            _tmux_carried_commands(
                chunk=chunk, idx=_tmux_command_index(chunk=chunk, first=position == 0)
            )
        )
        subcommand = _tmux_subcommand(chunk=chunk, first=position == 0)
        if position == 0:
            head = ["tmux", *chunk[: len(chunk) if subcommand is None else subcommand]]
            commands.extend(
                NestedCommand(command=command)
                for command in _program_option_commands(
                    parts=head, options=_TMUX_GLOBAL_COMMAND_OPTIONS
                )
            )
        if subcommand is None:
            continue
        typed = _tmux_chunk_keys(chunk=chunk, subcommand=subcommand)
        if typed is not None:
            keys, words = typed
            # The space-joined reading is kept too, so nothing judged
            # before GH-2001 is lost.
            joined = " ".join("\n" if word in _LINE_END_KEYS else word for word in words)
            commands.extend([_typed(keys=keys), NestedCommand(command=joined)])
            continue
        idx = _skip_options(parts=chunk, idx=subcommand + 1, value_options=_TMUX_VALUE_OPTIONS)
        commands.append(NestedCommand(command=" ".join(chunk[idx:])))
    return commands


def _screen_keys(*, payload: str) -> list[str]:
    """``payload`` as the keys ``screen -X stuff`` types (GH-2001).

    screen expands ``\\NNN`` octal, ``\\n``-style and ``^X`` caret escapes
    before typing, so ``'psql\\n'`` runs ``psql``.
    """
    keys: list[str] = []
    position = 0
    for match in _SCREEN_ESCAPE_RE.finditer(payload):
        keys.extend(payload[position : match.start()])
        octal, escaped, caret = match.groups()
        if octal:
            keys.append(chr(int(octal, _OCTAL_BASE)))
        elif escaped is not None:
            keys.append(_SCREEN_BACKSLASH_ESCAPES.get(escaped, escaped))
        else:
            keys.append("\x7f" if caret == "?" else chr(ord(caret.upper()) & _ASCII_CONTROL_MASK))
        position = match.end()
    keys.extend(payload[position:])
    return keys


def _screen_pieces(*, parts: list[str], budget: ExpansionBudget) -> list[list[str]]:
    """Keys ``screen -X stuff`` types, or ``register`` stores for ``paste``.

    Also read inside ``-X eval '…'``.

    Every payload is joined from the rest of ``parts``, and every ``eval``
    re-reads the rest, so repeating either costs ``O(k²)``. Each is charged
    to ``budget`` before it is built (GH-2017).
    """
    tails = _tail_chars(words=parts)
    pieces: list[list[str]] = []
    for idx, token in enumerate(parts[1:], start=1):
        if token == _SCREEN_STUFF:
            budget.charge(size=tails[idx + 1])
            pieces.append(_screen_keys(payload=" ".join(parts[idx + 1 :])))
        elif token == _SCREEN_REGISTER:
            start = _skip_options(
                parts=parts, idx=idx + 1, value_options=_SCREEN_REGISTER_VALUE_OPTIONS
            )
            budget.charge(size=tails[min(start + 1, len(parts))])
            pieces.append(_screen_keys(payload=" ".join(parts[start + 1 :])))
        elif token == _SCREEN_EVAL:
            for screen_command in parts[idx + 1 :]:
                budget.charge(size=len(screen_command))
                pieces.extend(
                    _screen_pieces(
                        parts=["screen", *split_tokens(command=screen_command)], budget=budget
                    )
                )
    return pieces


def _screen_moves_focus(*, parts: list[str]) -> bool:
    """``-X select 1`` and the like switch the window later stuffs reach.

    Any word in the focus set counts, also inside ``-X eval '…'`` or a
    payload: over-reading only adds the letters line.
    """
    return any(word in _SCREEN_FOCUS_COMMANDS for token in parts[1:] for word in token.split())


def _screen_commands(*, parts: list[str], budget: ExpansionBudget) -> list[NestedCommand]:
    return [_typed(keys=keys) for keys in _screen_pieces(parts=parts, budget=budget)]


def _runner_stages(*, parts: list[str]) -> list[list[str]]:
    """Each wrapper's argv on the way to the program, then the program's."""
    program, stages = _wrapper_walk(parts=parts)
    return [*stages, program]


def _keystroke_pieces(*, parts: list[str], budget: ExpansionBudget) -> list[tuple[str, list[str]]]:
    pieces: list[tuple[str, list[str]]] = []
    stages = _runner_stages(parts=parts)
    for stage in stages:
        name = _stage_name(stage=stage)
        if name == "screen":
            session = _option_values(parts=stage, options=_SCREEN_TARGET_OPTIONS)
            pieces.extend(
                (f"screen:{session}", keys) for keys in _screen_pieces(parts=stage, budget=budget)
            )
            if _screen_moves_focus(parts=stage) or _is_unreadable(value=session):
                pieces.append((f"screen:{session}:{_UNKNOWN_TARGET}", []))
        elif name == "tmux":
            pieces.extend(_tmux_pieces(parts=stage))
    if _retargets_terminal(parts=parts, stages=stages):
        pieces.append((f"env:{_UNKNOWN_TARGET}", []))
    return pieces


def _stage_name(*, stage: list[str]) -> str:
    return stage[0].rsplit("/", 1)[-1] if stage else ""


def _retargets_terminal(*, parts: list[str], stages: list[list[str]]) -> bool:
    """Whether a segment may change which tmux or screen keys reach (GH-2010).

    ``TMUX_PANE=%3 tmux …``, ``export TMUX=…``, ``unset STY`` and ``env -u
    TMUX`` change it through the environment; ``env -i`` and ``sudo``
    start the multiplexer with a reset one. ``env "$n=/x"`` and ``export
    "$n"=/x`` may set any of them.
    """
    if any(_TERMINAL_ENV_RE.match(token) for token in parts):
        return True
    program = stages[-1]
    named = (
        program[1:]
        if _stage_name(stage=program) in _EXPORTING_BUILTINS
        else parts[: len(parts) - len(program) + 1]
    )
    if any(_COMPUTED_NAME_RE.match(word) for word in named):
        return True
    if _stage_name(stage=program) not in ("tmux", "screen"):
        return False
    wrappers = [_stage_name(stage=stage) for stage in stages[:-1]]
    clears = any(
        _env_clears(stage=stage) for stage in stages[:-1] if _stage_name(stage=stage) == "env"
    )
    return clears or any(name in _ENV_RESETTING_WRAPPERS for name in wrappers)


def _env_clears(*, stage: list[str]) -> bool:
    """Whether ``env``'s options empty the environment: ``-``, ``-i``, a
    bundle such as ``-0i`` or ``-iu X``, or ``--ignore-environment`` cut to
    any prefix."""
    position = 1
    while position < len(stage):
        token = stage[position]
        position += 1
        if "=" in token and not token.startswith("-"):
            continue
        if not token.startswith("-") or token == "--":
            break
        if token.startswith("--"):
            if _ENV_CLEARING_LONG_OPTION.startswith(token):
                return True
            position += token in _ENV_VALUE_OPTIONS
            continue
        value_at = _bundle_value_index(token=token, value_options=_ENV_VALUE_OPTIONS)
        if _ENV_CLEARING_LETTER in token[1:value_at]:
            return True
        position += value_at == len(token) - 1
    return False


def _is_editing_key(*, key: str) -> bool:
    return key in _ERASE_KEYS or key in _KILL_LINE_KEYS


def _is_literal_key(*, key: str) -> bool:
    return not (
        key in _LINE_END_KEYS
        or key in _BLANK_KEYS
        or _is_editing_key(key=key)
        or key in _NAMED_KEYS
        or _MODIFIED_KEY_RE.match(key)
        or _is_control(key=key)
    )


def typed_streams(
    *,
    units: Sequence[Sequence[Sequence[str]]],
    screen_budget: ExpansionBudget | None = None,
) -> list[NestedCommand]:
    """The text typed across several keystroke calls, as one line (GH-2001).

    ``units`` holds each unit's segment argvs. ``tmux send-keys ps; tmux
    send-keys ql Enter`` types ``psql`` although neither call does, so
    every piece is replayed in order. Pieces aimed at several panes,
    buffers or sessions are also replayed per target, so text typed
    elsewhere does not hide a line (GH-2010). The replay cannot be trusted
    when pieces come from more than one unit (their order is not textual),
    when they reach more than one target, or when a focus change
    (``select-pane``, ``screen -X select``) leaves a piece's pane unknown.
    Then the typed letters, erasures ignored, are added as an opaque line,
    which DX004 judges as a multiset. Empty when fewer than two pieces are
    typed: one piece is already judged on its own by
    :func:`nested_commands`. Each key lands in one target's line, so the
    extra lines cost ``O(keys)``.

    Every key read is charged to ``screen_budget``; pass the one budget
    a whole command's walk shares, or a fresh one is used (GH-2017).
    """
    budget = _budget_or_new(budget=screen_budget)
    grouped = [
        [
            piece
            for argv in segments
            for piece in _keystroke_pieces(parts=list(argv), budget=budget)
        ]
        for segments in units
    ]
    pieces = [piece for group in grouped for piece in group if piece[1]]
    if len(pieces) < 2:
        return []
    keys = [key for _, piece in pieces for key in piece]
    streams = [_typed(keys=keys)]
    typing_groups = [[piece for piece in group if piece[1]] for group in grouped]
    typing_groups = [group for group in typing_groups if group]
    spans_units = len(typing_groups) > 1
    if spans_units and len(typing_groups) <= _MAX_REORDERED_UNITS:
        streams.extend(
            _typed(keys=[key for group in order for _, piece in group for key in piece])
            for order in permutations(typing_groups)
        )
    by_target: dict[str, list[str]] = {}
    for target, piece in pieces:
        by_target.setdefault(target, []).extend(piece)
    if len(by_target) > 1:
        streams.extend(_typed(keys=target_keys) for target_keys in by_target.values())
    focus_moves = any(not piece for group in grouped for _, piece in group)
    if spans_units or len(by_target) > 1 or focus_moves:
        letters = "".join(key for key in keys if _is_literal_key(key=key))
        streams.append(NestedCommand(command=letters, opaque=True))
    return streams


def typed_stream(
    *,
    segments: Sequence[Sequence[str]],
    screen_budget: ExpansionBudget | None = None,
) -> list[NestedCommand]:
    """:func:`typed_streams` for one unit's segments."""
    return typed_streams(units=[segments], screen_budget=screen_budget)


# git runs a configured value as a program: `core.pager`, `core.editor`,
# `alias.x=!cmd`, `credential.helper=!cmd` … Every `-c key=value` value
# and every `git config` word is a candidate, so an unlisted key cannot
# slip through (GH-2001).
_GIT_CONFIG_OPTIONS = frozenset({"-c"})
_GIT_CONFIG_SUBCOMMAND = "config"
_GIT_SHELL_ALIAS = "!"


def _git_commands(*, parts: list[str]) -> list[str]:
    values = [
        value.partition("=")[2]
        for value in _program_option_commands(parts=parts, options=_GIT_CONFIG_OPTIONS)
        if "=" in value
    ]
    if _GIT_CONFIG_SUBCOMMAND in parts[1:]:
        start = parts.index(_GIT_CONFIG_SUBCOMMAND, 1) + 1
        values.extend(word for word in parts[start:] if not word.startswith("-"))
    return [value.lstrip(_GIT_SHELL_ALIAS) for value in values]


def _parallel_commands(*, parts: list[str]) -> list[str]:
    idx = _skip_options(parts=parts, idx=1, value_options=_PARALLEL_VALUE_OPTIONS)
    rest = parts[idx:]
    end = next((i for i, word in enumerate(rest) if word in _PARALLEL_SEPARATORS), len(rest))
    if end:
        return [shlex.join(rest[:end])]
    # No command template: each argument is itself a command line.
    return [word for word in rest[end:] if word not in _PARALLEL_SEPARATORS]


def _find_exec_commands(*, parts: list[str]) -> list[str]:
    commands: list[str] = []
    idx = 1
    while idx < len(parts):
        if parts[idx] not in _FIND_EXEC_ACTIONS:
            idx += 1
            continue
        end = idx + 1
        while end < len(parts) and parts[end] not in _FIND_EXEC_TERMINATORS:
            end += 1
        if end > idx + 1:
            commands.append(shlex.join(parts[idx + 1 : end]))
        idx = end + 1
    return commands


def nested_commands(
    *, parts: list[str], screen_budget: ExpansionBudget | None = None
) -> list[NestedCommand]:
    """Commands a runner in ``parts`` executes on the caller's behalf (GH-1774).

    ``parts`` is one segment's argv after :func:`strip_command_wrappers`.
    ``ssh host 'dropdb x'`` yields ``dropdb x`` (remote); ``su app -c
    'python -c x'`` yields ``python -c x``. A container CLI yields every
    candidate suffix. Empty for anything that runs no nested command.
    Screen keys are charged to ``screen_budget``, or to a fresh one.
    """
    if not parts:
        return []
    name = parts[0].rsplit("/", 1)[-1]
    if name in _SU_RUNNERS:
        commands = [_su_command(parts=parts)]
    elif name == "find":
        commands = _find_exec_commands(parts=parts)
    elif name == "op":
        commands = [_op_run_command(parts=parts)]
    elif name == "eval":
        commands = [" ".join(parts[1:])]
    elif name == "watch":
        commands = [_watch_command(parts=parts)]
    elif name == "flock":
        commands = [_flock_command(parts=parts)]
    elif name in _PROGRAM_OPTIONS:
        commands = _program_option_commands(parts=parts, options=_PROGRAM_OPTIONS[name])
    elif name == "gdb":
        commands = [_gdb_command(parts=parts)]
    elif name == "tmux":
        return _distinct(commands=_tmux_commands(parts=parts))
    elif name == "screen":
        budget = _budget_or_new(budget=screen_budget)
        return _distinct(commands=_screen_commands(parts=parts, budget=budget))
    elif name == "git":
        commands = _git_commands(parts=parts)
    elif name == "parallel":
        commands = _parallel_commands(parts=parts)
    elif name == "ssh":
        return [NestedCommand(command=_ssh_command(parts=parts), remote=True)]
    elif name in _CONTAINER_CLIS:
        return [
            NestedCommand(command=command, remote=True)
            for command in _container_commands(parts=parts)
        ]
    else:
        return []
    return [NestedCommand(command=command) for command in commands if command]


def _distinct(*, commands: list[NestedCommand]) -> list[NestedCommand]:
    """``commands`` trimmed and deduplicated; a duplicate keeps any opacity."""
    merged: dict[str, NestedCommand] = {}
    for nested in commands:
        text = nested.command.strip()
        if not text:
            continue
        opaque = nested.opaque or (text in merged and merged[text].opaque)
        merged[text] = NestedCommand(command=text, remote=nested.remote, opaque=opaque)
    return list(merged.values())


def runner_commands(
    *, parts: list[str], screen_budget: ExpansionBudget | None = None
) -> list[NestedCommand]:
    """:func:`nested_commands` for one segment's raw argv, wrappers included.

    ``screen`` is both a wrapper (``screen psql``) and a keystroke runner
    (``screen -X stuff 'psql\\n'``), so each wrapper stripped on the way
    to the program is asked for its nested commands too (GH-2001). Every
    stage re-reads the same screen payload, so all of them share one
    ``screen_budget`` (GH-2017).
    """
    budget = _budget_or_new(budget=screen_budget)
    return [
        nested
        for stage in _runner_stages(parts=parts)
        for nested in nested_commands(parts=stage, screen_budget=budget)
    ]


def _runner_bodies(*, unit: str, screen_budget: ExpansionBudget) -> list[NestedCommand]:
    # Cheap word probe first: the hook runs on every Bash call under a CI
    # latency benchmark, and most commands name no runner at all.
    if not _RUNNER_PROBE.found_in(command=unit):
        return []
    try:
        segments = command_segments(command=unit)
    except UntokenizableCommandError:
        return []
    nested = [
        nested
        for segment in segments
        for nested in runner_commands(parts=list(segment.argv), screen_budget=screen_budget)
    ]
    streams = typed_stream(
        segments=[segment.argv for segment in segments], screen_budget=screen_budget
    )
    return [*nested, *streams]


# Shells that run a script given as a `-c` string, a heredoc or a
# here-string, and the builtins that run a script file (GH-2005).
_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "ksh93", "csh", "tcsh", "fish", "ash", "rbash", "mksh"}
    | {"xonsh", "elvish", "nu", "pwsh", "rc", "es", "login", "sg", "newgrp"}
)
_SCRIPT_SOURCERS = frozenset({"source", "."})
_BUSYBOX = "busybox"
_SHELL_OPTION_PREFIXES = ("-", "+")
# `-c` runs a command string; fish's `-C` runs an init command too.
_SHELL_COMMAND_LETTERS = frozenset("cC")
_SHELL_COMMAND_LONG_OPTIONS = frozenset({"--command", "--init-command"})
_HERE_STRING_OPERATOR = "<<<"
_PROCESS_SUBSTITUTION_PREFIXES = ("<(", ">(")


def _program_name(*, word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _shell_words(*, parts: list[str]) -> list[str]:
    """``parts`` from the shell it runs, past wrappers and ``busybox``."""
    words = strip_command_wrappers(parts=parts)
    if words and _program_name(word=words[0]) == _BUSYBOX:
        return words[1:]
    return words


def _is_shell_option(*, word: str) -> bool:
    return word.startswith(_SHELL_OPTION_PREFIXES) and len(word) > 1


def shell_command_strings(*, parts: list[str]) -> list[str]:
    """Every string a shell in ``parts`` may run as a command (GH-2005).

    ``bash -c 'ls; psql …'`` yields ``ls; psql …``. Once any short-option
    bundle holds ``c`` (or fish's ``C``), every later operand is returned,
    so an unknown option's value (``--rcfile f``) or a second ``-c`` cannot
    hide the string. Over-reading only hands the walk more units.
    ``--command=x`` and ``--init-command x`` are read too. Wrappers and
    ``busybox`` are stripped first.
    """
    words = _shell_words(parts=parts)
    if not words or _program_name(word=words[0]) not in _SHELLS:
        return []
    strings: list[str] = []
    runs_string = False
    for idx, word in enumerate(words[1:], start=1):
        name, equals, value = word.partition("=")
        if name in _SHELL_COMMAND_LONG_OPTIONS:
            if equals:
                strings.append(value)
            else:
                runs_string = True
        elif _is_shell_option(word=word):
            short = not word.startswith("--")
            runs_string = runs_string or (short and bool(_SHELL_COMMAND_LETTERS & set(word[1:])))
        elif runs_string:
            strings.append(words[idx])
    return strings


def shell_stdin_scripts(*, segment: CommandSegment) -> list[str]:
    """Heredoc bodies and here-strings a shell or ``source`` reads (GH-2005).

    ``bash <<'EOF'`` runs every line of its body, and ``bash <<< 'psql'``
    runs the string. The text is returned for any shell or sourcing
    builtin, whatever its options: reading it as a script can only add
    units to judge.
    """
    if not runs_script_output(parts=list(segment.argv)):
        return []
    return inline_stdin_texts(segment=segment)


def runs_script_output(*, parts: list[str]) -> bool:
    """True when ``parts`` runs a shell or ``source``, which may read a script
    from a process substitution: ``source <(…)``, ``bash <(…)`` (GH-2005)."""
    words = _shell_words(parts=parts)
    return bool(words) and _program_name(word=words[0]) in _SHELLS | _SCRIPT_SOURCERS


# Runners that run what reaches their stdin (GH-2010): a login or remote
# shell (`ssh h`, `su app`, `docker exec -i c sh`), a shell `sudo -s`
# starts, `at`/`batch` and `parallel`, which run each input line, and
# `tmux load-buffer -`, whose buffer `paste-buffer` types.
_REMOTE_SHELLS = frozenset({"ssh", "mosh", "autossh"})
_STDIN_SHELL_RUNNERS = _REMOTE_SHELLS | _SU_RUNNERS
_STDIN_SHELL_WRAPPERS = frozenset({"sudo", "doas"})
# expect reads Tcl, which can spawn anything, from its stdin.
_STDIN_SCRIPT_PROGRAMS = frozenset({"at", "batch", "parallel", "expect"})
_DOCKER_COMPOSE = "docker-compose"
_COMPOSE_VERB = "compose"
_EXEC_CLIS = _CONTAINER_CLIS | {"lxc", "incus", "crictl", _DOCKER_COMPOSE}
_CONTAINER_RUN_VERBS = frozenset({"exec", "run", "debug"})
_CONTAINER_SHELL_VERBS = frozenset({"attach", "shell"})
_CONTAINER_STDIN_VERBS = _CONTAINER_RUN_VERBS | _CONTAINER_SHELL_VERBS
_ENTRYPOINT_OPTION = "--entrypoint"


@dataclass(frozen=True)
class _ExecOptions:
    """The options one container CLI's exec/run/debug verbs take."""

    value_options: frozenset[str]
    flags: frozenset[str]
    flag_letters: frozenset[str]


# `docker|podman exec|run` and `docker compose exec|run`.
_DOCKER_EXEC_OPTIONS = _ExecOptions(
    value_options=frozenset(
        {"-u", "--user", "-w", "--workdir", "-e", "--env", "--env-file", "--detach-keys"}
        | {"--name", "-v", "--volume", "--network", "--net", "-p", "--publish"}
        | {_ENTRYPOINT_OPTION, "--platform", "--pull", "--index", "--project-name"}
    ),
    flags=frozenset(
        {"--interactive", "--tty", "--detach", "--privileged", "--rm", "--init"} | {"--no-TTY"}
    ),
    flag_letters=frozenset("itdT"),
)
# `kubectl exec|run|debug` with kubectl's global options.
_KUBECTL_EXEC_OPTIONS = _ExecOptions(
    value_options=frozenset(
        {"-c", "--container", "-n", "--namespace", "--context", "--user", "--image"}
        | {"--kubeconfig", "-s", "--server", "--as", "--as-group", "--as-uid", "--token"}
        | {"--cluster", "--request-timeout", "--tls-server-name", "-f", "--filename"}
        | {"--pod-running-timeout", "--certificate-authority", "--client-certificate"}
        | {"--client-key"}
    ),
    flags=frozenset({"--stdin", "--tty", "--quiet", "--rm", "--insecure-skip-tls-verify"}),
    flag_letters=frozenset("itq"),
)
# Only these CLIs have a command slot read for sure; every other one
# (lxc, incus, crictl, nerdctl, oc) fails closed.
_EXEC_OPTION_TABLES = {
    "docker": _DOCKER_EXEC_OPTIONS,
    "podman": _DOCKER_EXEC_OPTIONS,
    _DOCKER_COMPOSE: _DOCKER_EXEC_OPTIONS,
    "kubectl": _KUBECTL_EXEC_OPTIONS,
}
# Quoting can survive into a word: `--entrypoint ""` resets the entrypoint.
_EMPTY_WORDS = frozenset({"", '""', "''"})
_SSHPASS = "sshpass"
_SSHPASS_VALUE_OPTIONS = frozenset({"-f", "-d", "-p", "-P"})
_AUTOSSH_VALUE_OPTIONS = frozenset({"-M"})
_MACHINECTL_SHELL_VERBS = frozenset({"shell", "login"})
_SCRIPT_PROGRAM = "script"
_SCRIPT_COMMAND_OPTIONS = frozenset({"-c", "--command"})
_SOCAT_EXEC_ADDRESSES = ("EXEC:", "SYSTEM:")
_NETCATS = frozenset({"nc", "ncat", "netcat"})
_NETCAT_EXEC_OPTIONS = frozenset({"-e", "-c", "--exec", "--sh-exec", "--lua-exec"})
# A program word an expansion, a glob or a brace list computes: `"$SHELL"`,
# `$(command -v bash)`, `/bin/ba?h`.
_COMPUTED_PROGRAM_RE = re.compile(r"[$`?*\[{]")
_INPUT_FROM_FILE = "<"
_INPUT_FROM_FD = "<&"
_STDIN_FDS = frozenset({"", "0"})
_PROCESS_SUBSTITUTION_TARGET = "<("
_READER_PROGRAMS = frozenset(
    {_SSHPASS, "machinectl", _SCRIPT_PROGRAM, "socat"} | _NETCATS | _EXEC_CLIS
)
_TMUX_LOAD_BUFFER = "load-buffer"
_SCREEN_READBUF = "readbuf"
_STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
_XARGS = "xargs"
_XARGS_DEFAULT_COMMAND = ("echo",)
# `-I R`, `-IR`, `-i` / `-iR` and `--replace[=R]` put each input line
# where R sits; R defaults to `{}`.
_XARGS_REPLACE_VALUE_OPTION = "-I"
_XARGS_REPLACE_OPTIONS = frozenset({"-i", "--replace"})
_XARGS_LONG_REPLACE = "--replace="
_XARGS_SHORT_REPLACE_PREFIXES = ("-I", "-i")
_XARGS_DEFAULT_REPLACE = "{}"
# A pipe right after a group or compound closer: the segments do not
# record where the group opened.
_GROUP_BEFORE_PIPE_RE = re.compile(r"(?:[)}]|\b(?:done|fi|esac))\s*\|")
_OUTPUT_SUBSTITUTION = ">("


@dataclass(frozen=True)
class _Interpreter:
    """Where one interpreter takes its script from (GH-2010).

    ``elsewhere`` options carry the script in the argv (``python3 -c``,
    ``perl -e``) or make the program not run one (``crontab -l``).
    ``value_options`` take the next word unless their value is attached;
    ``attached_letters`` take the rest of their word only. A
    ``script_options`` value names the script file (``awk -f -``). With
    no option deciding it, the first operand is the script when
    ``operand_is_script`` holds, and with no operand at all the script
    comes from stdin when ``reads_bare`` holds. A ``verb`` must follow
    the program (``deno run``), and a tool that ``permutes`` takes its
    options after operands too (``make all -f -``).
    """

    elsewhere: frozenset[str] = frozenset()
    value_options: frozenset[str] = frozenset()
    attached_letters: frozenset[str] = frozenset()
    script_options: frozenset[str] = frozenset()
    reads_bare: bool = True
    operand_is_script: bool = True
    verb: str | None = None
    permutes: bool = False


_PYTHON = _Interpreter(
    elsewhere=frozenset({"-c", "-m"}),
    value_options=frozenset({"-W", "-X", "--check-hash-based-pycs"}),
)
_NODE_VALUE_OPTIONS = frozenset(
    {"-r", "--require", "--import", "--loader", "--experimental-loader", "--input-type"}
    | {"-C", "--conditions", "--title", "--inspect-port", "--env-file", "--env-file-if-exists"}
    | {"--disable-warning", "--redirect-warnings", "--watch-path", "--diagnostic-dir"}
    | {"--report-dir", "--report-directory", "--report-filename", "--icu-data-dir"}
    | {"--openssl-config", "--tls-keylog", "--unhandled-rejections", "--dns-result-order"}
    | {"--cpu-prof-dir", "--cpu-prof-name", "--heap-prof-dir", "--heap-prof-name"}
    | {"--trace-event-categories", "--trace-event-file-pattern", "--localstorage-file"}
    | {"--test-name-pattern", "--test-reporter", "--test-reporter-destination"}
    | {"--secure-heap", "--secure-heap-min", "--stack-trace-limit", "--tsconfig"}
)
_NODE = _Interpreter(
    elsewhere=frozenset({"-e", "-p", "-c", "--eval", "--print", "--check"}),
    value_options=_NODE_VALUE_OPTIONS,
)
_LUA = _Interpreter(elsewhere=frozenset({"-e"}), value_options=frozenset({"-l"}))
_MAKE = _Interpreter(
    value_options=frozenset(
        {"-C", "--directory", "-I", "--include-dir", "-o", "--old-file", "--assume-old"}
        | {"-W", "--what-if", "--new-file", "--assume-new"}
    ),
    script_options=frozenset({"-f", "--file", "--makefile"}),
    reads_bare=False,
    operand_is_script=False,
    permutes=True,
)
_AWK = _Interpreter(
    value_options=frozenset({"-v", "-F", "--assign", "--field-separator"}),
    script_options=frozenset({"-f", "--file", "-E", "--exec", "-i", "--include"}),
    reads_bare=False,
    operand_is_script=False,
)
_INTERPRETERS = {
    "python": _PYTHON,
    "pypy": _PYTHON,
    "perl": _Interpreter(
        elsewhere=frozenset({"-e", "-E"}),
        value_options=frozenset({"-I"}),
        attached_letters=frozenset("MmlCdDixF0"),
    ),
    "ruby": _Interpreter(
        elsewhere=frozenset({"-e"}),
        value_options=frozenset({"-I", "-r", "-C", "-E"}),
        attached_letters=frozenset("xFKTW0"),
    ),
    "node": _NODE,
    "nodejs": _NODE,
    "php": _Interpreter(
        elsewhere=frozenset({"-r", "-R", "-B", "-E", "-F", "-l", "-s", "-w", "-i", "-v", "-m"}),
        value_options=frozenset({"-c", "-d", "-z", "-t", "-S"}),
        script_options=frozenset({"-f", "--file"}),
    ),
    "lua": _LUA,
    "luajit": _LUA,
    "Rscript": _Interpreter(elsewhere=frozenset({"-e"}), reads_bare=False),
    "awk": _AWK,
    "gawk": _AWK,
    "mawk": _AWK,
    "nawk": _AWK,
    # `crontab -` installs stdin as a crontab whose lines run later.
    "crontab": _Interpreter(
        elsewhere=frozenset({"-l", "-r", "-e", "-T", "-V", "-c"}),
        value_options=frozenset({"-u", "-n"}),
    ),
    "deno": _Interpreter(
        value_options=frozenset(
            {"-c", "--config", "--import-map", "--lock", "--cert", "--location", "--seed"}
        ),
        reads_bare=False,
        verb="run",
    ),
    "bun": _Interpreter(
        elsewhere=frozenset({"-e", "--eval", "-p", "--print"}),
        value_options=frozenset({"--cwd", "--env-file", "-r", "--preload", "-c", "--config"}),
        reads_bare=False,
        verb="run",
    ),
    "tsx": _Interpreter(
        elsewhere=frozenset({"-e", "-p", "--eval", "--print"}),
        value_options=_NODE_VALUE_OPTIONS,
    ),
    "julia": _Interpreter(
        elsewhere=frozenset({"-e", "-E", "--eval", "--print"}),
        value_options=frozenset({"-p", "-t", "-J", "-L", "-C", "--sysimage", "--load"}),
    ),
    "tclsh": _Interpreter(value_options=frozenset({"-encoding"})),
    "groovy": _Interpreter(
        elsewhere=frozenset({"-e"}),
        value_options=frozenset({"-cp", "-classpath", "--classpath"}),
        reads_bare=False,
    ),
    "make": _MAKE,
    "gmake": _MAKE,
    # sed runs commands (GNU `e`) and writes files (`w`) from its script.
    "sed": _Interpreter(
        value_options=frozenset({"-e", "--expression", "-l", "--line-length"}),
        attached_letters=frozenset("i"),
        script_options=frozenset({"-f", "--file"}),
        reads_bare=False,
        operand_is_script=False,
        permutes=True,
    ),
}
# `python3.12`, `lua5.4`, `python3.13t`: a version suffix keeps the
# interpreter, and so does one build letter after it.
_VERSION_CHARS = frozenset("0123456789.")
# A probe fragment for the interpreters above, version suffixes included.
STDIN_INTERPRETER_PATTERN = (
    r"(?:python|pypy|perl|ruby|nodejs|node|php|luajit|lua|Rscript|[gmn]?awk|crontab"
    r"|deno|bun|tsx|julia|tclsh|groovy|g?make|sed)[\d.]*"
)


@dataclass(frozen=True)
class _Launcher:
    """A launcher that runs a command from its argv (GH-2010): the verbs
    that start it (none: the command follows the options), the positional
    words before it (`direnv exec DIR cmd`), and whether a `--` marks
    where the command starts (`mise exec node@20 -- node`)."""

    verbs: frozenset[str] | None = None
    positionals: int = 0
    until_dashdash: bool = False


_RUN = _Launcher(verbs=frozenset({"run"}))
_EXEC = _Launcher(verbs=frozenset({"exec"}))
_LAUNCHERS: dict[str, _Launcher] = {
    "uv": _RUN,
    "poetry": _RUN,
    "pipenv": _RUN,
    "pdm": _RUN,
    "hatch": _RUN,
    "rye": _RUN,
    "pipx": _RUN,
    "conda": _RUN,
    "mamba": _RUN,
    "micromamba": _RUN,
    "dotenv": _RUN,
    "volta": _RUN,
    "direnv": _Launcher(verbs=frozenset({"exec"}), positionals=1),
    "npx": _Launcher(),
    "bunx": _Launcher(),
    "uvx": _Launcher(),
    "npm": _Launcher(verbs=frozenset({"exec", "x"})),
    "pnpm": _Launcher(verbs=frozenset({"exec", "dlx"})),
    "bun": _Launcher(verbs=frozenset({"x"})),
    "bundle": _EXEC,
    "pyenv": _EXEC,
    "asdf": _EXEC,
    "fnm": _EXEC,
    "mise": _Launcher(verbs=frozenset({"exec", "x"}), until_dashdash=True),
}
# A launcher's option values cannot be told from its command without its
# option table, so each word that may be the command is tried. Past this
# many the launcher counts as reading a script, which only over-reads.
_MAX_LAUNCHED_CANDIDATES = 8
# Launchers read through one inside another (`uv run uvx python3 -`)
# before the command counts as reading a script.
_MAX_LAUNCH_DEPTH = 2
_END_OF_OPTIONS = "--"


def interpreter_base(*, name: str) -> str:
    """``name`` without a version suffix: ``python3.13t`` reads ``python``.

    One pass from the end, so a long run of digits costs linear time.
    """
    end = len(name)
    if end > 1 and name[end - 1].isalpha() and name[end - 2].isdigit():
        end -= 1
    while end and name[end - 1] in _VERSION_CHARS:
        end -= 1
    return name[:end]


STDIN_READER_NAMES = (
    _SHELLS
    | _SCRIPT_SOURCERS
    | _STDIN_SHELL_RUNNERS
    | _STDIN_SHELL_WRAPPERS
    | _READER_PROGRAMS
    | _STDIN_SCRIPT_PROGRAMS
    | {_BUSYBOX, _XARGS, "tmux", "screen"}
)
# Runners whose later words may be the program they run, for
# `fallback_calls` (GH-2010): wrappers, every stdin reader except the
# container CLIs (which run only behind a verb, `_FALLBACK_VERB_RUNNERS`)
# and the keystroke multiplexers, and find's -exec options.
_FALLBACK_RUNNERS = (
    frozenset(_COMMAND_WRAPPERS)
    | {"watch", "eval", "flock", "builtin"}
    | (STDIN_READER_NAMES - _EXEC_CLIS - {"tmux", "screen"})
)


def reads_stdin_script(*, parts: list[str], budget: ExpansionBudget | None = None) -> bool:
    """True when ``parts`` runs what arrives on its stdin (GH-2010).

    ``echo psql | bash`` and ``ssh db01 <<'EOF'`` run their input as a
    script, and ``printf psql | tmux load-buffer -`` makes it keystrokes.
    ``ssh``, ``su`` and a container's ``exec`` count when they start a
    shell: with no command, or with one that reads its stdin in turn
    (``ssh h 'cd /; bash'``). A command handed to another program
    (``ssh h mysql``, ``docker exec -i c psql``) feeds it data, not a
    script. A command that cannot be split reads its stdin; each nested
    command is charged to ``budget``, which raises
    :class:`CommandTooComplexError` past :data:`MAX_NESTED_UNITS` commands
    or :data:`MAX_NESTED_CHARS` characters.
    """
    if runs_script_output(parts=parts):
        return True
    program, stages = _wrapper_walk(parts=parts)
    if any(_loads_buffer_from_stdin(stage=stage) for stage in (*stages, program)):
        return True
    if not program:
        return any(_program_name(word=stage[0]) in _STDIN_SHELL_WRAPPERS for stage in stages)
    name = _program_name(word=program[0])
    if name in _STDIN_SCRIPT_PROGRAMS:
        return True
    interpreted = _interpreter_decision(program=program)
    if interpreted is not None:
        return interpreted
    if budget is None:
        budget = ExpansionBudget()
    if name == _SSHPASS:
        rest = program[_skip_options(parts=program, idx=1, value_options=_SSHPASS_VALUE_OPTIONS) :]
        return bool(rest) and reads_stdin_script(parts=rest, budget=budget)
    verb = _container_verb(name=name, program=program)
    if verb is not None:
        return _container_reads_stdin(program=program, verb=verb, budget=budget)
    nested = _runner_commands(name=name, program=program)
    if nested is None:
        return False
    return any(_command_reads_stdin(command=command, budget=budget) for command in nested)


def interpreter_reads_stdin(*, parts: list[str]) -> bool:
    """True when ``parts`` runs an interpreter, not a shell, whose script
    arrives on stdin (GH-2010): ``python3 -``, ``perl``, ``awk -f -``,
    ``crontab -``. That script is not shell text, so a caller judges it by
    its letters."""
    program, _ = _wrapper_walk(parts=parts)
    return bool(program) and bool(_interpreter_decision(program=program))


def _interpreter_decision(*, program: list[str], depth: int = 0) -> bool | None:
    """Whether the interpreter ``program`` runs, behind any launcher,
    reads its script on stdin; ``None`` when it runs no interpreter."""
    starts = _launched_starts(program=program)
    if starts is None:
        return True
    decisions = [
        decision
        for start in starts
        if (decision := _candidate_decision(program=program[start:], start=start, depth=depth))
        is not None
    ]
    return any(decisions) if decisions else None


def _candidate_decision(*, program: list[str], start: int, depth: int) -> bool | None:
    """A launched command may itself sit behind a wrapper or another
    launcher (``uv run env python3 -``, ``uv run uvx python3 -``), so it is
    read again; past :data:`_MAX_LAUNCH_DEPTH` launchers it counts as
    reading a script."""
    if start == 0:
        interpreter = _interpreter_for(word=program[0])
        if interpreter is None:
            return None
        return _interpreter_reads_stdin(program=program, interpreter=interpreter)
    if depth >= _MAX_LAUNCH_DEPTH:
        return True
    inner = strip_command_wrappers(parts=program)
    if not inner:
        return None
    return _interpreter_decision(program=inner, depth=depth + 1)


def _interpreter_for(*, word: str) -> _Interpreter | None:
    return _INTERPRETERS.get(interpreter_base(name=_program_name(word=word)))


def _launched_starts(*, program: list[str]) -> list[int] | None:
    """Where the command a launcher runs may start (GH-2010).

    In ``uv run --python python3.12 python3 -`` the word after an option
    may be its value or the command, so both ``python3.12`` and
    ``python3`` are tried; a word that follows no option is the command
    for sure and ends the list, so ``uv run pytest -k python`` yields only
    ``pytest``. A verb word may itself be an option's value (``uv
    --directory run run python3 -``), so the scan starts after each one.
    A program that is no launcher, or lacks its verb, starts at 0.
    ``None`` past :data:`_MAX_LAUNCHED_CANDIDATES` candidates or verbs.
    """
    launcher = _LAUNCHERS.get(_program_name(word=program[0]))
    if launcher is None:
        return [0]
    if launcher.verbs is None:
        verbs = [0]
    else:
        verbs = [idx for idx in range(1, len(program)) if program[idx] in launcher.verbs]
        if not verbs:
            return [0]
    if len(verbs) > _MAX_LAUNCHED_CANDIDATES:
        return None
    starts: list[int] = []
    for verb_at in verbs:
        found = _command_candidates(program=program, start=verb_at + 1, launcher=launcher)
        starts.extend(index for index in found if index not in starts)
        if len(starts) > _MAX_LAUNCHED_CANDIDATES:
            return None
    return starts


def _command_candidates(*, program: list[str], start: int, launcher: _Launcher) -> list[int]:
    """The words after ``start`` that may be the launched command."""
    if launcher.until_dashdash and _END_OF_OPTIONS in program[start:]:
        start = program.index(_END_OF_OPTIONS, start)
    starts: list[int] = []
    after_option = False
    for idx in range(start + launcher.positionals, len(program)):
        word = program[idx]
        if word.startswith("-") and word != "-":
            after_option = word != _END_OF_OPTIONS and "=" not in word
            continue
        starts.append(idx)
        if not after_option or len(starts) > _MAX_LAUNCHED_CANDIDATES:
            return starts
        after_option = False
    return starts


def _interpreter_reads_stdin(*, program: list[str], interpreter: _Interpreter) -> bool:
    """``python3 -``, ``perl``, ``awk -f -`` or ``crontab -``: the script
    comes from stdin, not from an option or a file operand (GH-2010)."""
    idx = 1
    if interpreter.verb is not None:
        if program[1:2] != [interpreter.verb]:
            return False
        idx = 2
    names_a_script = False
    operand: str | None = None
    while idx < len(program):
        word = program[idx]
        if word == "--":
            idx += 1
            break
        if not word.startswith("-") or word == "-":
            if not interpreter.permutes:
                break
            operand = word if operand is None else operand
            idx += 1
            continue
        option = _interpreter_option(
            word=word, following=program[idx + 1 : idx + 2], interpreter=interpreter
        )
        if option.name in interpreter.elsewhere:
            return False
        if option.name in interpreter.script_options:
            if option.value in _STDIN_PATHS:
                return True
            names_a_script = True
        idx += option.width
    if operand is None and idx < len(program):
        operand = program[idx]
    if names_a_script or (operand is not None and not interpreter.operand_is_script):
        return False
    if operand is None:
        return interpreter.reads_bare
    return operand in _STDIN_PATHS


@dataclass(frozen=True)
class _InterpreterOption:
    """The option in one word that decides the walk (``-c`` in ``-Bc``),
    its value, and how many words it spans."""

    name: str
    value: str
    width: int


def _interpreter_option(
    *,
    word: str,
    following: list[str],
    interpreter: _Interpreter,
) -> _InterpreterOption:
    """Read a long option, or a short bundle letter by letter up to the
    first letter that carries the script or takes a value; that letter's
    value is the rest of the word, or the next word when none is left."""
    takes_value = interpreter.value_options | interpreter.script_options
    if word in interpreter.elsewhere:
        return _InterpreterOption(name=word, value="", width=1)
    if word in takes_value:
        return _InterpreterOption(name=word, value="".join(following), width=2)
    if word.startswith("--"):
        name, _, value = word.partition("=")
        return _InterpreterOption(name=name, value=value, width=1)
    letters = word[1:]
    for position, letter in enumerate(letters):
        name = f"-{letter}"
        rest = letters[position + 1 :]
        if name in interpreter.elsewhere or letter in interpreter.attached_letters:
            return _InterpreterOption(name=name, value=rest, width=1)
        if name in takes_value:
            if rest:
                return _InterpreterOption(name=name, value=rest, width=1)
            return _InterpreterOption(name=name, value="".join(following), width=2)
    return _InterpreterOption(name=word, value="", width=1)


def _container_verb(*, name: str, program: list[str]) -> int | None:
    """Index of the first verb that hands a container CLI's stdin on."""
    if name not in _EXEC_CLIS:
        return None
    return next(
        (index for index, word in enumerate(program) if word in _CONTAINER_STDIN_VERBS), None
    )


def _container_reads_stdin(*, program: list[str], verb: int, budget: ExpansionBudget) -> bool:
    """``attach`` and ``lxc shell`` run a shell on stdin; ``exec``, ``run``
    and ``debug`` do when a shell is among their candidate commands.

    Every suffix is only a candidate command, so an expanded word among
    them may be an argument (``psql -d "$DB"``). Only a command slot read
    unambiguously narrows the computed-program check to that slot; when
    any option is unknown or ``--`` sits out of place, a computed word
    anywhere in the argv counts as a shell. So does any global option
    before the verb, since its value could be read as the verb.
    """
    if program[verb] in _CONTAINER_SHELL_VERBS:
        return True
    name = _program_name(word=program[0])
    table = _EXEC_OPTION_TABLES.get(name)
    slot = (
        _container_command(parts=program, start=verb + 1, table=table)
        if table is not None and verb == _fixed_verb_index(name=name, program=program)
        else None
    )
    if slot is None:
        computed = any(_COMPUTED_PROGRAM_RE.search(word) for word in program[verb + 1 :])
    else:
        computed = _runs_computed_program(parts=slot.argv)
    return (
        computed
        or (
            slot is not None
            and slot.entrypoint
            and _command_reads_stdin(
                command=shlex.join(slot.argv), budget=budget, judge_computed=False
            )
        )
        or any(
            _command_reads_stdin(command=command, budget=budget, judge_computed=False)
            for command in _container_commands(parts=program)
        )
    )


def _fixed_verb_index(*, name: str, program: list[str]) -> int:
    """Where the verb sits when no global option comes before it:
    ``docker exec``, ``docker compose exec``, ``docker-compose exec``."""
    if name != _DOCKER_COMPOSE and program[1:2] == [_COMPOSE_VERB]:
        return 2
    return 1


@dataclass(frozen=True)
class _ContainerSlot:
    """A container command slot read for sure; ``entrypoint`` says the
    first word came from ``--entrypoint`` rather than after the image."""

    argv: list[str]
    entrypoint: bool


def _container_command(
    *,
    parts: list[str],
    start: int,
    table: _ExecOptions,
) -> _ContainerSlot | None:
    """The argv in a container CLI's command slot, after the verb's options,
    the container name and an optional ``--``, led by any ``--entrypoint``.
    ``None`` when the slot cannot be read for sure: an unknown option, a
    ``--`` before the container name, no container name at all, or an
    empty or computed ``--entrypoint`` that hands the slot to the image's
    next word."""
    walk = _skip_known_exec_options(parts=parts, idx=start, table=table)
    if walk is None or walk.idx >= len(parts) or parts[walk.idx] == "--":
        return None
    after = _skip_known_exec_options(parts=parts, idx=walk.idx + 1, table=table)
    if after is None:
        return None
    idx = after.idx + 1 if after.idx < len(parts) and parts[after.idx] == "--" else after.idx
    entrypoints = [*walk.entrypoints, *after.entrypoints]
    if any(value in _EMPTY_WORDS or _COMPUTED_PROGRAM_RE.search(value) for value in entrypoints):
        return None
    return _ContainerSlot(argv=[*entrypoints[-1:], *parts[idx:]], entrypoint=bool(entrypoints))


@dataclass(frozen=True)
class _OptionWalk:
    idx: int
    entrypoints: list[str]


def _skip_known_exec_options(
    *,
    parts: list[str],
    idx: int,
    table: _ExecOptions,
) -> _OptionWalk | None:
    """Index past the options at ``idx``, stopping at ``--`` or a plain
    word, with every ``--entrypoint`` value seen; ``None`` at an option
    ``table`` does not know."""
    entrypoints: list[str] = []
    while idx < len(parts) and parts[idx].startswith("-") and parts[idx] not in ("-", "--"):
        width = _exec_option_width(word=parts[idx], table=table)
        if width is None:
            return None
        name, equals, value = parts[idx].partition("=")
        if name == _ENTRYPOINT_OPTION:
            entrypoints.append(value if equals else " ".join(parts[idx + 1 : idx + 2]))
        idx += width
    return _OptionWalk(idx=idx, entrypoints=entrypoints)


def _exec_option_width(*, word: str, table: _ExecOptions) -> int | None:
    """How many words an exec option spans, or ``None`` when unknown."""
    name, equals, _ = word.partition("=")
    if equals:
        return 1 if name in table.value_options else None
    if word in table.flags:
        return 1
    if word in table.value_options:
        return 2
    letters = word[1:]
    if word.startswith("--") or not letters:
        return None
    if set(letters) <= table.flag_letters:
        return 1
    if set(letters[:-1]) <= table.flag_letters and f"-{letters[-1]}" in table.value_options:
        return 2
    return None


def _runner_commands(*, name: str, program: list[str]) -> list[str] | None:
    """The commands a runner hands its stdin to; ``""`` stands for the
    shell it starts with none given. ``None`` when ``program`` is not a
    runner that passes its stdin on."""
    if name == "autossh":
        program = [
            word
            for index, word in enumerate(program)
            if word not in _AUTOSSH_VALUE_OPTIONS
            and (index == 0 or program[index - 1] not in _AUTOSSH_VALUE_OPTIONS)
        ]
    if name in _REMOTE_SHELLS:
        return [_ssh_command(parts=program)]
    if name in _SU_RUNNERS:
        return [_su_command(parts=program)]
    if name == "machinectl":
        return _machinectl_commands(parts=program)
    if name == _SCRIPT_PROGRAM:
        return [_script_command(parts=program)]
    if name == "socat":
        return _socat_commands(parts=program)
    if name in _NETCATS and any(_is_netcat_exec(word=word) for word in program[1:]):
        return [""]
    return None


def _machinectl_commands(*, parts: list[str]) -> list[str] | None:
    verbs = [index for index, word in enumerate(parts) if word in _MACHINECTL_SHELL_VERBS]
    if not verbs:
        return None
    operands = [word for word in parts[verbs[0] + 1 :] if not word.startswith("-")]
    return [shlex.join(operands[1:])]


def _script_command(*, parts: list[str]) -> str:
    """``script -c CMD`` runs CMD; without one it starts a shell."""
    for index, word in enumerate(parts[1:], start=1):
        name, equals, value = word.partition("=")
        if equals and name in _SCRIPT_COMMAND_OPTIONS:
            return value
        position = _bundle_value_index(token=word, value_options=_SCRIPT_COMMAND_OPTIONS)
        if word in _SCRIPT_COMMAND_OPTIONS or position is not None:
            attached = word[position + 1 :] if position is not None else ""
            following = parts[index + 1] if index + 1 < len(parts) else ""
            return attached or following
    return ""


def _socat_commands(*, parts: list[str]) -> list[str] | None:
    commands = [
        word.split(":", 1)[1].split(",", 1)[0]
        for word in parts[1:]
        if word.upper().startswith(_SOCAT_EXEC_ADDRESSES)
    ]
    return commands or None


def _is_netcat_exec(*, word: str) -> bool:
    if word in _NETCAT_EXEC_OPTIONS or word.partition("=")[0] in _NETCAT_EXEC_OPTIONS:
        return True
    return not word.startswith("--") and word.startswith("-") and word[-1:] in ("e", "c")


def _loads_buffer_from_stdin(*, stage: list[str]) -> bool:
    """``tmux load-buffer -`` or ``screen -X readbuf /dev/stdin``: a paste
    buffer filled from stdin, which a paste then types."""
    words = stage[1:]
    if not _STDIN_PATHS & set(words):
        return False
    name = _program_name(word=stage[0])
    if name == "tmux":
        return any(tmux_command_name(token=word) == _TMUX_LOAD_BUFFER for word in words)
    return name == "screen" and _SCREEN_READBUF in words


def _command_reads_stdin(
    *, command: str, budget: ExpansionBudget, judge_computed: bool = True
) -> bool:
    """A runner's nested command starts a shell on its stdin: none given,
    a computed program (``ssh h "$SHELL"``), or any of its segments
    reads its stdin."""
    budget.charge(size=len(command))
    if not command.strip():
        return True
    try:
        segments = command_segments(command=command)
    except UntokenizableCommandError:
        return True
    return any(
        (judge_computed and _runs_computed_program(parts=list(segment.argv)))
        or reads_stdin_script(parts=list(segment.argv), budget=budget)
        for segment in segments
    )


def _runs_computed_program(*, parts: list[str]) -> bool:
    program, _ = _wrapper_walk(parts=parts)
    return bool(program) and bool(_COMPUTED_PROGRAM_RE.search(program[0]))


def xargs_command(*, parts: list[str]) -> tuple[list[str], str] | None:
    """The argv ``xargs`` in ``parts`` runs, and its replace-string (GH-2010).

    xargs appends the words on its stdin to that argv, or puts each input
    line where the ``-I`` string sits. ``None`` when ``parts`` runs no
    xargs; the replace-string is empty without ``-I``/``-i``/``--replace``.
    """
    program, stages = _wrapper_walk(parts=parts)
    for index, stage in enumerate(stages):
        if _program_name(word=stage[0]) != _XARGS:
            continue
        rest = stages[index + 1] if index + 1 < len(stages) else program
        options = stage[1 : len(stage) - len(rest)]
        return list(rest or _XARGS_DEFAULT_COMMAND), _xargs_replace_string(options=options)
    return None


def _xargs_replace_string(*, options: list[str]) -> str:
    for idx, word in enumerate(options):
        if word == _XARGS_REPLACE_VALUE_OPTION:
            return options[idx + 1] if idx + 1 < len(options) else ""
        if word in _XARGS_REPLACE_OPTIONS:
            return _XARGS_DEFAULT_REPLACE
        if word.startswith(_XARGS_LONG_REPLACE):
            return word[len(_XARGS_LONG_REPLACE) :] or _XARGS_DEFAULT_REPLACE
        if word.startswith(_XARGS_SHORT_REPLACE_PREFIXES):
            return word[2:]
    return ""


def inline_stdin_texts(*, segment: CommandSegment) -> list[str]:
    """The heredoc bodies and here-strings ``segment`` reads on stdin."""
    return [
        redirect.target
        if redirect.operator.lstrip("0123456789") == _HERE_STRING_OPERATOR
        else redirect.body
        for redirect in segment.redirects
        if redirect.feeds_inline_text
    ]


def stdin_producer_range(*, segments: Sequence[CommandSegment], index: int, command: str) -> range:
    """Indexes of the segments whose output reaches ``segments[index]`` (GH-2010).

    The walk goes back over pipes and over the substitution bodies that
    sit between a command and its pipe (``echo $(date) psql | bash``).
    After a group or compound closer (``{ a; b; } | bash``) it cannot tell
    where the group opened, so every earlier segment counts: over-reading
    only judges more text. A reader inside ``>(…)`` reads what its holder
    writes (``echo psql | tee >(bash)``), so every earlier segment counts
    there too. Empty when the segment is not piped.
    """
    if segments[index].opener == _OUTPUT_SUBSTITUTION:
        return range(index)
    if not segments[index].is_piped:
        return range(0)
    if _GROUP_BEFORE_PIPE_RE.search(command):
        return range(index)
    start = index
    while start > 0 and (
        segments[start].is_piped or segments[start].opener in _SUBSTITUTION_OPENERS
    ):
        start -= 1
    return range(start, index)


def stdin_producers(*, segments: Sequence[CommandSegment], index: int, command: str) -> list[int]:
    """Indexes of every segment whose output may reach ``segments[index]``'s
    stdin (GH-2010): the pipe producers of :func:`stdin_producer_range`,
    a ``< <(…)`` body, the writers of a file or fifo the segment reads
    (``echo psql > p & bash < p``), and, for an input taken from another
    fd (``exec 3<<< psql; bash <&3``), every other segment."""
    found = dict.fromkeys(stdin_producer_range(segments=segments, index=index, command=command))
    others = [position for position in range(len(segments)) if position != index]
    for redirect in segments[index].redirects:
        fd, operator = _split_redirect_fd(operator=redirect.operator)
        if operator == _INPUT_FROM_FD and redirect.target not in _STDIN_FDS | {"-"}:
            found.update(dict.fromkeys(others))
        elif operator != _INPUT_FROM_FILE or fd not in _STDIN_FDS:
            continue
        elif redirect.target == _PROCESS_SUBSTITUTION_TARGET:
            found.update(dict.fromkeys(_process_substitution_span(segments=segments, index=index)))
        else:
            found.update(
                dict.fromkeys(
                    position
                    for position in others
                    if _writes_to(segment=segments[position], target=redirect.target)
                )
            )
    return list(found)


def _split_redirect_fd(*, operator: str) -> tuple[str, str]:
    stripped = operator.lstrip("0123456789")
    return operator[: len(operator) - len(stripped)], stripped


def _process_substitution_span(*, segments: Sequence[CommandSegment], index: int) -> list[int]:
    """The segments of the ``<(…)`` bodies right after ``segments[index]``."""
    span: list[int] = []
    position = index + 1
    while position < len(segments) and (
        segments[position].opener in _SUBSTITUTION_OPENERS or segments[position].is_piped
    ):
        span.append(position)
        position += 1
    return span


def _writes_to(*, segment: CommandSegment, target: str) -> bool:
    return any(redirect.writes and redirect.target == target for redirect in segment.redirects)


def process_substitution_bodies(command: str) -> list[str]:
    """Bodies of the ``<(…)`` and ``>(…)`` spans in ``command``, outermost only.

    Like :func:`substitution_bodies`, depth-aware and blind to quoting: a
    caller uses it to over-read what a script source may run.
    """
    bodies: list[str] = []
    index = 0
    while index < len(command):
        if not command.startswith(_PROCESS_SUBSTITUTION_PREFIXES, index):
            index += 1
            continue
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
    return bodies


# git subcommands that run a command given as an option value or as their
# trailing words (GH-2005): `rebase -x`, `difftool -x`, `bisect run`,
# `submodule foreach` and every `filter-branch --*-filter`.
# git's parse-options takes any unique prefix of a long option, so
# `--exe` is `--exec` (GH-2010). The transport options name the program
# git starts for the other end: `fetch --upload-pack`, `push --exec`.
# An ambiguous prefix makes git refuse to run, so reading every prefix
# only over-reads. `config` holds `key=value`, and git may run the value.
_GIT_PROGRAM_LONG_OPTIONS: dict[str, frozenset[str]] = {
    "rebase": frozenset({"exec"}),
    "difftool": frozenset({"extcmd"}),
    "fetch": frozenset({"upload-pack"}),
    "pull": frozenset({"upload-pack"}),
    "clone": frozenset({"upload-pack", "config"}),
    "ls-remote": frozenset({"upload-pack", "exec"}),
    "push": frozenset({"receive-pack", "exec"}),
    "archive": frozenset({"exec"}),
    "fetch-pack": frozenset({"upload-pack", "exec"}),
    "send-pack": frozenset({"receive-pack", "exec"}),
}
# Short options may be bundled (`-ix cmd`, `-qucmd`): the first of these
# letters in a bundle takes the rest of the word, or the next word.
_GIT_PROGRAM_SHORT_OPTIONS: dict[str, frozenset[str]] = {
    "rebase": frozenset({"x"}),
    "difftool": frozenset({"x"}),
    "clone": frozenset({"u"}),
}
_SHORT_OPTION_PREFIX = "-"
# An alias that is not a `!` shell command runs as `git <value>`, so its
# own exec options count (GH-2010): `-c alias.r='rebase -x cmd'`.
_GIT_ALIAS_PREFIX = "alias."
_GIT_COMMAND = "git"
# `ext::<command> <args>` makes git start <command> as the transport.
# `%S`/`%s` expand to the service name, `% ` is a literal blank and `%%`
# a percent; any other `%X` is dropped.
_GIT_EXT_PREFIX = "ext::"
_GIT_EXT_PLACEHOLDER_RE = re.compile(r"%(.)", re.DOTALL)
_GIT_EXT_PLACEHOLDERS = {"S": "git-upload-pack", "s": "upload-pack", " ": " ", "%": "%"}
_GIT_CONFIG_OPTION = "config"
_LONG_OPTION_PREFIX = "--"
_GIT_FILTER_BRANCH = "filter-branch"
_GIT_FILTER_OPTION_RE = re.compile(r"^--(?:[a-z-]+-filter|setup)$")
_GIT_SUBMODULE = "submodule"
_GIT_FOREACH = "foreach"
_GIT_FOREACH_OPTIONS = frozenset({"--recursive", "--quiet", "-q"})
_GIT_BISECT = "bisect"
_GIT_BISECT_RUN = "run"


def _git_filter_commands(*, words: list[str]) -> list[str]:
    commands: list[str] = []
    for idx, word in enumerate(words):
        name, equals, value = word.partition("=")
        if not _GIT_FILTER_OPTION_RE.match(name):
            continue
        if equals:
            commands.append(value)
        elif idx + 1 < len(words):
            commands.append(words[idx + 1])
    return commands


def _git_long_option(*, word: str, options: frozenset[str]) -> str:
    """The option in ``options`` that ``word`` abbreviates, or nothing."""
    if not word.startswith(_LONG_OPTION_PREFIX):
        return ""
    name = word.partition("=")[0].removeprefix(_LONG_OPTION_PREFIX)
    if not name:
        return ""
    return next((option for option in sorted(options) if option.startswith(name)), "")


def _git_short_bundle_commands(*, parts: list[str], letters: frozenset[str]) -> list[str]:
    commands: list[str] = []
    for idx, word in enumerate(parts[1:], start=1):
        if not word.startswith(_SHORT_OPTION_PREFIX) or word.startswith(_LONG_OPTION_PREFIX):
            continue
        bundle = word[1:]
        at = next((pos for pos, letter in enumerate(bundle) if letter in letters), -1)
        if at < 0:
            continue
        value = bundle[at + 1 :]
        if not value:
            value = parts[idx + 1] if idx + 1 < len(parts) else ""
        commands.append(value)
    return commands


def _git_program_commands(*, parts: list[str], subcommand: str) -> list[str]:
    options = _GIT_PROGRAM_LONG_OPTIONS[subcommand]
    commands = _git_short_bundle_commands(
        parts=parts, letters=_GIT_PROGRAM_SHORT_OPTIONS.get(subcommand, frozenset())
    )
    for idx, word in enumerate(parts[1:], start=1):
        option = _git_long_option(word=word, options=options)
        if not option:
            continue
        _, equals, value = word.partition("=")
        if not equals:
            value = parts[idx + 1] if idx + 1 < len(parts) else ""
        if option == _GIT_CONFIG_OPTION:
            value = value.partition("=")[2].lstrip(_GIT_SHELL_ALIAS)
        commands.append(value)
    return commands


def _git_alias_values(*, parts: list[str]) -> list[str]:
    values = [
        value
        for name, equals, value in (
            pair.partition("=")
            for pair in _program_option_commands(parts=parts, options=_GIT_CONFIG_OPTIONS)
        )
        if equals and name.lower().startswith(_GIT_ALIAS_PREFIX)
    ]
    if _GIT_CONFIG_SUBCOMMAND in parts[1:]:
        start = parts.index(_GIT_CONFIG_SUBCOMMAND, 1) + 1
        words = [word for word in parts[start:] if not word.startswith(_SHORT_OPTION_PREFIX)]
        values.extend(
            words[idx + 1]
            for idx, word in enumerate(words[:-1])
            if word.lower().startswith(_GIT_ALIAS_PREFIX)
        )
    return values


def git_alias_commands(*, parts: list[str]) -> list[str]:
    """``git <value>`` for each alias ``parts`` defines that is not a ``!``
    shell command, so the walk reads the alias's own exec options."""
    if not parts or _program_name(word=parts[0]) != _GIT_COMMAND:
        return []
    return [
        f"{_GIT_COMMAND} {value}"
        for value in _git_alias_values(parts=parts)
        if value and not value.startswith(_GIT_SHELL_ALIAS)
    ]


def _git_ext_placeholder(match: re.Match[str]) -> str:
    return _GIT_EXT_PLACEHOLDERS.get(match.group(1), "")


def git_ext_commands(*, parts: list[str]) -> list[str]:
    """The command each ``ext::`` transport in ``parts`` starts, as a URL
    argument or as a ``key=ext::…`` config value."""
    if not parts or _program_name(word=parts[0]) != _GIT_COMMAND:
        return []
    commands: list[str] = []
    for word in parts[1:]:
        if not word.lower().startswith(_GIT_EXT_PREFIX):
            word = word.partition("=")[2]
        if word.lower().startswith(_GIT_EXT_PREFIX):
            remainder = word[len(_GIT_EXT_PREFIX) :]
            commands.append(_GIT_EXT_PLACEHOLDER_RE.sub(_git_ext_placeholder, remainder).strip())
    return commands


def _git_foreach_command(*, words: list[str]) -> str:
    start = words.index(_GIT_SUBMODULE)
    if _GIT_FOREACH not in words[start:]:
        return ""
    rest = words[words.index(_GIT_FOREACH, start) + 1 :]
    while rest and rest[0] in _GIT_FOREACH_OPTIONS:
        rest = rest[1:]
    return " ".join(rest)


def _git_bisect_command(*, words: list[str]) -> str:
    start = words.index(_GIT_BISECT)
    if words[start + 1 : start + 2] != [_GIT_BISECT_RUN]:
        return ""
    return shlex.join(words[start + 2 :])


def git_exec_commands(*, parts: list[str]) -> list[str]:
    """Commands git's exec forms in ``parts`` run (GH-2005).

    ``parts`` is a program argv after :func:`strip_command_wrappers`. Each
    subcommand is found anywhere among the words rather than past git's
    global options: over-reading only hands the walk more units to judge.
    """
    if not parts or _program_name(word=parts[0]) != "git":
        return []
    words = parts[1:]
    commands: list[str] = []
    for subcommand in _GIT_PROGRAM_LONG_OPTIONS:
        if subcommand in words:
            commands.extend(_git_program_commands(parts=parts, subcommand=subcommand))
    if _GIT_FILTER_BRANCH in words:
        commands.extend(_git_filter_commands(words=words))
    if _GIT_SUBMODULE in words:
        commands.append(_git_foreach_command(words=words))
    if _GIT_BISECT in words:
        commands.append(_git_bisect_command(words=words))
    commands.extend(git_alias_commands(parts=parts))
    commands.extend(git_ext_commands(parts=parts))
    return [command for command in commands if command]
