"""Where a command may name a program without spelling it as a word.

DX004's bq guard woke on any ``bq`` followed by a word boundary, so it
read ``abq`` and ``mybq`` and never read ``/usr/bin/b?``,
``p=b; q=q; $p$q`` or ``$(printf '\\x62\\x71')`` (GH-2019). psql and the
Postgres write binaries had the same gap: ``/usr/bin/p?ql``,
``p${u}sql``, ``{dropdb,mydb}`` (GH-2010). These helpers take the set of
program names to look for:

- :func:`bq_starts_a_word` is the bq probe: ``bq`` must start a word,
  where a quote, a backslash or a dashed option word (``-c'bq …'``) also
  starts one.
- :func:`shaped_word_in` finds a glob, a brace or a variable reference
  whose assignments in the same command spell one of the names.
- :func:`names_spelled_by` reads a computed word by its letters alone.

A name set by a builtin (``read``, ``printf -v``, ``for``), an array or
``${!ref}`` is not evaluated: :class:`Unresolved` reads such a program by
the letters of the whole command. Pipes into ``xargs`` stay in #2010.
"""

from __future__ import annotations

import fnmatch
import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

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
# `a=$b; ${a}q` runs `$b` then `q`: braced, so `$bq` never reads as one name.
_BARE_REFERENCE_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_UNSET = frozenset({""})
_MAX_VALUES = 16
_MAX_CANDIDATES = 16
_MAX_DEPTH = 2
_MAX_EXPANSIONS = 4096
# A parameter name with its `$`, brace and `#`/`!` prefix, and the name
# alone, for reading an expansion by its operands.
_PARAMETER_NAME_RE = re.compile(r"\$\{?[#!]?(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-])")
_REFERENCED_NAME_RE = re.compile(r"\$\{?[#!]?([A-Za-z_][A-Za-z0-9_]*)")
_MAX_OPERAND_CHARS = 256 * 1024
_MAX_OPERAND_NAMES = 256

# `${!ref}` and `${arr[1]}`: the walk reads neither indirection nor arrays.
_INDIRECT_OR_INDEXED_RE = re.compile(r"\$\{(?:!|[A-Za-z_][A-Za-z0-9_]*\[)")
_ARRAY_ASSIGNMENT_RE = re.compile(r"(?<![\w$])([A-Za-z_][A-Za-z0-9_]*)\+?=\(")
# A builtin that sets the names among its operands, up to the end of its
# simple command. Every identifier there counts, options and values too.
_NAME_SETTING_RE = re.compile(
    r"\b(?:read|mapfile|readarray|getopts|printf|for|select|declare|typeset|local"
    r"|export|readonly|let|eval)\b[^;&|\n]*"
)
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Names bash sets with no operand naming them: `read` and `select` fill
# REPLY, `mapfile` MAPFILE, `getopts` OPTARG, `[[ =~ ]]` BASH_REMATCH,
# and `$_` is the last argument of the previous command.
_SHELL_SET_NAMES = frozenset({"REPLY", "MAPFILE", "OPTARG", "BASH_REMATCH", "_"})
_POSITIONAL_RE = re.compile(r"\$(?:[0-9@*]|\{[0-9@*#])")
_MAX_NAME_CHARS = 32
# A keyword in command position is syntax, never a value a name can take:
# `for t in ruff mypy; do $t src; done` spells dropuser only through `do`
# and `done`. After `(` a word may be an array item, so it is kept.
_KEYWORDS_RE = re.compile(
    r"(?:[ \t]*(?:for|select|while|until|if|then|else|elif|fi|do|done|case|esac)"
    r"(?![^\s;&|()]))+"
)
_COMMAND_SEPARATORS = frozenset(";&|\n")
# `a=(` opens an array and `${` a parameter expansion: inside either, a
# newline separates data, not commands. Keyed by (char, previous char),
# valued by the closer.
_DATA_OPENERS = {("(", "="): ")", ("{", "$"): "}"}
# An allowlist: `#`, a backtick, `$`, `\`, a bracket or an operator in
# data may end it early or hold a command, so it stops all blanking.
_PLAIN_DATA_CHARS = frozenset("_-.,/:=+@%!?*^~[]'\"")
_DOUBLE_QUOTED_ACTIVE = frozenset("$`\\")
_HEREDOC_RE = re.compile(r"<<(?!<)")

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


@dataclass(frozen=True)
class Unresolved:
    """Names one command sets in ways :func:`assigned_values` cannot read.

    ``read p``, ``printf -v p``, ``for p in``, ``mapfile p``, ``getopts``,
    ``declare``-family operands and arrays all set a name that no
    ``NAME=value`` spells, and the positionals are never known. A program
    word reading such a name, or using ``${!ref}`` or ``${arr[i]}``, is
    judged by the letters of the whole command (GH-2010): no cleverer
    spelling of the value can beat that.
    """

    names: frozenset[str] = frozenset()
    assigned: frozenset[str] = frozenset()
    spelled: frozenset[str] = frozenset()
    # One verdict per word: each target asks again about the same word.
    _verdicts: dict[str, bool] = field(default_factory=dict, compare=False, hash=False)

    @classmethod
    def of(cls, *, command: str, names: frozenset[str]) -> Unresolved:
        """What ``command`` leaves unresolved; ``names`` are the targets."""
        text = without_shell_quoting(text=command)
        found = set(_ARRAY_ASSIGNMENT_RE.findall(text)) | _SHELL_SET_NAMES
        for match in _NAME_SETTING_RE.finditer(text):
            found.update(_IDENTIFIER_RE.findall(match.group(0)))
        found.update(_names_with_cut_values(text=text))
        return cls(
            names=frozenset(found),
            assigned=frozenset(match.group(1) for match in _ASSIGNMENT_RE.finditer(text)),
            spelled=_spelled_outside_keywords(command=command, names=names),
        )

    def may_hide(self, *, word: str, names: frozenset[str]) -> bool:
        """Whether ``word`` reads an unresolved value and the command holds
        the letters of one of ``names``."""
        return bool(self.hidden_names(word=word, names=names))

    def hidden_names(self, *, word: str, names: frozenset[str]) -> frozenset[str]:
        """Which of ``names`` ``word`` may run through an unresolved value."""
        spelled = self.spelled & names
        if not spelled:
            return spelled
        if word not in self._verdicts:
            self._verdicts[word] = self._reads_unresolved(word=word)
        return spelled if self._verdicts[word] else frozenset()

    def _reads_unresolved(self, *, word: str) -> bool:
        if _INDIRECT_OR_INDEXED_RE.search(word):
            return True
        if "/" in _literal_tail(word=word):
            # `$d/bin/tool` runs `tool`, a literal name the other checks read.
            return False
        if _POSITIONAL_RE.search(word):
            # `set --`, a function call, `sh -c '…' _ x` and `xargs` all set
            # positionals, so none is read as unset.
            return True
        # Quote removal joins a name to the text after it: `$p''db` reads
        # `p`, yet the lexed word shows `$pdb`. Any prefix may be the name.
        return any(self._name_unresolved(name=name) for name in _REFERENCED_NAME_RE.findall(word))

    def _name_unresolved(self, *, name: str) -> bool:
        if name in self.names:
            return True
        if name in self.assigned:
            return False
        if len(name) > _MAX_NAME_CHARS:
            return True
        return any(
            name[:end] in self.names or name[:end] in self.assigned for end in range(1, len(name))
        )


_NOTHING_UNRESOLVED = Unresolved()


def _names_with_cut_values(*, text: str) -> set[str]:
    """Names whose assigned value :data:`_ASSIGNMENT_RE` cuts short.

    ``x=$(echo psql)`` and ``x=`echo psql``` stop at the substitution, and
    ``x=${u:-a psql}`` stops at the blank inside the expansion, so the
    value read is not the value bash assigns.
    """
    cut: set[str] = set()
    for match in _ASSIGNMENT_RE.finditer(text):
        value = match.group(3)
        following = text[match.end() : match.end() + 1]
        substitution = following == "`" or (following == "(" and value.endswith("$"))
        if substitution or value.rfind("${") > value.rfind("}"):
            cut.add(match.group(1))
    return cut


def _spelled_outside_keywords(*, command: str, names: frozenset[str]) -> frozenset[str]:
    """The names whose letters ``command`` holds outside keywords, with
    printf escapes decoded: ``read p <<< "$(printf '\\x64…')"``.

    A heredoc body is data line by line, so a command holding one keeps
    every keyword.
    """
    kept = command if _HEREDOC_RE.search(command) else _without_keywords(command=command)
    return names_spelled_by(text=f"{kept} {decoded_escapes(text=kept)}", names=names)


def _without_keywords(*, command: str) -> str:
    """``command`` with each keyword in command position blanked.

    Only an unquoted, unescaped separator opens a command position, so a
    quoted or escaped value such as ``'x; do y'``, ``$'\\'; do '`` or
    ``x\\;do`` keeps its letters. So does a newline inside an array
    ``a=(…)`` or a parameter expansion ``${…}``, where a line is data.

    Data holding anything but plain words, blanks and simple quoted
    strings (a substitution, a comment, a nested bracket, an operator)
    may end early, and data left open has no known extent: either way
    nothing is blanked.
    """
    kept: list[str] = []
    quote = ""
    closer = ""
    previous = ""
    at_command = True
    index = 0
    while index < len(command):
        match = _KEYWORDS_RE.match(command, index) if at_command else None
        if match:
            kept.append(" ")
            index = match.end()
            at_command = False
            continue
        char = command[index]
        if closer and not _plain_data(char=char, quote=quote, closer=closer):
            return command
        escaped = char == "\\" and quote != "'"
        step = 2 if escaped else 1
        kept.append(command[index : index + step])
        index += step
        if escaped or quote:
            # `$'…'` decodes escapes, so `\'` inside it does not close it.
            quote = "" if quote and not escaped and char == quote[-1] else quote
            previous = ""
            at_command = False
            continue
        if char in "'\"":
            quote = "$'" if char == "'" and previous == "$" else char
        elif closer and char == closer:
            closer = ""
        elif (char, previous) in _DATA_OPENERS:
            closer = _DATA_OPENERS[(char, previous)]
        previous = char
        at_command = char in _COMMAND_SEPARATORS and not closer
    return command if closer else "".join(kept)


def _plain_data(*, char: str, quote: str, closer: str) -> bool:
    """Whether ``char`` keeps array or ``${…}`` data plainly delimited."""
    if quote == "'":
        return True
    if quote:
        return char not in _DOUBLE_QUOTED_ACTIVE
    return char.isalnum() or char.isspace() or char in _PLAIN_DATA_CHARS or char == closer


def _literal_tail(*, word: str) -> str:
    """The text after the last parameter expansion in ``word``."""
    start = word.rfind("$")
    if start < 0:
        return word
    if word.startswith("{", start + 1):
        end = word.find("}", start)
        return "" if end < 0 else word[end + 1 :]
    match = _IDENTIFIER_RE.match(word, start + 1)
    return word[match.end() :] if match else word[start + 1 :]


@dataclass
class NameExpansionBudget:
    """Expansions tried across one command, so many words stay linear."""

    remaining: int = _MAX_EXPANSIONS

    def spend(self) -> bool:
        self.remaining -= 1
        return self.remaining >= 0


def program_may_be(
    *,
    word: str,
    values: Values,
    budget: NameExpansionBudget,
    names: frozenset[str],
    unresolved: Unresolved,
) -> bool:
    """Whether ``word`` run as a program may run one of ``names``: it
    globs to one, or the values its references are assigned in this
    command spell one. Past the expansion caps it may.

    A parameter form other than a bare reference (``${x:-dropdb}``,
    ``${x/a/psql}``), or a chain past :data:`_MAX_DEPTH`, is read by its
    letters: its operands, its literal text and every value its names
    may take. A name set where no assignment spells it is read by the
    letters of the whole command (GH-2010).
    """
    if unresolved.may_hide(word=word, names=names):
        return True
    try:
        candidates = _expansions(word=word, values=values, budget=budget, depth=0)
    except _ReadByLetters:
        text = _operand_text(word=word, values=values)
        return text is None or bool(names_spelled_by(text=text, names=names))
    if candidates is None:
        return True
    return any(_candidate_may_be(candidate=candidate, names=names) for candidate in candidates)


class _ReadByLetters(Exception):
    """An expansion :func:`_expansions` cannot follow to its end."""


def _operand_text(*, word: str, values: Values) -> str | None:
    """``word`` with parameter names dropped, so only literal text and
    operands remain, joined with every value its names may take,
    followed through each name once. ``None`` past the caps."""
    pieces: list[str] = []
    size = 0
    seen: set[str] = set()
    pending = [word]
    while pending:
        text = pending.pop()
        size += len(text)
        if size > _MAX_OPERAND_CHARS:
            return None
        pieces.append(_PARAMETER_NAME_RE.sub(" ", text))
        for name in _REFERENCED_NAME_RE.findall(text):
            if name in seen:
                continue
            seen.add(name)
            options = values.get(name, _UNSET)
            if options is None or len(seen) > _MAX_OPERAND_NAMES:
                return None
            pending.extend(options)
    return " ".join(pieces)


def _candidate_may_be(*, candidate: str, names: frozenset[str]) -> bool:
    """A brace list is read whole, since a list item may hold a blank:
    ``{psql,-c,DROP TABLE x}`` runs psql."""
    if name_may_be(name=candidate.split(" ", 1)[0], names=names):
        return True
    return (
        " " in candidate
        and has_brace_list(word=candidate)
        and name_may_be(name=candidate, names=names)
    )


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
        raise _ReadByLetters
    pieces = _REFERENCE_RE.split(word)
    literals = pieces[0::3]
    if any("$" in literal for literal in literals):
        raise _ReadByLetters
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
            _BARE_REFERENCE_RE.sub(r"${\1}", value) + literal
            for value, literal in zip(combination, literals[1:], strict=True)
        )
        nested = _expansions(word=text, values=values, budget=budget, depth=depth + 1)
        if nested is None:
            return None
        found.extend(nested)
        if len(found) > _MAX_CANDIDATES:
            return None
    return found


def name_may_be(*, name: str, names: frozenset[str]) -> bool:
    """Whether a program named ``name`` may be one of ``names`` once globbed.

    A pattern made only of ``*`` and ``?`` names whatever sorts first in
    its directory, so it carries no name-shaped evidence. A brace list
    runs its first expansion: ``{psql,-d,prod}`` runs psql (GH-2010).
    """
    base = name.rsplit("/", 1)[-1]
    if base in names:
        return True
    if not _SHAPE_HINT_RE.search(base):
        return False
    if has_brace_list(word=name) and _first_expansion_may_be(word=name, names=names):
        return True
    if len(base) > _MAX_GLOB_CHARS:
        return True
    letters = frozenset("".join(names))
    base = _BRACE_GROUP_RE.sub(
        lambda match: _brace_as_wildcard(body=match.group(0), letters=letters), base
    )
    if not _GLOB_CHARS_RE.search(base) or _PURE_WILDCARD_RE.fullmatch(base):
        return False
    if "[:" in base or _EXTGLOB_RE.search(base) or "{" in base:
        return True
    pattern = base.replace("[^", "[!")
    return any(fnmatch.fnmatchcase(target, pattern) for target in names)


def has_brace_list(*, word: str) -> bool:
    """Whether ``word`` may hold a brace list, at any nesting depth."""
    return "{" in word and "}" in word and _is_list_brace(group=word)


def _is_list_brace(*, group: str) -> bool:
    return "," in group or ".." in group


def _first_expansion_may_be(*, word: str, names: frozenset[str]) -> bool:
    """Whether the first word ``word`` brace-expands to may be a name.

    Past the length cap, or when a brace list cannot be read innermost
    first (``{x,{q}}``), a word holding a name's letters may be it.
    """
    if len(word) > _MAX_GLOB_CHARS:
        return True
    first = _first_brace_expansion(word=word)
    if first is None:
        return bool(names_spelled_by(text=word, names=names))
    return name_may_be(name=first, names=names)


def _first_brace_expansion(*, word: str) -> str | None:
    """``word`` with each brace list replaced by its first item, innermost
    first: ``{x,{b,c}}q`` → ``xq``. ``None`` when a literal group hides
    a list around it."""
    while has_brace_list(word=word):
        match = next(
            (found for found in _BRACE_GROUP_RE.finditer(word) if _is_list_brace(group=found[0])),
            None,
        )
        if match is None:
            return None
        body = match.group(0)[1:-1]
        first = body.split(",", 1)[0] if "," in body else body.split("..", 1)[0]
        word = word[: match.start()] + first + word[match.end() :]
    return word


def _brace_as_wildcard(*, body: str, letters: frozenset[str]) -> str:
    if ".." in body or ("," in body and not letters.isdisjoint(body)):
        return "*"
    return body


def names_spelled_by(*, text: str, names: frozenset[str]) -> frozenset[str]:
    """Every name in ``names`` whose letters all appear in ``text``.

    Letters only, in any order and case: a substitution may reverse,
    translate or reorder what it prints (``$(rev <<< lqsp)``), so a
    computed word holding a name's letters may be that name.
    """
    present = frozenset(without_shell_quoting(text=text).casefold())
    return frozenset(name for name in names if frozenset(name) <= present)


def shaped_word_in(*, command: str, names: frozenset[str]) -> bool:
    """Whether any word of ``command`` globs or expands to one of ``names``.

    A cheap text scan that gates the structured check, which then asks
    whether that word is the program a segment runs.
    """
    if not _SHAPE_HINT_RE.search(command):
        return False
    stripped = without_shell_quoting(text=command)
    values = assigned_values(text=stripped)
    budget = NameExpansionBudget()
    # Every word is read here, not only programs, so the letters rule for
    # unresolved names stays with the callers that know the program word.
    return any(
        program_may_be(
            word=word, values=values, budget=budget, names=names, unresolved=_NOTHING_UNRESOLVED
        )
        for word in _TOKEN_SEPARATOR_RE.split(stripped)
        if _SHAPE_HINT_RE.search(word)
    )
