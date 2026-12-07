"""Validator: read-only SQL enforcement.

Ported from validate-sql.py.

Validates that db.sh / psql commands contain only read-only SQL.
Blocks direct psycopg2 / postgres:// connections.

``bq query`` gets the same read-only contract (GH-1633): a blanket
``Bash(bq query:*)`` allow auto-approved ``DELETE``/``MERGE`` against
BigQuery while every Postgres path was guarded. This closes that hole at
the hook. Every other ``bq`` verb that writes is refused too, and so is a
flag file the hook cannot read. The SQL and verb rules live in
``dev10x.core.domain.rules.read_only_sql``, shared with the ``bq_query``
MCP tool behind the ``dev10x-db:bq`` skill.
"""

from __future__ import annotations

import os
import re
import shlex
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar, Protocol

from dev10x.core.db_script import db_script
from dev10x.core.domain import HookInput, HookResult
from dev10x.core.domain.common.bash_tokens import (
    ANY_CASE_ENV_VAR_RE,
    SHAPED_CALL,
    STDIN_INTERPRETER_PATTERN,
    STDIN_READER_NAMES,
    SUBSTITUTION_WORD,
    CommandSegment,
    CommandTooComplexError,
    ExpansionBudget,
    FallbackCall,
    NestedCommand,
    ProgramProbe,
    UntokenizableCommandError,
    command_position_re,
    command_segments,
    command_units,
    fallback_calls,
    git_exec_commands,
    inline_stdin_texts,
    interpreter_reads_stdin,
    nested_commands,
    process_substitution_bodies,
    reads_stdin_script,
    runner_commands,
    runs_script_output,
    screen_budget,
    shell_command_strings,
    shell_stdin_scripts,
    split_tokens,
    stdin_producers,
    strip_command_wrappers,
    substitution_bodies,
    substitution_spans,
    tmux_command_name,
    typed_stream,
    typed_streams,
    without_shell_quoting,
    xargs_command,
)
from dev10x.core.domain.common.result import ErrorResult
from dev10x.core.domain.profile_tier import ProfileTier
from dev10x.core.domain.rules.read_only_sql import (
    BQ_READ_ONLY_VERBS,
    validate_bigquery_sql,
)
from dev10x.core.domain.rules.read_only_sql import (
    validate_read_only_sql as _validate_sql,
)
from dev10x.core.validators._program_names import (
    NameExpansionBudget,
    Unresolved,
    Values,
    assigned_values,
    bq_starts_a_word,
    decoded_escapes,
    has_brace_list,
    names_spelled_by,
    program_may_be,
    shaped_word_in,
)
from dev10x.core.validators.base import ValidatorBase

POSTGRES_CONN_RE = re.compile(r"postgres(?:ql)?://[^'\"\s]+:[^@'\"\s]+@[a-zA-Z0-9._-]+")

_PLUGIN_ROOT = Path(
    os.environ.get(
        "CLAUDE_PLUGIN_ROOT",
        str(Path(__file__).resolve().parents[4]),
    )
)
DB_SH_PATH = _PLUGIN_ROOT / db_script(plugin_root=_PLUGIN_ROOT)

DIRECT_CONN_MSG = (
    "BLOCKED: Direct database connection via psycopg2 or postgres:// URL "
    "is not allowed.\n"
    "Database writes are NEVER permitted. For read-only queries use "
    f"{DB_SH_PATH}.\n"
    "If database writes are needed, provide the SQL to the user to run manually."
)

# `bq query` flags that make even a SELECT write: its result lands in a
# table, or it is registered to run again later.
_BQ_WRITE_FLAGS = frozenset(
    {"--destination_table", "--replace", "--replace_data", "--append_table", "--schedule"}
)

# Flag tables from `bq --helpfull` and `command_query.py` (GH-1633). A
# value flag takes the NEXT token unless spelled `--flag=value`. A flag in
# none of these tables is refused, since the hook cannot tell what it eats.
_BQ_GLOBAL_VALUE_FLAGS = frozenset(
    {
        "--profile_file",
        "--log_dir",
        "--logger_levels",
        "--stderrthreshold",
        "--verbosity",
        "-v",
        "--application_default_credential_file",
        "--credential_file",
        "--oauth_access_token",
        "--quota_project_id",
        "--service_account",
        "--service_account_credential_file",
        "--service_account_private_key_file",
        "--service_account_private_key_password",
        "--alpha",
        "--api",
        "--api_version",
        "--apilog",
        "--bigquery_discovery_api_key",
        "--bigqueryrc",
        "--ca_certificates_file",
        "--dataset_id",
        "--discovery_file",
        "--format",
        "--httplib2_debuglevel",
        "--job_id",
        "--job_property",
        "--location",
        "--max_rows_per_request",
        "--project_id",
        "--proxy_address",
        "--proxy_password",
        "--proxy_port",
        "--proxy_username",
        "--request_reason",
        "--trace",
        "--universe_domain",
        "--flagfile",
        "--undefok",
    }
)
_BQ_GLOBAL_BOOLEAN_FLAGS = frozenset(
    {
        "--enable_python_profilez",
        "--help",
        "-?",
        "--helpfull",
        "--helpshort",
        "--helpxml",
        "--only_check_args",
        "--only_check_flags",
        "--pdb",
        "--pdb_post_mortem",
        "--run_with_pdb",
        "--run_with_profiling",
        "--show_build_data",
        "--use_cprofile_for_profiling",
        "--version",
        "--alsologtostderr",
        "--logtostderr",
        "--showprefixforinfo",
        "--use_gce_service_account",
        "--use_google_auth",
        "--debug_mode",
        "--disable_ssl_validation",
        "--enable_gdrive",
        "--enable_resumable_uploads",
        "--fingerprint_job_id",
        "--headless",
        "--jobs_query_use_request_id",
        "--jobs_query_use_results_from_response",
        "--mtls",
        "--quiet",
        "-q",
        "--synchronous_mode",
        "--sync",
        "--use_gcloud_config",
        "--use_gcloud_config_cache",
        "--use_lep",
        "--use_regional_endpoints",
        "--use_rep",
        "--log_unhashed_argv",
        "--syslog_on_start",
    }
)
_BQ_QUERY_VALUE_FLAGS = _BQ_GLOBAL_VALUE_FLAGS | {
    "--destination_table",
    "--destination_schema",
    "--start_row",
    "-s",
    "--max_rows",
    "-n",
    "--priority",
    "--request_id",
    "--min_completion_ratio",
    "--external_table_definition",
    "--udf_resource",
    "--maximum_billing_tier",
    "--maximum_bytes_billed",
    "--schema_update_option",
    "--label",
    "--parameter",
    "--time_partitioning_type",
    "--time_partitioning_expiration",
    "--time_partitioning_field",
    "--range_partitioning",
    "--clustering_fields",
    "--destination_kms_key",
    "--script_statement_timeout_ms",
    "--script_statement_byte_budget",
    "--max_statement_results",
    "--max_child_jobs",
    "--job_timeout_ms",
    "--schedule",
    "--display_name",
    "--target_dataset",
    "--connection_property",
    "--session_id",
    "--job_creation_mode",
    "--max_slots",
    "--reservation_id",
}
_BQ_QUERY_BOOLEAN_FLAGS = _BQ_GLOBAL_BOOLEAN_FLAGS | {
    "--batch",
    "--append_table",
    "--rpc",
    "--replace",
    "--replace_data",
    "--allow_large_results",
    "--dry_run",
    "--require_cache",
    "--use_cache",
    "--flatten_results",
    "--use_legacy_sql",
    "--require_partition_filter",
    "--no_auto_scheduling",
    "--create_session",
    "--continuous",
}

# Ways to hand bq flags the command line does not show. absl here has no
# `--fromenv`, but an absl that does would read `FLAGS_*` variables.
_BQ_FLAG_FILE_FLAGS = frozenset({"--flagfile", "--bigqueryrc", "--fromenv", "--tryfromenv"})
# A dashed word may carry the name glued to a short option: `-OHOME=x`.
_BQ_RC_NAME_RE = re.compile(
    r"BIGQUERYRC|(?<![\w${])(?:HOME|FLAGS_\w*)\b|(?<!\S)-\S*?(?:HOME|FLAGS_)"
)
# What the bare-word pattern above skips: `${HOME:=x}` and `${HOME[0]:=x}`
# assign, and `{HOME,X}=x` brace-expands to an assignment (GH-2019).
_BQ_RC_TEXT_RE = re.compile(
    r"\$\{(?:HOME|FLAGS_\w*)(?::?=|\[)|(?<!\$)\{(?:HOME|FLAGS_\w*),|,(?:HOME|FLAGS_\w*)[,}]"
)
_BUILTIN_WORD_RE = re.compile(r"(?<![\w./-])builtin\s+(?:--\s+)?")
_LOOSE_CONTEXT_RE = re.compile(r"[$`]|[<>]\(")
_EXPORTING_BUILTINS = frozenset({"export", "declare", "typeset", "readonly", "local", "env"})
_COMPUTED_WORD_RE = re.compile(r"[$`]")
_SIMPLE_COMMAND_END_RE = re.compile(r"[;&|\n]")

_BQ_NAMES = frozenset({"bq"})
_BQ_WORD_RE = re.compile(r"(?<![\w.-])bq(?![\w.-])")
_BQ_LETTERS_WINDOW = 1024
_BQ_LETTERS_MAX_CALLS = 64
_BQ_LETTERS_ENDS = frozenset(";&|\n)`")

BQ_FLAG_FILE_DETAIL = (
    "--flagfile, --bigqueryrc, --fromenv, BIGQUERYRC, HOME and FLAGS_* hand "
    "bq flags this hook cannot read, and such flags can turn a SELECT into a "
    "write. The default ~/.bigqueryrc is outside this check."
)
BQ_NO_VERB_DETAIL = "no bq command could be read from text the hook cannot split."
BQ_COMPUTED_PROGRAM_DETAIL = (
    "a substitution prints `bq`, so the program the command runs cannot be read."
)
BQ_SHAPED_PROGRAM_DETAIL = (
    "a program name in text the hook cannot split may glob or expand to `bq`."
)
BQ_STDIN_LETTERS_DETAIL = (
    "text piped into a shell or runner holds the letters of `bq`, so it may run it."
)

BQ_STDIN_MSG = (
    "BLOCKED: `bq query` without inline SQL reads the query from stdin, "
    "which the read-only check cannot inspect.\n"
    "Pass the SELECT as the final argument instead: "
    "bq query --nouse_legacy_sql 'SELECT …'"
)


def _bq_write_message(*, detail: str) -> str:
    return (
        f"BLOCKED by db safety hook: {detail}\n\n"
        "BigQuery access is read-only (GH-1633). Print the statement for the "
        "user to run manually. Pass flag values as --flag=value."
    )


DIRECT_PSQL_MSG = (
    "BLOCKED: Direct psql calls are not allowed. "
    f"Use {DB_SH_PATH} instead.\n"
    f"Example: {DB_SH_PATH} mydb "
    '"SELECT count(*) FROM my_table"'
)


def _is_psql_binary(token: str) -> bool:
    return token == "psql" or token.endswith("/psql")


# A word that hands psql to something else to run (GH-2001): a command
# string that opens on it (`tmux send-keys -l 'psql -d x'`, a trailing
# `\n` typed into screen), or a value that names it as a program
# (`core.pager=psql`, `GIT_PAGER=/usr/bin/psql`, `alias.x=!psql`).
_PSQL_PATH = r"(?:[^\s'\"=!|]*/)?psql"
_PSQL_LEADS_RE = re.compile(rf"^\s*{_PSQL_PATH}(?=$|\s|\\|\^|;|&|\|)")
_PSQL_AS_VALUE_RE = re.compile(rf"[=!|]\s*['\"]?{_PSQL_PATH}(?![\w.-])")


def _names_psql(token: str) -> bool:
    return (
        _is_psql_binary(token)
        or bool(_PSQL_LEADS_RE.match(token))
        or bool(_PSQL_AS_VALUE_RE.search(token))
    )


# A shell or `env` assignment whose value a program may run: GIT_PAGER,
# EDITOR, LESSOPEN, GIT_CONFIG_VALUE_0 … Every name counts, not a list of
# known ones, so an unlisted variable cannot slip through (GH-2001).
# Unlike ANY_CASE_ENV_VAR_RE, a quoted value may hold blanks.
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(.+)$", re.DOTALL)
_ASSIGNED_PROGRAM_PREFIXES = "|!"
# A value computed by a substitution: `GIT_PAGER=$(…)`, `core.pager=`…``.
_SUBSTITUTED_VALUE_RE = re.compile(r"[=!]['\"]?(?:\$\(|`)")
# A substitution left in a word: raw inside double quotes, or the
# lexer's SUBSTITUTION_WORD placeholder.
_SUBSTITUTION_RE = re.compile(rf"\$\(|`|{re.escape(SUBSTITUTION_WORD)}")
# A script runner handed a substitution's output: `eval "$(…)"`,
# `source <(…)`, `bash <(…)`. The output may spell psql with no `psql` in
# the raw text, so the walk runs (GH-2005).
_SCRIPT_RUNNER_RE = re.compile(
    r"\b(?:eval|source|bash|sh|zsh|dash|ksh|csh|tcsh|fish|ash|rbash|mksh)\s"
    r"|(?:^|[;&|(\n])[^\S\n]*\.\s"
)
_ANY_SUBSTITUTION_RE = re.compile(r"\$\(|`|[<>]\(")


def _runs_substitution(*, command: str) -> bool:
    return bool(_ANY_SUBSTITUTION_RE.search(command)) and bool(
        _SCRIPT_RUNNER_RE.search(without_shell_quoting(text=command))
    )


# Keystrokes typed through an opaque runner (cursor moves, history keys)
# can reorder what was typed, so its letters are judged as a multiset.
_PSQL_LETTERS = frozenset("psql")
_PSQL_NAMES = frozenset({"psql"})


def _fallback_hits(*, text: str, names: frozenset[str]) -> Iterator[tuple[str, FallbackCall]]:
    """Each target an untokenizable ``text`` may run at a keyword or runner
    position (GH-2010 H-E), with its call.

    A word holding an escape, a substitution or a brace list
    (``$'\\x70sql'``, ``p$()sql``, ``{psql,-d,x}``) counts when its decoded
    letters spell the target, as a computed name does.
    """
    for call in fallback_calls(text=text, names=names, shaped=True):
        if call.name != SHAPED_CALL:
            yield call.name, call
            continue
        decoded = without_shell_quoting(text=decoded_escapes(text=call.word))
        for name in sorted(names_spelled_by(text=decoded, names=names)):
            yield name, call


_PSQL_PROBE = ProgramProbe.for_program(program="psql")
# screen and tmux type keystrokes that may spell psql with no `psql` in
# the raw text: `tmux send-keys -H 70 73 71 6c 0a`, `stuff '\160sql'`.
_KEYSTROKE_RUNNER_PROBE = ProgramProbe.for_program(program="screen|tmux")
# Fail-closed fallback for a unit the segmenter cannot tokenize.
_PSQL_COMMAND_POSITION_RE = command_position_re(program="psql")


# Programs that only search or print their operands, so a `psql` token after
# one of them is a pattern or text: `rg -n 'psql' projects.yaml` (GH-1790).
_TEXT_ONLY_EXECUTABLES = frozenset(
    {"ack", "ag", "cat", "echo", "egrep", "fgrep", "grep", "head", "printf", "rg", "tail", "wc"}
)
# A text tool counts only by bare name or from a system bin directory:
# `./cat psql` or `/tmp/x/cat psql` runs whatever that file is.
_SYSTEM_BIN_DIRS = frozenset({"/bin", "/usr/bin", "/usr/local/bin"})
# A segment that chains, substitutes, opens a subshell or process
# substitution (`cat <( psql … )`), backgrounds, or spans a heredoc line
# may run psql after the search tool; `rg --pre`, `rg --hostname-bin` and
# `ag/ack --pager` run a program of their own. None of these is exempt.
_EXEMPTION_BREAKERS_RE = re.compile(r"&|;|\n|`|[()]|--pre|--pager|--hostname-bin")


def _is_text_only_program(word: str) -> bool:
    directory, _, name = word.rpartition("/")
    return name in _TEXT_ONLY_EXECUTABLES and (not directory or directory in _SYSTEM_BIN_DIRS)


def _psql_is_an_operand(*, segment: str, parts: list[str]) -> bool:
    if _EXEMPTION_BREAKERS_RE.search(segment):
        return False
    words = strip_command_wrappers(parts=parts)
    return bool(words) and _is_text_only_program(words[0])


def _psql_word_anywhere(*, command: str) -> bool:
    """The fail-closed word rule: any bare ``psql`` word blocks (GH-1809).

    Only a plain segment headed by a text tool is exempt, and a
    ``docker exec`` / ``op run`` segment is left to the wrapped-write
    check. The command-position walk adds blocks on top of this rule and
    never removes one, so nothing this rule blocks can pass.
    """
    for segment in _split_pipe_segments(command):
        segment = segment.strip()
        try:
            parts = shlex.split(segment)
        except ValueError:
            parts = []
        if _is_exempt_psql_wrapper(parts):
            continue
        if any(_names_psql(token) for token in parts) and not _psql_is_an_operand(
            segment=segment, parts=parts
        ):
            return True
    return False


def _runs_psql(parts: list[str]) -> bool:
    return any(words and _is_psql_binary(words[0]) for words in _program_readings(parts=parts))


def _shared_reading_runs_psql(*, parts: list[str]) -> bool:
    """:func:`_runs_psql` on the shared reading alone, for an exemption."""
    words = strip_command_wrappers(parts=parts)
    return bool(words) and _is_psql_binary(words[0])


# An assignment ANY_CASE_ENV_VAR_RE does not skip: a quoted value with a
# blank (`FOO='a b' dropdb x`) or an append (`FOO+=x`). Bash still reads
# it as an assignment, so the program behind it runs (GH-2010).
_UNSKIPPED_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
# Where such a token can come from in raw text: an append, a value whose
# blank is quoted or escaped, or a value computed by `$(…)`, `` `…` ``,
# `${…}` or `$'…'`, which may hold a blank too. A value word stops at the
# next `=`, so a run like `A=b=b=…` is scanned once.
_UNSKIPPED_ASSIGNMENT_HINT_RE = re.compile(r"\w\+=|=[^\s;&|()<>=]*(?:['\"\\`]|\$[({'])")


# A token that may be an assignment the shared reading keeps: an append,
# or a value holding a blank or an open brace. Tokens are joined on NUL,
# and a match starts only at a token start; argv holding a NUL of its
# own takes the loop instead.
_TOKEN_JOIN = "\0"
_UNSKIPPED_TOKEN_RE = re.compile(r"(?:^|\0)[A-Za-z_][A-Za-z0-9_]*(?:\+=|=[^\0]*?[\s{])")


def _is_unskipped_assignment(*, token: str) -> bool:
    return bool(_UNSKIPPED_ASSIGNMENT_RE.match(token)) and not ANY_CASE_ENV_VAR_RE.match(token)


def _without_unskipped_assignments(*, parts: list[str]) -> list[str]:
    """``parts`` without the assignments the shared reading keeps.

    The lexer splits ``FOO=${x:-a b}`` at its blank, so an assignment
    whose ``{`` is still open takes the tokens up to its ``}`` with it.
    One regex over the joined tokens rules most argv out first, so a
    long run of flags costs no Python loop.
    """
    joined = _TOKEN_JOIN.join(parts)
    separators_only = joined.count(_TOKEN_JOIN) == max(len(parts) - 1, 0)
    if separators_only and not _UNSKIPPED_TOKEN_RE.search(joined):
        return parts
    kept: list[str] = []
    open_braces = 0
    for token in parts:
        if open_braces:
            open_braces = max(0, open_braces + token.count("{") - token.count("}"))
            continue
        if _is_unskipped_assignment(token=token):
            continue
        if _UNSKIPPED_ASSIGNMENT_RE.match(token):
            open_braces = max(0, token.count("{") - token.count("}"))
            if open_braces:
                continue
        kept.append(token)
    return kept


def _program_readings(*, parts: list[str]) -> list[list[str]]:
    """The argv ``parts`` may run: the shared reading, and the one past an
    assignment it does not skip (GH-2010).

    Only a refusal reads the second; an exemption keeps the shared reading
    alone, so ``FOO='a b' echo psql`` is not newly exempt as an ``echo``.
    """
    readings = [strip_command_wrappers(parts=parts)]
    kept = _without_unskipped_assignments(parts=parts)
    if len(kept) != len(parts):
        readings.append(strip_command_wrappers(parts=kept))
    return [*readings, *(launched for words in readings for launched in _launched(words=words))]


# Launchers the shared walk does not unwrap, whose later words may be the
# program they start: `runuser -u app -- psql`, `sshpass -p x dropdb`,
# `nc -e psql h 1`, `socat - EXEC:psql` (GH-2010). docker-compose runs
# one only behind its exec/run verb.
_LAUNCHERS = frozenset(
    {"runuser", "sshpass", "at", "batch", "expect", "nc", "ncat", "socat", "script"}
)
_VERB_LAUNCHERS = frozenset({"docker-compose"})
_LAUNCHER_VERBS = frozenset({"exec", "run"})
# Each reading copies the rest of the argv, so more targets than this
# behind one launcher are refused rather than read.
_MAX_LAUNCHED = 8


def _launched(*, words: list[str]) -> list[list[str]]:
    """The argv a launcher may start from each target word after it."""
    if not words:
        return []
    launcher = Path(words[0]).name
    verb_seen = launcher in _LAUNCHERS
    if not verb_seen and launcher not in _VERB_LAUNCHERS:
        return []
    launched: list[list[str]] = []
    for index, word in enumerate(words[1:], start=1):
        verb_seen = verb_seen or word in _LAUNCHER_VERBS
        # `EXEC:dropdb x` names its program after the last colon.
        pieces = word.rpartition(":")[2].split()
        if not verb_seen or not pieces or Path(pieces[0]).name not in _LAUNCH_TARGETS:
            continue
        if len(launched) == _MAX_LAUNCHED:
            raise _TooComplexError("too many programs behind one launcher")
        launched.append([*pieces, *words[index + 1 :]])
    return launched


def _assignment_variants(*, segments: Iterable[CommandSegment]) -> list[CommandSegment]:
    """Each segment again without the assignments the shared walk does not
    skip, so its runners and scripts are read too (GH-2010)."""
    variants: list[CommandSegment] = []
    for segment in segments:
        kept = _without_unskipped_assignments(parts=list(segment.argv))
        if len(kept) != len(segment.argv):
            variants.append(replace(segment, argv=tuple(kept)))
    return variants


@dataclass(frozen=True)
class _PsqlUnit:
    text: str
    segments: tuple[CommandSegment, ...] | None
    opaque: bool = False


def _assigned_programs(*, parts: list[str]) -> list[str]:
    """Values assigned anywhere in ``parts``, read as programs (GH-2001).

    Covers the prefix (``GIT_PAGER=psql git log``), ``env``/``sudo``
    assignments and ``export``/``declare``/``alias`` arguments. A text
    tool's operand (``echo PAGER=psql``) is text, not an assignment.
    """
    program = strip_command_wrappers(parts=parts)
    if program and _is_text_only_program(program[0]):
        return []
    values = [match.group(1) for token in parts if (match := _ASSIGNMENT_RE.match(token))]
    # A value may itself list `key=value` pairs whose values git runs:
    # GIT_CONFIG_PARAMETERS="'core.pager'='psql'" (GH-2005).
    pairs = [
        word.partition("=")[2]
        for value in values
        for word in split_tokens(command=value)
        if "=" in word
    ]
    return [value.lstrip(_ASSIGNED_PROGRAM_PREFIXES) for value in (*values, *pairs)]


# tmux and screen commands whose arguments are themselves a tmux/screen
# command line or a shell command: `if-shell true 'run-shell psql'`,
# `bind x exec psql`. Every argument of a keystroke runner is judged as a
# command (`display-popup -E psql`, `set-buffer` + `paste-buffer`,
# `register` + `paste`), and these are read one level deeper (GH-2001).
_KEYSTROKE_RUNNERS = frozenset({"tmux", "screen"})
_KEYSTROKE_NESTING_COMMANDS = frozenset(
    {"if-shell", "if", "run-shell", "run", "display-popup", "popup", "pipe-pane", "pipep"}
    | {"bind-key", "bind", "confirm-before", "confirm", "command-prompt", "display-menu"}
    | {"menu", "new-session", "new", "new-window", "neww", "split-window", "splitw"}
    | {"respawn-pane", "respawnp", "respawn-window", "respawnw", "send-keys", "send"}
    | {"set-buffer", "setb", "set-hook", "eval", "stuff", "register", "exec", "screen"}
)


def _runner_argument_words(*, words: list[str]) -> list[str]:
    found: list[str] = []
    for word in words:
        if word.startswith("-"):
            continue
        found.append(word)
        inner = split_tokens(command=word)
        if len(inner) > 1 and (
            inner[0] in _KEYSTROKE_NESTING_COMMANDS
            or tmux_command_name(token=inner[0]) in _KEYSTROKE_NESTING_COMMANDS
        ):
            found.extend(_runner_argument_words(words=inner[1:]))
    return found


def _keystroke_runner_words(*, parts: list[str]) -> list[str]:
    start = next(
        (idx for idx, token in enumerate(parts) if Path(token).name in _KEYSTROKE_RUNNERS),
        None,
    )
    program = strip_command_wrappers(parts=parts)
    if start is None or (program and _is_text_only_program(program[0])):
        return []
    return _runner_argument_words(words=parts[start + 1 :])


UNTOKENIZABLE_RUNNER_MSG = (
    "BLOCKED: this command types keystrokes into a terminal (screen/tmux) or "
    "sets a program-running value (git -c, GIT_PAGER=…) next to psql, and it "
    "could not be tokenized, so what it runs cannot be checked.\n"
    f"Fix the quoting, or use {DB_SH_PATH} for read-only queries."
)
# Fail-closed reading of an untokenizable unit (GH-2001): a keystroke
# runner in command position, or a git/assignment program slot beside the
# letters of psql.
_KEYSTROKE_POSITION_RE = command_position_re(program="screen|tmux")
_PROGRAM_SLOT_RE = re.compile(r"\bgit\b|[A-Za-z_][A-Za-z0-9_]*=")


def _hides_a_program(*, text: str) -> bool:
    if _KEYSTROKE_POSITION_RE.search(text):
        return True
    return bool(_PROGRAM_SLOT_RE.search(text)) and _PSQL_LETTERS <= set(
        without_shell_quoting(text=text)
    )


def _spells_psql(*, unit: _PsqlUnit) -> bool:
    return unit.opaque and _PSQL_LETTERS <= set(unit.text)


# Hard caps on what one hook call may expand. A hook that runs past its
# timeout is killed, and a killed hook is not a block, so a command too
# nested to judge in time is blocked up front instead (GH-2005).
_MAX_COMMAND_CHARS = 64 * 1024
_MAX_UNITS = 512
_MAX_LEXED_CHARS = 256 * 1024
_MAX_DEPTH = 32
_MAX_OPERAND_SUFFIXES = 64
_MAX_FALLBACK_CHARS = 4 * 1024
_MAX_PRINTED_CHARS = 64 * 1024

TOO_COMPLEX_MSG = (
    "BLOCKED: this command is too complex for DX004 to judge: it nests more "
    f"runners, scripts or values than the hook can expand in time (over "
    f"{_MAX_UNITS} units, depth {_MAX_DEPTH}, {_MAX_COMMAND_CHARS} characters, "
    f"{_MAX_OPERAND_SUFFIXES} operands of an unknown program, or an unparseable "
    f"part over {_MAX_FALLBACK_CHARS} characters).\n"
    f"Split it into simpler commands, or use {DB_SH_PATH} for read-only queries."
)


# One error for DX004's caps and the shared walk's (GH-2017), so every
# `except _TooComplexError` below blocks either.
_TooComplexError = CommandTooComplexError


def _cap_fallback(*, text: str) -> None:
    """Refuse a long untokenizable unit before a command-position regex
    reads it: that search is quadratic on `ssh -o a -o a …` (GH-2005)."""
    if len(text) > _MAX_FALLBACK_CHARS:
        raise _TooComplexError


@dataclass
class _StdinBudget:
    """Characters the stdin payloads of one check may copy (GH-2010)."""

    chars: int = 0

    def charge(self, *, size: int) -> None:
        self.chars += size
        if self.chars > _MAX_LEXED_CHARS:
            raise _TooComplexError("stdin payloads too long to read")


@dataclass
class _WalkBudget:
    """Units and characters one DX004 check has expanded so far.

    ``screen`` is the screen keys the whole check may read (GH-2017).
    """

    units: int = 0
    chars: int = 0
    screen: ExpansionBudget = field(default_factory=screen_budget)
    stdin: _StdinBudget = field(default_factory=_StdinBudget)

    def charge(self, *, text: str, depth: int) -> None:
        self.units += 1
        self.chars += len(text)
        if (
            self.units > _MAX_UNITS
            or self.chars > _MAX_LEXED_CHARS
            or depth > _MAX_DEPTH
            or len(text) > _MAX_COMMAND_CHARS
        ):
            raise _TooComplexError


def _unknown_program_operands(*, words: list[str]) -> list[str]:
    """Every operand suffix of a program run from a path the hook cannot vouch for.

    ``./git psql`` or ``/tmp/x/cat psql`` runs whatever that file is, so each
    suffix starting at a plain word is a candidate command line, re-read
    by the shell as ``ssh`` does (GH-2005). A bare name or a system bin
    path is left to the runner tables.
    """
    if not words or "/" not in words[0]:
        return []
    directory = words[0].rpartition("/")[0]
    if directory in _SYSTEM_BIN_DIRS:
        return []
    operands = words[1:]
    starts = [start for start, word in enumerate(operands) if not word.startswith("-")]
    if len(starts) > _MAX_OPERAND_SUFFIXES:
        raise _TooComplexError
    return [" ".join(operands[start:]) for start in starts]


def _host_wrapped_commands(*, parts: list[str]) -> list[str]:
    """What ``op run`` wraps, unless it is psql itself (GH-2005 review F5).

    ``op run`` executes on this host, so ``op run -- bash -c 'psql …'`` is a
    host shell. Only a wrapped psql keeps the exemption and goes to the
    wrapped-write check. ``docker exec`` runs inside its container and
    hands over nothing.
    """
    if Path(parts[0]).name != "op":
        return []
    return [
        nested.command
        for nested in nested_commands(parts=parts)
        if not _shared_reading_runs_psql(parts=split_tokens(command=nested.command))
    ]


def _script_commands(*, segment: CommandSegment) -> list[str]:
    """Commands ``segment`` runs as a script: a shell's ``-c`` string, its
    heredoc or here-string, git's exec forms, an unknown program's operands
    (GH-2005)."""
    parts = list(segment.argv)
    words = strip_command_wrappers(parts=parts)
    return [
        *shell_command_strings(parts=parts),
        *shell_stdin_scripts(segment=segment),
        *git_exec_commands(parts=words),
        *_unknown_program_operands(words=words),
    ]


# A payload that reaches a runner's stdin (GH-2010): `echo psql | bash`,
# `ssh db01 <<'EOF'`, `echo psql | xargs tmux send-keys -l`. The probe
# only gates the structured read below, so an over-match costs one pass.
_STDIN_FEED_RE = re.compile(r"\||<|>\(")
_STDIN_READER_PROBE = ProgramProbe.for_program(
    program="|".join(
        [
            *sorted(re.escape(name) for name in STDIN_READER_NAMES if name != "."),
            STDIN_INTERPRETER_PATTERN,
        ]
    )
)
_DOT_SOURCER_RE = re.compile(r"(?:^|[\s|;&(])\.\s")
# printf and `echo -e` turn these into a line break or blank.
_LITERAL_BREAK_RE = re.compile(r"\\[nrt]")


def _may_feed_stdin(*, command: str) -> bool:
    return bool(_STDIN_FEED_RE.search(command)) and (
        _STDIN_READER_PROBE.found_in(command=command) or bool(_DOT_SOURCER_RE.search(command))
    )


def _may_feed_psql_letters(*, command: str) -> bool:
    """A stdin payload that may spell psql only by its letters:
    ``printf 'p%sql' s | bash`` (GH-2010)."""
    return _PSQL_LETTERS <= set(command) and _may_feed_stdin(command=command)


def _producer_texts(*, segment: CommandSegment) -> list[str]:
    """What a producer may print: each operand, all of them joined, and the
    heredoc or here-string it reads (``cat <<'EOF' | sh``)."""
    operands = list(segment.argv[1:])
    return [
        *operands,
        *(_LITERAL_BREAK_RE.sub("\n", operand) for operand in operands if "\\" in operand),
        " ".join(operands),
        *inline_stdin_texts(segment=segment),
    ]


def _stdin_readings(*, segment: CommandSegment) -> list[list[str]]:
    parts = list(segment.argv)
    kept = _without_unskipped_assignments(parts=parts)
    return [parts, kept] if len(kept) != len(parts) else [parts]


def _stdin_payloads(
    *, unit: str, segments: tuple[CommandSegment, ...], budget: _StdinBudget
) -> list[tuple[str, bool]]:
    """``(text, opaque)`` units for what each stdin reader in ``unit`` runs.

    A shell, ``source``, ``ssh``, ``su``, ``sudo -s``, a container's
    ``exec`` and ``tmux load-buffer -`` run their input, so the producers'
    operands and heredocs are read as a script, and their whole text by
    its letters, as ``bash <(…)`` is. xargs appends the input's words to
    its command, so that command is read with them (GH-2010).
    """
    if not _may_feed_stdin(command=unit):
        return []
    payloads: list[tuple[str, bool]] = []
    for index, segment in enumerate(segments):
        readings = _stdin_readings(segment=segment)
        reads_script = any(reads_stdin_script(parts=reading) for reading in readings)
        xargs = [found for reading in readings if (found := xargs_command(parts=reading))]
        if not reads_script and not xargs:
            continue
        span = stdin_producers(segments=segments, index=index, command=unit)
        budget.charge(size=len(span))
        producers = [segments[position] for position in span]
        fed = inline_stdin_texts(segment=segment)
        added = len(payloads)
        if reads_script:
            payloads.append(("\n".join(_script_lines(producers=producers, fed=fed)), False))
            if producers:
                payloads.append((_printed_text(producers=producers), True))
            if fed and any(interpreter_reads_stdin(parts=reading) for reading in readings):
                payloads.append(("\n".join(fed), True))
        if xargs:
            payloads.extend(_xargs_payloads(xargs=xargs, producers=producers, fed=fed))
        budget.charge(size=sum(len(text) for text, _ in payloads[added:]))
    return payloads


def _script_lines(*, producers: list[CommandSegment], fed: list[str]) -> list[str]:
    return [
        *(text for producer in producers for text in _producer_texts(segment=producer)),
        *fed,
    ]


def _printed_text(*, producers: list[CommandSegment]) -> str:
    return "\n".join(
        "\n".join([shlex.join(producer.argv), *inline_stdin_texts(segment=producer)])
        for producer in producers
    )


def _xargs_payloads(
    *,
    xargs: list[tuple[list[str], str]],
    producers: list[CommandSegment],
    fed: list[str],
) -> list[tuple[str, bool]]:
    """xargs's command with the input's words appended, with the input as
    one word (``-0``, ``-d``), and with it put where ``-I`` says."""
    texts = [
        *(operand for producer in producers for operand in producer.argv[1:]),
        *(text for producer in producers for text in inline_stdin_texts(segment=producer)),
        *fed,
    ]
    words = [word for text in texts for word in _LITERAL_BREAK_RE.sub(" ", text).split()]
    line = " ".join(words)
    payloads: list[tuple[str, bool]] = []
    for command, replace_string in xargs:
        payloads.append((shlex.join([*command, *words]), False))
        payloads.append((shlex.join([*command, line]), False))
        if replace_string:
            replaced = [word.replace(replace_string, line) for word in command]
            payloads.append((shlex.join(replaced), False))
    return payloads


def _psql_units(*, command: str, budget: _WalkBudget) -> Iterator[_PsqlUnit]:
    """Every unit ``command`` runs, with its segments (``None`` if untokenizable).

    Like :func:`command_units`, but a ``docker exec`` / ``op run`` segment
    hands over no nested unit: its psql is judged by the wrapped-write
    check instead of the direct-psql gate (GH-1809). Every other runner
    (``ssh``, ``watch``, ``eval``, ``kubectl exec`` …) nests as usual, and
    so do typed keystrokes, git's configured programs and assigned
    variables (GH-2001).
    """
    seen: set[tuple[str, bool]] = set()
    pending: list[tuple[str, bool, int]] = [(command, False, 0)]
    while pending:
        unit, opaque, depth = pending.pop()
        if (unit, opaque) in seen or not unit.strip():
            continue
        seen.add((unit, opaque))
        budget.charge(text=unit, depth=depth)
        child = depth + 1
        bodies = substitution_bodies(unit, include_backticks=True)
        pending.extend((body, False, child) for body in bodies)
        try:
            segments = command_segments(command=unit)
        except UntokenizableCommandError:
            yield _PsqlUnit(text=unit, segments=None, opaque=opaque)
            continue
        yield _PsqlUnit(text=unit, segments=segments, opaque=opaque)
        pending.extend(
            (text, fed_opaque, child)
            for text, fed_opaque in _stdin_payloads(
                unit=unit, segments=segments, budget=budget.stdin
            )
        )
        pending.extend(
            (stream.command, stream.opaque, child)
            for stream in typed_stream(
                segments=[segment.argv for segment in segments], screen_budget=budget.screen
            )
        )
        runs_output = False
        computes_value = False
        substituted_value = bool(_SUBSTITUTED_VALUE_RE.search(unit))
        for segment in (*segments, *_assignment_variants(segments=segments)):
            parts = list(segment.argv)
            if _is_exempt_psql_wrapper(parts):
                pending.extend(
                    (wrapped, False, child) for wrapped in _host_wrapped_commands(parts=parts)
                )
                continue
            nested = runner_commands(parts=parts, screen_budget=budget.screen)
            slots = [
                *(candidate.command for candidate in nested),
                *_assigned_programs(parts=parts),
                *_keystroke_runner_words(parts=parts),
                *_script_commands(segment=segment),
            ]
            runs_output = runs_output or runs_script_output(parts=parts)
            pending.extend((candidate.command, candidate.opaque, child) for candidate in nested)
            pending.extend((slot, False, child) for slot in slots[len(nested) :])
            computes_value = (
                computes_value
                or substituted_value
                or any(_SUBSTITUTION_RE.search(slot) for slot in slots)
            )
        if runs_output:
            # `source <(echo psql …)` runs what the body prints, so the
            # body is judged by its letters (GH-2005).
            pending.extend((body, True, child) for body in process_substitution_bodies(unit))
        if computes_value:
            # The output names the program (`GIT_PAGER=$(echo psql)`),
            # so the producing body is judged by its letters.
            pending.extend((body, True, child) for body in bodies)


def _is_exempt_psql_wrapper(parts: list[str]) -> bool:
    """psql wrapped by ``docker exec`` or ``op run`` is exempt (GH-474 #4).

    ``docker exec <container> psql …`` runs inside a container — the container,
    not the host hook, is the trust boundary — and ``op run -- psql …`` routes
    through the sanctioned 1Password secrets wrapper. Neither is a direct host
    psql call, so the *direct-psql* gate does not apply.

    The exemption covers reads only. A wrapped invocation still has its SQL
    checked by :func:`_check_wrapped_psql_writes` — see GH-1034.
    """
    if not parts:
        return False
    command = Path(parts[0]).name
    if command == "docker" and "exec" in parts[1:]:
        return True
    if command == "op" and "run" in parts[1:]:
        return True
    return False


# psql short options that consume a value. getopt ends a bundle at the
# first such letter, so `-tAc "SELECT 1"` is `-t -A -c "SELECT 1"` and
# `-cSELECT 1` attaches the value directly. Without the full set, a
# bundle like `-tAf` would be read as flags and its file argument missed.
_PSQL_VALUE_OPTS = frozenset("cdfFhLoPpRTUv")
_PSQL_SQL_OPT = "c"
_PSQL_FILE_OPT = "f"

WRAPPED_SCRIPT_MSG = (
    "BLOCKED: psql -f/--file runs a script whose contents cannot be checked "
    "at match time, so it is treated as a write.\n"
    f"For read-only queries use {DB_SH_PATH}.\n"
    "If the script performs writes, provide it to the user to run manually."
)

WRAPPED_WRITE_HINT = (
    "The docker exec / op run exemption covers reads only — a wrapped write "
    "is still a write. Print the SQL for the user to run manually."
)


def _psql_args(parts: list[str]) -> list[str]:
    """Tokens the wrapped ``psql`` binary itself receives.

    Slicing at the binary keeps wrapper flags (``op run --env-file=…``) out
    of the flag scan, so they cannot be mistaken for psql's own ``--file``.
    """
    for i, token in enumerate(parts):
        if _is_psql_binary(token):
            return parts[i + 1 :]
    return []


def _split_short_bundle(arg: str) -> tuple[str, str]:
    """Split a getopt short bundle into (option letters, attached value).

    Scanning stops at the first value-taking letter, which owns the rest
    of the token: ``-tAc`` → ``("tAc", "")`` and ``-cSELECT 1`` →
    ``("c", "SELECT 1")``.
    """
    body = arg[1:]
    for i, letter in enumerate(body):
        if letter in _PSQL_VALUE_OPTS:
            return body[: i + 1], body[i + 1 :]
    return body, ""


def _scan_psql_options(args: list[str]) -> tuple[list[str], bool]:
    """Return the inline SQL statements and whether a script file is read."""
    statements: list[str] = []
    reads_file = False
    i = 0
    while i < len(args):
        arg = args[i]
        step = 1
        if arg.startswith("--command="):
            statements.append(arg.split("=", 1)[1])
        elif arg == "--command":
            if i + 1 < len(args):
                statements.append(args[i + 1])
            step = 2
        elif arg.startswith("--file="):
            reads_file = True
        elif arg == "--file":
            reads_file = True
            step = 2
        elif arg.startswith("-") and not arg.startswith("--"):
            letters, attached = _split_short_bundle(arg)
            value = attached or (args[i + 1] if i + 1 < len(args) else "")
            if letters.endswith(_PSQL_FILE_OPT):
                reads_file = True
            elif letters.endswith(_PSQL_SQL_OPT):
                statements.append(value)
            if not attached and letters and letters[-1] in _PSQL_VALUE_OPTS:
                # The value is a separate token. Skipping it also keeps any
                # other value-taking option from having its argument read as
                # a flag (`-U drop_user`).
                step = 2
        i += step
    return statements, reads_file


# psql runs no stdin script when it lists databases or prints its
# version or help.
_PSQL_NO_SCRIPT_LONG = frozenset({"--list", "--version", "--help"})
_PSQL_NO_SCRIPT_LETTERS = frozenset("lV?")
# Producers whose output is their own operands, so the SQL they feed
# is visible; `echo -n`/`-e` options are not part of it.
_ECHO = "echo"
_TEXT_PRINTERS = frozenset({_ECHO, "printf"})
_ECHO_OPTION_RE = re.compile(r"-[neE]+")


_PSQL_LONG_VALUE_OPTIONS = frozenset(
    {"--dbname", "--host", "--port", "--username", "--output", "--log-file", "--set"}
    | {"--variable", "--field-separator", "--record-separator", "--pset", "--table-attr"}
    | {"--file", "--command"}
)
WRAPPED_STDIN_UNREAD_MSG = (
    "BLOCKED: psql behind docker exec / op run reads SQL that a printf "
    "producer repeats too often to read at match time, so it is treated as "
    "a write (GH-2010).\n"
    f"For read-only queries use {DB_SH_PATH}, or pass the SQL with -c.\n"
    "If the SQL performs writes, provide it to the user to run manually."
)


def _psql_reads_stdin(*, args: list[str]) -> bool:
    """psql reads SQL from stdin when no ``-c``/``-f`` gives it any and it
    is not only listing databases or printing its version or help. An
    option's value is skipped, so ``-o -V`` writes to a file named ``-V``."""
    statements, reads_file = _scan_psql_options(args)
    if statements or reads_file:
        return False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        idx += 1
        if arg.startswith("--"):
            name, equals, _ = arg.partition("=")
            if name in _PSQL_NO_SCRIPT_LONG:
                return False
            idx += int(not equals and _names_psql_value_option(name=name))
        elif arg.startswith("-") and arg != "-":
            letters, attached = _split_short_bundle(arg)
            if _PSQL_NO_SCRIPT_LETTERS & set(letters):
                return False
            idx += int(not attached and letters[-1] in _PSQL_VALUE_OPTS)
    return True


def _names_psql_value_option(*, name: str) -> bool:
    """``--out`` and ``--outp`` are ``--output``: getopt_long takes any
    unambiguous prefix. Any prefix of a value option counts, which can
    only skip one word too many and so read stdin more often."""
    return len(name) > len(_END_OF_OPTIONS) and any(
        option.startswith(name) for option in _PSQL_LONG_VALUE_OPTIONS
    )


def _check_wrapped_psql_stdin(
    *,
    segments: tuple[CommandSegment, ...],
    index: int,
    command: str,
) -> HookResult | None:
    """Judge the SQL a wrapped psql visibly reads on stdin as ``-c`` is
    judged (GH-2010): its here-string or heredoc, and what an ``echo`` or
    ``printf`` producer prints or a producer's own heredoc holds. A file
    (``< dump.sql``, ``cat dump.sql |``) stays unread, as #2043 pins
    restoring a dump into a container as allowed."""
    segment = segments[index]
    parts = list(segment.argv)
    if not any(_is_psql_binary(token) for token in parts):
        return None
    if not _psql_reads_stdin(args=_psql_args(parts)):
        return None
    texts = list(inline_stdin_texts(segment=segment))
    for position in stdin_producers(segments=segments, index=index, command=command):
        producer = segments[position]
        texts.extend(inline_stdin_texts(segment=producer))
        printed = _printed_sql(argv=list(producer.argv))
        if printed is None:
            return HookResult(message=WRAPPED_STDIN_UNREAD_MSG)
        texts.extend(printed)
    return _wrapped_sql_verdict(statements=texts)


def _printed_sql(*, argv: list[str]) -> list[str] | None:
    """What an ``echo`` or ``printf`` producer prints, read both as written
    and with its escapes decoded and ``printf``'s operands filled in:
    ``printf 'SELECT 1\\x3b DR\\x4fP …'`` and ``printf 'DR%bP' '\\x4f'``
    hide a second statement only until they are decoded (GH-2010). The
    producer is found past wrappers, ``builtin`` and assignments. ``None``
    when printf repeats its format too often to read."""
    words = _printer_words(argv=argv)
    if words is None:
        return None
    name = Path(words[0]).name if words else ""
    if name not in _TEXT_PRINTERS:
        return []
    operands = words[1:]
    while name == _ECHO and operands and _ECHO_OPTION_RE.fullmatch(operands[0]):
        operands = operands[1:]
    if name != _ECHO and operands[:1] == [_END_OF_OPTIONS]:
        operands = operands[1:]
    if not operands:
        return []
    if name == _ECHO:
        printed = " ".join(operands)
        return [printed, _decoded_printf_escapes(text=printed)]
    raw = _printf_output(operands=operands, decode=False)
    decoded = _printf_output(operands=operands, decode=True)
    if raw is None or decoded is None:
        return None
    return [raw, decoded]


def _printer_words(*, argv: list[str]) -> list[str] | None:
    """The producer's argv past wrappers and ``builtin``, stripped in turn
    until neither changes it: ``builtin command printf``, ``command
    builtin printf``, ``builtin exec printf``. ``None`` when it still
    changes after :data:`_MAX_PRINTER_ROUNDS` rounds, so its output
    is not read."""
    words = _without_unskipped_assignments(parts=argv)
    for _ in range(_MAX_PRINTER_ROUNDS):
        stripped = strip_command_wrappers(parts=words)
        while stripped and stripped[0] == _BUILTIN:
            stripped = stripped[1:]
        if len(stripped) == len(words):
            return words
        words = stripped
    return None


_BUILTIN = "builtin"
_END_OF_OPTIONS = "--"
# Rounds of stripping wrappers and `builtin` before the producer counts
# as unreadable.
_MAX_PRINTER_ROUNDS = 8
_PRINTF_ESCAPED_ARGUMENT = "b"
_PRINTF_CHARACTER = "c"
_PRINTF_STRINGS = frozenset({"s", _PRINTF_ESCAPED_ARGUMENT})
_PRINTF_FLAGS = frozenset("-+ #0'")
_PRINTF_LENGTHS = frozenset("hjlLtzqZ")
_PRINTF_DIGITS = frozenset("0123456789")
_PRINTF_STAR = "*"
_PRINTF_PERCENT = "%"
_PRINTF_PRECISION = "."
# Enough significant digits for any real precision; more read as no limit.
_MAX_PRECISION_DIGITS = 6
_PRINTF_TIME_DIRECTIVE = "%("
# printf reuses its format while operands remain. Past this many passes
# the output is not read, and the wrapped psql is refused.
_MAX_PRINTF_PASSES = 8


def _decoded_printf_escapes(*, text: str) -> str:
    return decoded_escapes(text=_LITERAL_BREAK_RE.sub("\n", text))


def _printf_output(*, operands: list[str], decode: bool) -> str | None:
    """``printf FORMAT ARGS…`` as printed: each directive takes the next
    operand (``*`` takes one more), ``%b`` decodes its escapes, and the
    format repeats while operands remain. ``None`` past
    :data:`_MAX_PRINTF_PASSES` passes, and for a ``%(fmt)T`` time
    directive, whose operand use this reader does not model."""
    format_text = _decoded_printf_escapes(text=operands[0]) if decode else operands[0]
    if _PRINTF_TIME_DIRECTIVE in format_text:
        return None
    remaining = deque(operands[1:])
    pieces: list[str] = []
    for _ in range(_MAX_PRINTF_PASSES):
        before = len(remaining)
        pieces.append(_printf_pass(format_text=format_text, remaining=remaining, decode=decode))
        if not remaining:
            return "".join(pieces)
        if len(remaining) == before:
            return "".join([*pieces, *(f" {word}" for word in remaining)])
    return None


def _printf_pass(*, format_text: str, remaining: deque[str], decode: bool) -> str:
    """One pass over the format, each character read once."""
    pieces: list[str] = []
    idx = 0
    size = len(format_text)
    while idx < size:
        char = format_text[idx]
        if char != _PRINTF_PERCENT:
            pieces.append(char)
            idx += 1
            continue
        idx, printed = _printf_directive(
            format_text=format_text, start=idx, remaining=remaining, decode=decode
        )
        pieces.append(printed)
    return "".join(pieces)


def _printf_directive(
    *,
    format_text: str,
    start: int,
    remaining: deque[str],
    decode: bool,
) -> tuple[int, str]:
    """Read one directive at ``start``: flags, width (``*`` takes an
    operand), precision, length modifiers and the conversion. Returns
    where it ends and what it prints; an unfinished one prints as is."""
    size = len(format_text)
    idx = start + 1
    if idx < size and format_text[idx] == _PRINTF_PERCENT:
        return idx + 1, _PRINTF_PERCENT
    while idx < size and format_text[idx] in _PRINTF_FLAGS:
        idx += 1
    idx, _ = _printf_number(format_text=format_text, idx=idx, remaining=remaining)
    precision: int | None = None
    if idx < size and format_text[idx] == _PRINTF_PRECISION:
        idx, precision = _printf_number(format_text=format_text, idx=idx + 1, remaining=remaining)
    while idx < size and format_text[idx] in _PRINTF_LENGTHS:
        idx += 1
    if idx >= size or not format_text[idx].isalpha():
        return idx, format_text[start:idx]
    conversion = format_text[idx]
    value = remaining.popleft() if remaining else ""
    if conversion == _PRINTF_ESCAPED_ARGUMENT and decode:
        value = _decoded_printf_escapes(text=value)
    if conversion == _PRINTF_CHARACTER:
        value = value[:1]
    if conversion in _PRINTF_STRINGS and precision is not None:
        value = value[:precision]
    return idx + 1, value


def _printf_number(
    *,
    format_text: str,
    idx: int,
    remaining: deque[str],
) -> tuple[int, int | None]:
    """A width or precision: ``*`` takes the next operand, else digits."""
    size = len(format_text)
    if idx < size and format_text[idx] == _PRINTF_STAR:
        taken = remaining.popleft() if remaining else ""
        return idx + 1, _bounded_number(digits=taken)
    begin = idx
    while idx < size and format_text[idx] in _PRINTF_DIGITS:
        idx += 1
    return idx, _bounded_number(digits=format_text[begin:idx])


def _bounded_number(*, digits: str) -> int | None:
    """``digits`` as a number, leading zeros dropped (``0000099`` is 99).
    ``None`` (no limit) for anything else or past
    :data:`_MAX_PRECISION_DIGITS` significant digits, so a precision can
    only cut less of the operand than printf does, never more."""
    if not (digits.isascii() and digits.isdigit()):
        return None
    significant = digits.lstrip("0")
    if len(significant) > _MAX_PRECISION_DIGITS:
        return None
    return int(significant or "0")


def _wrapped_sql_verdict(*, statements: list[str]) -> HookResult | None:
    for sql in statements:
        result = _validate_sql(sql)
        if isinstance(result, ErrorResult):
            return HookResult(
                message=(f"BLOCKED by db safety hook: {result.error}\n\n{WRAPPED_WRITE_HINT}")
            )
    return None


def _check_wrapped_psql_writes(*, parts: list[str]) -> HookResult | None:
    """Apply the read-only contract to psql running behind an exempt wrapper."""
    args = _psql_args(parts)
    if not args:
        return None
    statements, reads_file = _scan_psql_options(args)
    if reads_file:
        return HookResult(message=WRAPPED_SCRIPT_MSG)
    return _wrapped_sql_verdict(statements=statements)


def _is_db_sh(token: str) -> bool:
    return token.endswith("db.sh") or token.endswith("/db.sh")


def _split_pipe_segments(command: str) -> list[str]:
    segments: list[str] = []
    current_start = 0
    in_single = False
    in_double = False
    escape = False
    for i, ch in enumerate(command):
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if ch == "|" and not in_single and not in_double:
            segments.append(command[current_start:i])
            current_start = i + 1
    segments.append(command[current_start:])
    return segments


def _extract_sql_from_command(command: str) -> str | None:
    first_cmd = _split_pipe_segments(command)[0].strip()

    try:
        parts = shlex.split(first_cmd)
    except ValueError:
        return None

    if not parts:
        return None

    if not _is_db_sh(parts[0]):
        return None

    if "--list" in parts or "-l" in parts:
        return None
    if "-f" in parts or "--file" in parts:
        flag_idx = next(
            (i for i, p in enumerate(parts) if p in ("-f", "--file")),
            None,
        )
        if flag_idx is not None and flag_idx + 1 < len(parts):
            sql_file = parts[flag_idx + 1]
            try:
                with open(sql_file) as fh:
                    return fh.read()
            except OSError:
                return None
        return None
    remaining = parts[1:]
    if len(remaining) >= 2:
        return remaining[1]
    return None


def _bq_flag_name(token: str) -> str:
    """``token``'s flag name in ``--long`` form.

    bq parses flags with absl, which accepts a long flag behind one dash
    (``-destination_table=t``) as readily as two, so lookups against the
    ``--`` spelling alone are an evasion.
    """
    name = token.partition("=")[0]
    if name.startswith("-") and not name.startswith("--") and len(name) > 2:
        return f"-{name}"
    return name


_VALUE = "value"
_BOOLEAN = "boolean"


def _bq_flag_kind(
    *,
    flag: str,
    values: frozenset[str],
    booleans: frozenset[str],
) -> str | None:
    """Whether ``flag`` takes a value, is a boolean, or is unknown (``None``).

    absl spells a false boolean ``--noX``, so ``--no`` only marks a
    boolean when ``X`` is one.
    """
    if flag in values:
        return _VALUE
    if flag in booleans or (flag.startswith("--no") and f"--{flag[4:]}" in booleans):
        return _BOOLEAN
    return None


def _unknown_bq_flag(*, flag: str) -> str:
    return f"{flag} is not a known bq flag, so the words after it cannot be read."


def _check_bq_query(*, args: list[str]) -> HookResult | None:
    """Judge ``bq query``'s own arguments.

    ``args`` come from a :class:`CommandSegment`, whose argv carries no
    redirect words (GH-1798), so ``bq query < q.sql`` reaches here with no
    SQL at all and is refused as a stdin read.
    """
    if [_bq_flag_name(token) for token in args] == ["--help"]:
        return None
    sql_tokens: list[str] = []
    remaining = iter(args)
    for token in remaining:
        if token == "--":
            sql_tokens.extend(remaining)
            break
        if not token.startswith("-") or token == "-":
            sql_tokens.append(token)
            continue
        flag = _bq_flag_name(token)
        if flag in _BQ_WRITE_FLAGS:
            return HookResult(message=_bq_write_message(detail=f"{flag} writes a table."))
        kind = _bq_flag_kind(
            flag=flag, values=_BQ_QUERY_VALUE_FLAGS, booleans=_BQ_QUERY_BOOLEAN_FLAGS
        )
        if kind is None:
            return HookResult(message=_bq_write_message(detail=_unknown_bq_flag(flag=flag)))
        if kind == _VALUE and "=" not in token:
            next(remaining, None)

    if not sql_tokens:
        return HookResult(message=BQ_STDIN_MSG)

    result = validate_bigquery_sql(" ".join(sql_tokens))
    if isinstance(result, ErrorResult):
        return HookResult(message=_bq_write_message(detail=result.error))
    return None


@dataclass(frozen=True)
class _BqCall:
    verb: str | None
    operands: tuple[str, ...]
    unsure_flag: str | None


def _bq_call(*, args: list[str]) -> _BqCall:
    """The verb of ``bq <args>``, past its global flags.

    A spaced flag the hook does not know may take the next word as its
    value, so the verb cannot be told and ``unsure_flag`` names it.
    """
    tokens = iter(args)
    for token in tokens:
        if token == "--":
            return _BqCall(verb=next(tokens, None), operands=tuple(tokens), unsure_flag=None)
        if not token.startswith("-") or token == "-":
            return _BqCall(verb=token, operands=tuple(tokens), unsure_flag=None)
        flag = _bq_flag_name(token)
        kind = _bq_flag_kind(
            flag=flag, values=_BQ_GLOBAL_VALUE_FLAGS, booleans=_BQ_GLOBAL_BOOLEAN_FLAGS
        )
        if kind is None:
            return _BqCall(verb=None, operands=(), unsure_flag=flag)
        if kind == _VALUE and "=" not in token:
            next(tokens, None)
    return _BqCall(verb=None, operands=(), unsure_flag=None)


def _bq_call_verdict(*, args: list[str]) -> HookResult | None:
    """Refuse a flag file, an unreadable verb or a verb that writes (GH-1633)."""
    if any(_bq_flag_name(token) in _BQ_FLAG_FILE_FLAGS for token in args):
        return HookResult(message=_bq_write_message(detail=BQ_FLAG_FILE_DETAIL))
    call = _bq_call(args=args)
    if call.unsure_flag:
        return HookResult(
            message=_bq_write_message(detail=_unknown_bq_flag(flag=call.unsure_flag))
        )
    if call.verb is not None and call.verb not in BQ_READ_ONLY_VERBS:
        return HookResult(
            message=_bq_write_message(
                detail=(
                    f"`bq {call.verb}` is not a read-only bq command. Allowed: "
                    + ", ".join(sorted(BQ_READ_ONLY_VERBS))
                    + "."
                )
            )
        )
    return None


@dataclass
class _BqNames:
    """What one command tells about the programs it may run as bq."""

    command: str
    names_bq: bool
    values: Values
    unresolved: Unresolved
    budget: NameExpansionBudget = field(default_factory=NameExpansionBudget)

    @classmethod
    def of(cls, *, command: str, names_bq: bool) -> _BqNames:
        stripped = without_shell_quoting(text=command)
        return cls(
            command=command,
            names_bq=names_bq,
            values=assigned_values(text=stripped),
            unresolved=Unresolved.of(command=command, names=_BQ_NAMES),
        )

    def may_run_bq(self, *, word: str) -> bool:
        """``bq`` itself; any computed name in a command that names bq; or a
        glob or expansion that spells bq (GH-2019)."""
        if Path(word).name == "bq":
            return True
        if self.names_bq and _COMPUTED_WORD_RE.search(word):
            return True
        return program_may_be(
            word=word,
            values=self.values,
            budget=self.budget,
            names=_BQ_NAMES,
            unresolved=self.unresolved,
        )


def _may_hide_bq(*, command: str) -> bool:
    """The cheap gate for a bq program set where no assignment spells it:
    ``for p in b; do ${p}q rm ds.t; done`` (GH-2010)."""
    return "$" in command and any(
        names_spelled_by(text=text, names=_BQ_NAMES)
        for text in _with_escapes_decoded(text=command)
    )


def _check_bq_segment(*, parts: list[str], names: _BqNames) -> HookResult | None:
    """Judge one segment whose program may be bq."""
    for words in _program_readings(parts=parts):
        result = _check_bq_words(words=words, names=names)
        if result:
            return result
    return None


def _check_bq_words(*, words: list[str], names: _BqNames) -> HookResult | None:
    if not words or not names.may_run_bq(word=words[0]):
        return None
    if has_brace_list(word=words[0]) or names.unresolved.may_hide(word=words[0], names=_BQ_NAMES):
        # `{bq,rm,ds.t}` and `set -- bq rm ds.t; $@` carry the verb inside
        # the word, unread (GH-2010).
        return HookResult(message=_bq_write_message(detail=BQ_SHAPED_PROGRAM_DETAIL))
    result = _bq_call_verdict(args=words[1:])
    if result:
        return result
    call = _bq_call(args=words[1:])
    if call.verb == "help" and len(call.operands) <= 1:
        return None
    if "query" not in words[1:]:
        return None
    return _check_bq_query(args=words[words.index("query", 1) + 1 :])


def _assigns_a_computed_name(*, parts: list[str]) -> bool:
    """True when ``parts`` may set a variable whose name is computed, such
    as ``export ${v}RC=x``: no name check can read it (GH-1633)."""
    exporting = bool(parts) and Path(parts[0]).name in _EXPORTING_BUILTINS
    operands = parts[1:] if exporting else parts[:1]
    return any(
        "=" in word and _COMPUTED_WORD_RE.search(word.partition("=")[0]) for word in operands
    )


def _exports_a_computed_name(*, text: str) -> bool:
    """:func:`_assigns_a_computed_name` on raw text, since the lexer drops a
    backtick word from argv: ``typeset -x `echo BIGQUERY`RC=…`` (GH-1633)."""
    for piece in _SIMPLE_COMMAND_END_RE.split(text):
        words = piece.split()
        if not any(word.strip("'\"") in _EXPORTING_BUILTINS for word in words):
            continue
        if any(_COMPUTED_WORD_RE.search(word.partition("=")[0]) for word in words if "=" in word):
            return True
    return False


def _prints_bq(*, units: list[tuple[str, bool]]) -> bool:
    """True when a substitution's output may name bq as a program:
    ``$(echo bq) rm ds.t`` (GH-1633). A body that runs bq itself is judged
    as a call instead.

    The position regex is super-linear on wrapper runs (``ssh -o a -o a``),
    so a body past :data:`_MAX_FALLBACK_CHARS`, or bodies past
    :data:`_MAX_PRINTED_CHARS` in all, raise :class:`_TooComplexError`.
    """
    scanned = 0
    for unit, _ in units:
        for body in substitution_bodies(unit, include_backticks=True):
            scanned += len(body)
            if len(body) > _MAX_FALLBACK_CHARS or scanned > _MAX_PRINTED_CHARS:
                raise _TooComplexError("substitution too long to read for bq")
            if _BQ_POSITION_RE.search(body):
                continue
            if any(
                _BQ_WORD_RE.search(without_shell_quoting(text=text))
                for text in _with_escapes_decoded(text=body)
            ):
                return True
    return False


def _with_escapes_decoded(*, text: str) -> tuple[str, ...]:
    """``text``, and the text printf would print from it (GH-2019)."""
    return (text, decoded_escapes(text=text)) if "\\" in text else (text,)


def _names_bq(*, command: str) -> bool:
    """Whether ``command`` names bq: as a word, through printf escapes, or
    anywhere at all where an expansion or keystrokes can rebuild a name
    from part of a word (``x=abq; ${x:1}``) (GH-2019)."""
    if any(bq_starts_a_word(text=text) for text in _with_escapes_decoded(text=command)):
        return True
    loose = bool(_LOOSE_CONTEXT_RE.search(command)) or _KEYSTROKE_RUNNER_PROBE.found_in(
        command=command
    )
    return loose and _BQ_PROBE.found_in(command=command)


def _bq_letter_words(*, text: str, start: int) -> list[str] | None:
    """Words from ``start`` to the first command separator outside quotes.

    ``None`` when no separator or end of text falls within the window.
    """
    words: list[str] = []
    current: list[str] = []
    quote = ""
    for index in range(start, len(text)):
        if index - start >= _BQ_LETTERS_WINDOW:
            return None
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
            else:
                current.append(char)
            continue
        if char in "'\"":
            quote = char
            continue
        if char in _BQ_LETTERS_ENDS:
            break
        if char.isspace():
            if current:
                words.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        words.append("".join(current))
    return words


def _bq_letters_verdict(*, text: str, pattern: re.Pattern[str]) -> HookResult | None:
    """Judge each ``bq`` call in ``text`` by its words, for text the lexer
    cannot split or whose output runs as a command (GH-1633).

    Only a readable read-only verb other than ``query`` passes: SQL read
    from letters cannot be trusted.
    """
    return _bq_calls_verdict(text=text, ends=(match.end() for match in pattern.finditer(text)))


def _bq_calls_verdict(*, text: str, ends: Iterable[int]) -> HookResult | None:
    """Judge the ``bq`` call whose name ends at each of ``ends``."""
    for count, end in enumerate(ends):
        words = _bq_letter_words(text=text, start=end)
        if count >= _BQ_LETTERS_MAX_CALLS or words is None:
            return HookResult(message=TOO_COMPLEX_MSG)
        result = _bq_call_verdict(args=words)
        if result:
            return result
        verb = _bq_call(args=words).verb
        if verb is None:
            return HookResult(message=_bq_write_message(detail=BQ_NO_VERB_DETAIL))
        if verb == "query":
            return HookResult(message=_bq_write_message(detail=BQ_UNTOKENIZABLE_DETAIL))
    return None


def _walked_units(*, command: str) -> list[tuple[str, bool]]:
    """Every unit ``command`` runs, with whether its output runs too.

    Joins the shared walk with DX004's own, which also reads shell ``-c``
    strings, heredocs and git's exec forms (GH-2005).
    """
    walked = [command]
    if _BUILTIN_WORD_RE.search(command):
        # `builtin eval '…'` and `builtin $p` run what follows (GH-2019).
        walked.append(_BUILTIN_WORD_RE.sub("", command))
    units: dict[tuple[str, bool], None] = {}
    for text in walked:
        units.update(dict.fromkeys((unit, False) for unit in command_units(command=text)))
        units.update(
            dict.fromkeys(
                (unit.text, unit.opaque)
                for unit in _psql_units(command=text, budget=_WalkBudget())
            )
        )
    return list(units)


_BQ_PROBE = ProgramProbe.for_program(program="bq")
_BQ_POSITION_RE = command_position_re(program="bq")
_COMPUTED_POSITION_RE = command_position_re(program=r"[$`]", word_end=False)

# Fail-closed fallback for a unit the segmenter cannot tokenize: a `bq`
# call in command position that names the `query` subcommand.
_BQ_QUERY_POSITION_RE = re.compile(command_position_re(program="bq").pattern + r"[^\n]*\bquery\b")
BQ_UNTOKENIZABLE_DETAIL = (
    "`bq query` could not be tokenized, so its flags cannot be checked for a write."
)


def _unreadable_bq_unit_verdict(*, unit: str) -> HookResult | None:
    """Judge a unit the lexer cannot split, in a command that names bq.

    A computed program there (``p=bq; $p rm ds.t; echo '``) cannot be
    read, so it is refused like ``bq … query`` (GH-2019).
    """
    result = _bq_letters_verdict(text=unit, pattern=_BQ_POSITION_RE)
    if result:
        return result
    if _BQ_QUERY_POSITION_RE.search(unit):
        return HookResult(message=_bq_write_message(detail=BQ_UNTOKENIZABLE_DETAIL))
    # Keyword and runner positions the regex does not reach (GH-2010 H-E).
    calls = fallback_calls(text=unit, names=_BQ_NAMES, computed=True)
    result = _bq_calls_verdict(text=unit, ends=(call.end for call in calls if call.name != "$"))
    if result:
        return result
    if (
        _COMPUTED_POSITION_RE.search(unit)
        or any(call.name == "$" for call in calls)
        or any(call.name == SHAPED_CALL for _, call in _fallback_hits(text=unit, names=_BQ_NAMES))
        or shaped_word_in(command=unit, names=_BQ_NAMES)
    ):
        return HookResult(message=_bq_write_message(detail=BQ_SHAPED_PROGRAM_DETAIL))
    return None


# Postgres client binaries that write a cluster without any SQL keyword
# reaching this validator (GH-1732). Each is the CLI twin of a statement
# the denylist already blocks: DROP/CREATE DATABASE, DROP/CREATE ROLE,
# VACUUM, REINDEX, CLUSTER.
# pgbench runs update transactions by default and rebuilds its tables
# with -i, so it writes too.
_PG_WRITE_BINARIES = frozenset(
    {
        "dropdb",
        "createdb",
        "dropuser",
        "createuser",
        "vacuumdb",
        "reindexdb",
        "clusterdb",
        "pgbench",
    }
)
_PG_RESTORE = "pg_restore"
_PG_BINARIES = _PG_WRITE_BINARIES | {_PG_RESTORE}
# What a launcher's later word may start (GH-2010), read by `_launched`.
_LAUNCH_TARGETS = _PSQL_NAMES | _BQ_NAMES | _PG_BINARIES
_PG_BINARY_PROBE = ProgramProbe.for_program(program="|".join(sorted(_PG_BINARIES)))

# Fail-closed fallback when a unit cannot be tokenized: a write binary in
# command position, optionally behind env assignments, wrappers or a path.
_PG_COMMAND_POSITION_RE = command_position_re(program="|".join(sorted(_PG_WRITE_BINARIES)))

# `command -v NAME` looks a binary up; it does not run it.
_COMMAND_PROBE_FLAGS = frozenset({"-v", "-V"})

# pg_restore short options that consume a value. A bundle ends at the
# first one, so `-cd app` reaches `d` while `-fd` is `-f` with value `d`.
_PG_RESTORE_VALUE_LETTERS = frozenset("dfFIjLnNPStTUhp")

PG_WRITE_BINARY_MSG = (
    "BLOCKED by db safety hook: `{binary}` writes to a Postgres cluster "
    "(GH-1732).\n"
    "Database writes are NEVER permitted, whether spelled as SQL or as a "
    "client binary. Print the command for the user to run manually."
)


STDIN_LETTERS_MSG = (
    "BLOCKED by db safety hook: text piped into a shell or runner holds every "
    "letter of `{binary}`, so it may run `{binary}` (GH-2010).\n"
    "Database writes are NEVER permitted, whether spelled as SQL or as a "
    "client binary. Print the command for the user to run manually."
)
TYPED_LETTERS_MSG = (
    "BLOCKED by db safety hook: keys typed into tmux or screen hold every "
    "letter of `{binary}`, and their order across calls or targets is "
    "unknown, so they may run `{binary}` (GH-2010).\n"
    "Database writes are NEVER permitted, whether spelled as SQL or as a "
    "client binary. Print the command for the user to run manually."
)
# What a stdin payload may spell from its letters (GH-2010), as
# `_spells_psql` does for psql: `printf 'dro%sdb x\n' p | bash`. pg_restore
# writes only with `-d`, so that option's letters count too.
_PG_LETTER_TARGETS = (
    *((name, frozenset(name)) for name in sorted(_PG_WRITE_BINARIES)),
    (_PG_RESTORE, frozenset(f"{_PG_RESTORE}-d")),
)
_BQ_LETTERS = frozenset("bq")
_TARGET_LETTER_SETS = (
    _PSQL_LETTERS,
    _BQ_LETTERS,
    *(letters for _, letters in _PG_LETTER_TARGETS),
)


def _may_feed_target_letters(*, command: str) -> bool:
    letters = set(command)
    return any(needed <= letters for needed in _TARGET_LETTER_SETS) and _may_feed_stdin(
        command=command
    )


def _stdin_letters_verdict(*, command: str) -> HookResult | None:
    """Refuse a stdin payload whose letters may spell a Postgres write
    binary or bq: ``printf 'dro%sdb x\\n' p | ssh h``, ``echo bdpord | rev
    | bash`` (GH-2010). psql is judged the same way by the walk."""
    if not _may_feed_target_letters(command=command):
        return None
    budget = _StdinBudget()
    for unit, _ in _walked_units(command=command):
        try:
            segments = command_segments(command=unit)
        except UntokenizableCommandError:
            continue
        for text, opaque in _stdin_payloads(unit=unit, segments=segments, budget=budget):
            result = _letters_target_verdict(text=text) if opaque else None
            if result:
                return result
    return None


def _letters_target_verdict(*, text: str) -> HookResult | None:
    letters = set(text)
    for name, needed in _PG_LETTER_TARGETS:
        if needed <= letters:
            return HookResult(message=STDIN_LETTERS_MSG.format(binary=name))
    if _BQ_LETTERS <= letters:
        return HookResult(message=_bq_write_message(detail=BQ_STDIN_LETTERS_DETAIL))
    return None


def _typed_letters_verdict(*, streams: Iterable[NestedCommand]) -> HookResult | None:
    """Refuse an opaque typed line whose letters may spell a Postgres write
    binary, as ``_spells_psql`` does for psql: pieces from several units
    or targets cannot be put back in order (GH-2010)."""
    for stream in streams:
        if not stream.opaque:
            continue
        letters = set(stream.command)
        for name, needed in _PG_LETTER_TARGETS:
            if needed <= letters:
                return HookResult(message=TYPED_LETTERS_MSG.format(binary=name))
    return None


def _pg_restore_targets_database(args: list[str]) -> bool:
    """True when ``pg_restore`` restores into a database, not to a file.

    Without ``-d``/``--dbname`` it only prints a script (or a listing),
    which is a read; ``--clean`` alone just adds DROP lines to that text.
    """
    for arg in args:
        if arg.startswith("--"):
            # getopt_long accepts any unambiguous prefix (`--db=app`).
            # `--d` alone is ambiguous with --data-only and is rejected by
            # pg_restore itself, so two letters are the shortest prefix.
            name = arg[2:].partition("=")[0]
            if len(name) >= 2 and "dbname".startswith(name):
                return True
            continue
        if not arg.startswith("-"):
            continue
        for letter in arg[1:]:
            if letter == "d":
                return True
            if letter in _PG_RESTORE_VALUE_LETTERS:
                break
    return False


def _is_command_probe(*, parts: list[str]) -> bool:
    head = [token for token in parts if not ANY_CASE_ENV_VAR_RE.match(token)][:2]
    return len(head) == 2 and head[0] == "command" and head[1] in _COMMAND_PROBE_FLAGS


def _pg_write_binary(parts: list[str]) -> str | None:
    """The Postgres binary ``parts`` runs to write a cluster, else ``None``.

    Env assignments, process wrappers and runners (``sudo``, ``xargs``)
    are stripped first (GH-1732, GH-1774). Runners that take the command
    as an argument (``ssh``, ``su -c``, ``docker exec`` …) hand it over
    as its own unit through ``command_units``.
    """
    if _is_command_probe(parts=parts):
        return None
    for words in _program_readings(parts=parts):
        if not words:
            continue
        binary = Path(words[0]).name
        if binary in _PG_WRITE_BINARIES:
            return binary
        if binary == _PG_RESTORE and _pg_restore_targets_database(words[1:]):
            return binary
    return None


def _pg_fallback_writes(*, text: str) -> Iterator[str]:
    """Write binaries an untokenizable ``text`` runs at a keyword or runner
    position (GH-2010 H-E). pg_restore counts with ``-d``, or when its words
    run past what the scan copies."""
    for name, call in _fallback_hits(text=text, names=_PG_BINARIES):
        if name != _PG_RESTORE or call.truncated:
            yield name
        elif _pg_restore_targets_database([arg.strip("'\"") for arg in call.args]):
            yield name


def _pg_write_binaries_in(*, unit: str, budget: _WalkBudget) -> Iterator[str]:
    """Every Postgres write binary ``unit`` runs.

    A unit that cannot be tokenized fails closed on a command-position
    match rather than being skipped. An assigned value already judged is
    not expanded again (GH-2005), so `A=b=b=…` stays linear.
    """
    seen: set[str] = set()
    pending: list[tuple[str, int]] = [(unit, 0)]
    while pending:
        text, depth = pending.pop()
        if text in seen:
            continue
        seen.add(text)
        budget.charge(text=text, depth=depth)
        try:
            segments = command_segments(command=text)
        except UntokenizableCommandError:
            _cap_fallback(text=text)
            match = _PG_COMMAND_POSITION_RE.search(text)
            if match:
                # The match may open on the quote of a runner's command string.
                yield Path(match.group(0).split()[-1].lstrip("'\"")).name
            yield from _pg_fallback_writes(text=text)
            continue
        for segment in segments:
            parts = list(segment.argv)
            binary = _pg_write_binary(parts)
            if binary:
                yield binary
            # `GIT_PAGER='dropdb prod' git -p log` runs the assigned value.
            pending.extend((value, depth + 1) for value in _assigned_programs(parts=parts))
            # `git rebase --exe 'dropdb prod'` runs the option's value (GH-2010).
            pending.extend(
                (command, depth + 1)
                for command in git_exec_commands(parts=strip_command_wrappers(parts=parts))
            )


# psql and every Postgres binary that may write, judged when a program
# name is computed rather than spelled (GH-2010).
_COMPUTED_TARGETS = frozenset({"psql"}) | _PG_BINARIES
_COMPUTED_HINT_RE = re.compile(r"[$`?*\[{]")
# A substitution masked out of a unit before it is lexed, so the program
# word keeps its place and its literal text: `$(echo ps)ql` → `\x010\x01ql`.
_MASK = "\x01"
_MASKED_RE = re.compile(rf"{_MASK}(\d+){_MASK}")

COMPUTED_PROGRAM_MSG = (
    "BLOCKED by db safety hook: a program name here is computed (a "
    "substitution, glob, brace list or variable) and may run `{binary}`, "
    "so what it runs cannot be checked (GH-2010).\n"
    f"Spell the program out, or use {DB_SH_PATH} for read-only queries."
)


def _may_compute_a_target(*, command: str) -> bool:
    """The cheap gate: a computed word, and a target's letters somewhere."""
    return bool(_COMPUTED_HINT_RE.search(command)) and any(
        names_spelled_by(text=text, names=_COMPUTED_TARGETS)
        for text in _with_escapes_decoded(text=command)
    )


@dataclass(frozen=True)
class _MaskedUnit:
    text: str
    bodies: tuple[str, ...]

    @classmethod
    def of(cls, *, unit: str) -> _MaskedUnit:
        """Raises :class:`_TooComplexError` when ``unit`` spells the mask
        itself: a forged mask could name one body thousands of times."""
        if _MASK in unit:
            raise _TooComplexError("the command holds the substitution mask")
        spans = substitution_spans(unit, include_backticks=True)
        pieces: list[str] = []
        bodies: list[str] = []
        cursor = 0
        for span in spans:
            pieces.append(unit[cursor : span.start])
            pieces.append(f"{_MASK}{len(bodies)}{_MASK}")
            bodies.append(unit[span.start + span.opener : span.end - 1])
            cursor = span.end
        pieces.append(unit[cursor:])
        return cls(text="".join(pieces), bodies=tuple(bodies))

    def spelled(self, *, word: str) -> str:
        """``word`` with each masked substitution put back as its body.

        Raises :class:`_TooComplexError` past :data:`_MAX_PRINTED_CHARS`.
        """
        size = len(word) + sum(len(self.bodies[int(index)]) for index in _MASKED_RE.findall(word))
        if size > _MAX_PRINTED_CHARS:
            raise _TooComplexError("a computed program name too long to read")
        return _MASKED_RE.sub(lambda match: f" {self.bodies[int(match.group(1))]} ", word)


@dataclass
class _ComputedNames:
    """What one command assigns, for reading the names it computes."""

    values: Values
    unresolved: Unresolved = field(default_factory=Unresolved)
    budget: NameExpansionBudget = field(default_factory=NameExpansionBudget)
    spelled_chars: int = 0

    @classmethod
    def of(cls, *, command: str) -> _ComputedNames:
        stripped = without_shell_quoting(text=command)
        return cls(
            values=assigned_values(text=stripped),
            unresolved=Unresolved.of(command=command, names=_COMPUTED_TARGETS),
        )

    def target_run(self, *, words: list[str], unit: _MaskedUnit) -> str | None:
        """The target ``words`` may run when its program is computed.

        A substitution in the name is judged by its body and the literal
        text around it, since its output cannot be read. pg_restore writes
        only with ``-d``, so it counts only then.
        """
        if not words:
            return None
        program, args = words[0], words[1:]
        tail = program.rpartition(_MASK)[2]
        if _MASK in program and "/" in tail:
            # `$(git rev-parse --show-toplevel)/bin/x` names only a directory
            # by substitution; the program is the literal name after it.
            found = self._expanded_targets(program=tail.rpartition("/")[2])
        elif _MASK in program:
            found = names_spelled_by(
                text=self._spelled(word=program, unit=unit), names=_COMPUTED_TARGETS
            ) | self.unresolved.hidden_names(word=program, names=_COMPUTED_TARGETS)
        elif _COMPUTED_HINT_RE.search(program):
            found = self._expanded_targets(program=program)
        else:
            # A literal name is the direct checks' to judge, wrapper
            # exemptions included.
            return None
        # A brace list carries pg_restore's options inside the word.
        if (
            _PG_RESTORE in found
            and not has_brace_list(word=program)
            and not _pg_restore_targets_database(args)
        ):
            found -= {_PG_RESTORE}
        return min(found, default=None)

    def _spelled(self, *, word: str, unit: _MaskedUnit) -> str:
        """:meth:`_MaskedUnit.spelled`, charged to one budget for the whole
        command: past :data:`_MAX_LEXED_CHARS` it raises."""
        text = unit.spelled(word=word)
        self.spelled_chars += len(text)
        if self.spelled_chars > _MAX_LEXED_CHARS:
            raise _TooComplexError("computed program names too long to read")
        return text

    def _expanded_targets(self, *, program: str) -> frozenset[str]:
        """Which targets ``program`` may glob or expand to; most words are
        ruled out by one pass over every target."""
        if not self._may_be(program=program, names=_COMPUTED_TARGETS):
            return frozenset()
        return frozenset(
            name
            for name in _COMPUTED_TARGETS
            if self._may_be(program=program, names=frozenset({name}))
        )

    def _may_be(self, *, program: str, names: frozenset[str]) -> bool:
        return program_may_be(
            word=program,
            values=self.values,
            budget=self.budget,
            names=names,
            unresolved=self.unresolved,
        )


def _computed_target_in(*, unit: str, names: _ComputedNames) -> str | None:
    """The target a computed program name in ``unit`` may run."""
    masked = _MaskedUnit.of(unit=unit)
    try:
        segments = command_segments(command=masked.text)
    except UntokenizableCommandError:
        _cap_fallback(text=unit)
        # `p=$'\x70sql'; then $p` spells psql only once its escapes decode.
        spelled = names_spelled_by(text=unit + decoded_escapes(text=unit), names=_COMPUTED_TARGETS)
        if spelled and (
            _COMPUTED_POSITION_RE.search(unit)
            or fallback_calls(text=unit, names=frozenset(), computed=True)
        ):
            return min(spelled)
        # `p$()sql`, `$'\x70sql'`, `{dropdb,x}` at a keyword or runner slot.
        hit = next(
            (
                name
                for name, call in _fallback_hits(text=unit, names=_COMPUTED_TARGETS)
                if call.name == SHAPED_CALL
            ),
            None,
        )
        if hit:
            return hit
        shaped = (
            name
            for name in sorted(_COMPUTED_TARGETS)
            if shaped_word_in(command=unit, names=frozenset({name}))
        )
        return next(shaped, None)
    for segment in segments:
        parts = list(segment.argv)
        slots = [
            *_program_readings(parts=parts),
            *(split_tokens(command=value) for value in _assigned_programs(parts=parts)),
        ]
        for words in slots:
            target = names.target_run(words=words, unit=masked)
            if target:
                return target
    return None


def _computed_target(*, command: str) -> str | None:
    """The target any unit of ``command`` may run through a computed name."""
    names = _ComputedNames.of(command=command)
    for unit, _ in _walked_units(command=command):
        target = _computed_target_in(unit=unit, names=names)
        if target:
            return target
    return None


class _WordRule(Protocol):
    def __call__(self, *, command: str) -> bool: ...


def _direct_psql_verdict(*, command: str, word_rule: _WordRule) -> HookResult | None:
    """The command-position walk, with ``word_rule`` judging each unit too.

    Production passes :func:`_psql_word_anywhere`; the corpus comparison
    (GH-2005) passes a rule that never fires, to see the walk on its own.
    A command past an expansion cap is blocked, never allowed.
    """
    try:
        return _walk_verdict(command=command, word_rule=word_rule, budget=_WalkBudget())
    except _TooComplexError:
        return HookResult(message=TOO_COMPLEX_MSG)


def _walk_verdict(*, command: str, word_rule: _WordRule, budget: _WalkBudget) -> HookResult | None:
    if not (
        _PSQL_PROBE.found_in(command=command)
        or _KEYSTROKE_RUNNER_PROBE.found_in(command=command)
        or _SUBSTITUTED_VALUE_RE.search(command)
        or _runs_substitution(command=command)
        or _may_feed_psql_letters(command=command)
    ):
        return None
    segmented: dict[str, list[tuple[str, ...]]] = {}
    for unit in _psql_units(command=command, budget=budget):
        if unit.segments is not None:
            segmented.setdefault(unit.text, [segment.argv for segment in unit.segments])
        if _spells_psql(unit=unit) or (unit.text != command and word_rule(command=unit.text)):
            return HookResult(message=DIRECT_PSQL_MSG)
        if unit.segments is None:
            _cap_fallback(text=unit.text)
            if _PSQL_COMMAND_POSITION_RE.search(unit.text) or any(
                _fallback_hits(text=unit.text, names=_PSQL_NAMES)
            ):
                return HookResult(message=DIRECT_PSQL_MSG)
            if _hides_a_program(text=unit.text):
                return HookResult(message=UNTOKENIZABLE_RUNNER_MSG)
            continue
        for index, segment in enumerate(unit.segments):
            parts = list(segment.argv)
            if _is_exempt_psql_wrapper(parts):
                wrapped = _check_wrapped_psql_writes(parts=parts) or _check_wrapped_psql_stdin(
                    segments=unit.segments, index=index, command=unit.text
                )
                if wrapped:
                    return wrapped
                continue
            if _runs_psql(parts):
                return HookResult(message=DIRECT_PSQL_MSG)
    # Keystrokes typed from several units (`tmux send-keys ps; eval
    # "tmux send-keys ql Enter"`) are replayed across them (GH-2001).
    for stream in typed_streams(units=list(segmented.values()), screen_budget=budget.screen):
        stream_unit = _PsqlUnit(text=stream.command, segments=None, opaque=stream.opaque)
        if _spells_psql(unit=stream_unit):
            return HookResult(message=DIRECT_PSQL_MSG)
        result = _walk_verdict(command=stream.command, word_rule=word_rule, budget=budget)
        if result:
            return result
    if word_rule(command=command):
        return HookResult(message=DIRECT_PSQL_MSG)
    return None


def _unit_segments(*, units: Iterable[str]) -> list[tuple[CommandSegment, ...]]:
    segmented: list[tuple[CommandSegment, ...]] = []
    for unit in units:
        try:
            segmented.append(command_segments(command=unit))
        except UntokenizableCommandError:
            continue
    return segmented


@dataclass
class SqlSafetyValidator(ValidatorBase):
    name: ClassVar[str] = "sql-safety"
    rule_id: ClassVar[str] = "DX004"
    profile: ClassVar[ProfileTier] = ProfileTier.MINIMAL

    def should_run(self, inp: HookInput) -> bool:
        cmd = inp.command
        return (
            "db.sh" in cmd
            or "psql" in cmd
            or _PSQL_PROBE.found_in(command=cmd)
            or "psycopg2" in cmd
            or "postgres://" in cmd
            or "postgresql://" in cmd
            or _names_bq(command=cmd)
            or shaped_word_in(command=cmd, names=_BQ_NAMES)
            or _may_hide_bq(command=cmd)
            or _PG_BINARY_PROBE.found_in(command=cmd)
            or _may_compute_a_target(command=cmd)
            or _KEYSTROKE_RUNNER_PROBE.found_in(command=cmd)
            or bool(_SUBSTITUTED_VALUE_RE.search(cmd))
            or _runs_substitution(command=cmd)
            or _may_feed_target_letters(command=cmd)
        )

    def validate(self, inp: HookInput) -> HookResult | None:
        try:
            return self._validate(command=inp.command)
        except _TooComplexError:
            return HookResult(message=TOO_COMPLEX_MSG)

    def _validate(self, *, command: str) -> HookResult | None:
        result = self._check_direct_connection(command=command)
        if result:
            return result

        result = self._check_pg_write_binaries(command=command)
        if result:
            return result

        result = self._check_script_content(command=command)
        if result:
            return result

        result = self._check_direct_psql(command=command)
        if result:
            return result

        result = self._check_bq(command=command)
        if result:
            return result

        result = self._check_computed_programs(command=command)
        if result:
            return result

        result = _stdin_letters_verdict(command=command)
        if result:
            return result

        return self._check_sql_content(command=command)

    def _check_pg_write_binaries(self, *, command: str) -> HookResult | None:
        # should_run also admits psql/bq/db.sh commands; only one naming a
        # Postgres binary pays for the substitution scan and the lexer.
        if not (
            _PG_BINARY_PROBE.found_in(command=command)
            or _KEYSTROKE_RUNNER_PROBE.found_in(command=command)
        ):
            return None
        units = command_units(command=command)
        # Keystrokes typed from several units (`eval 'tmux send-keys dr';
        # tmux send-keys opdb …`) are replayed across them too (GH-2001).
        streams = typed_streams(
            units=[
                [segment.argv for segment in segments] for segments in _unit_segments(units=units)
            ]
        )
        result = _typed_letters_verdict(streams=streams)
        if result:
            return result
        budget = _WalkBudget()
        try:
            # DX004's own walk adds runners behind `FOO='a b'`, which the
            # shared one does not skip (GH-2010). Only a command that may
            # hold such an assignment pays for it. The streams above stay
            # on the shared units, since more typing units would skip the
            # reordered replays.
            # So does a payload on a runner's stdin: `echo dropdb x | bash`.
            walked = (
                tuple(unit for unit, _ in _walked_units(command=command))
                if _UNSKIPPED_ASSIGNMENT_HINT_RE.search(command)
                or _may_feed_stdin(command=command)
                else ()
            )
            binary = next(
                (
                    binary
                    for unit in dict.fromkeys(
                        (*units, *(stream.command for stream in streams), *walked)
                    )
                    for binary in _pg_write_binaries_in(unit=unit, budget=budget)
                ),
                None,
            )
        except _TooComplexError:
            return HookResult(message=TOO_COMPLEX_MSG)
        if binary is None:
            return None
        return HookResult(message=PG_WRITE_BINARY_MSG.format(binary=binary))

    def _check_computed_programs(self, *, command: str) -> HookResult | None:
        """Refuse a computed program name that may run psql or a Postgres
        write binary: ``$(echo ps)ql``, ``/usr/bin/p?ql``, ``{dropdb,x}``,
        ``p${u}sql`` (GH-2010). Only adds refusals to the checks above."""
        if not _may_compute_a_target(command=command):
            return None
        target = _computed_target(command=command)
        if target is None:
            return None
        return HookResult(message=COMPUTED_PROGRAM_MSG.format(binary=target))

    def _check_bq(self, *, command: str) -> HookResult | None:
        """Judge every ``bq query`` the command runs, chained or nested (GH-1773).

        A unit the segmenter cannot tokenize fails closed when it names
        ``bq … query`` in command position; skipping it was the evasion.
        """
        if _names_bq(command=command):
            return self._check_bq_calls(
                command=command, names=_BqNames.of(command=command, names_bq=True)
            )
        if shaped_word_in(command=command, names=_BQ_NAMES) or _may_hide_bq(command=command):
            return self._check_bq_shaped_programs(
                command=command, names=_BqNames.of(command=command, names_bq=False)
            )
        return None

    def _check_bq_calls(self, *, command: str, names: _BqNames) -> HookResult | None:
        stripped = without_shell_quoting(text=command)
        if _BQ_RC_NAME_RE.search(stripped) or _BQ_RC_TEXT_RE.search(stripped):
            return HookResult(message=_bq_write_message(detail=BQ_FLAG_FILE_DETAIL))
        try:
            units = _walked_units(command=command)
        except _TooComplexError:
            return HookResult(message=TOO_COMPLEX_MSG)
        if _exports_a_computed_name(text=command):
            return HookResult(message=_bq_write_message(detail=BQ_FLAG_FILE_DETAIL))
        if _prints_bq(units=units):
            return HookResult(message=_bq_write_message(detail=BQ_COMPUTED_PROGRAM_DETAIL))
        for unit, opaque in units:
            result = self._check_bq_unit(unit=unit, opaque=opaque, names=names)
            if result:
                return result
        return None

    def _check_bq_shaped_programs(self, *, command: str, names: _BqNames) -> HookResult | None:
        """Judge a program that globs or expands to bq where no word names
        it: ``/usr/bin/b? rm ds.t``, ``p=b; q=q; $p$q rm ds.t`` (GH-2019)."""
        try:
            units = _walked_units(command=command)
        except _TooComplexError:
            return HookResult(message=TOO_COMPLEX_MSG)
        for unit, _ in units:
            try:
                segments = command_segments(command=unit)
            except UntokenizableCommandError:
                _cap_fallback(text=unit)
                if shaped_word_in(command=unit, names=_BQ_NAMES) or any(
                    call.name == SHAPED_CALL
                    for _, call in _fallback_hits(text=unit, names=_BQ_NAMES)
                ):
                    return HookResult(message=_bq_write_message(detail=BQ_SHAPED_PROGRAM_DETAIL))
                continue
            for segment in segments:
                result = _check_bq_segment(parts=list(segment.argv), names=names)
                if result:
                    return result
        return None

    def _check_bq_unit(self, *, unit: str, opaque: bool, names: _BqNames) -> HookResult | None:
        # A unit can hold text the raw command only spells in escapes:
        # `bash -c $'HO\x4dE=x bq ls'` (GH-2019).
        stripped = without_shell_quoting(text=unit)
        if _BQ_RC_NAME_RE.search(stripped) or _BQ_RC_TEXT_RE.search(stripped):
            return HookResult(message=_bq_write_message(detail=BQ_FLAG_FILE_DETAIL))
        if opaque:
            for text in _with_escapes_decoded(text=unit):
                result = _bq_letters_verdict(text=text, pattern=_BQ_WORD_RE)
                if result:
                    return result
        try:
            segments = command_segments(command=unit)
        except UntokenizableCommandError:
            if len(unit) > _MAX_FALLBACK_CHARS:
                return HookResult(message=TOO_COMPLEX_MSG)
            return _unreadable_bq_unit_verdict(unit=unit)
        for segment in segments:
            parts = list(segment.argv)
            if _assigns_a_computed_name(parts=parts):
                return HookResult(message=_bq_write_message(detail=BQ_FLAG_FILE_DETAIL))
            result = _check_bq_segment(parts=parts, names=names)
            if result:
                return result
        return None

    def _check_direct_connection(self, *, command: str) -> HookResult | None:
        if "psycopg2" in command or (
            POSTGRES_CONN_RE.search(command) and not any(_is_db_sh(p) for p in command.split())
        ):
            return HookResult(message=DIRECT_CONN_MSG)
        return None

    def _check_script_content(self, *, command: str) -> HookResult | None:
        script_match = re.search(r"(?:uv run(?:\s+--script)?|python3?)\s+(\S+\.py)", command)
        if not script_match:
            return None
        script_path = script_match.group(1)
        try:
            with open(script_path) as fh:
                script_content = fh.read()
            if "psycopg2" in script_content or POSTGRES_CONN_RE.search(script_content):
                return HookResult(
                    message=(
                        f"BLOCKED: {script_path} contains direct database access "
                        "(psycopg2 or postgres:// URL).\n"
                        "Database writes are NEVER permitted. For read-only queries use "
                        f"{DB_SH_PATH}.\n"
                        "If database writes are needed, provide the SQL to the user "
                        "to run manually."
                    )
                )
        except OSError:
            pass
        return None

    def _check_direct_psql(self, *, command: str) -> HookResult | None:
        """Block psql in command position, past wrappers and runners (GH-1809).

        Two layers, each only adding blocks: the command-position walk
        sees psql that runners, substitutions and chains launch, and the
        word rule (:func:`_psql_word_anywhere`) still blocks any bare
        ``psql`` word outside a plain text-tool segment (``rg psql src``,
        ``echo psql``). An untokenizable unit fails closed on a
        command-position match.
        """
        return _direct_psql_verdict(command=command, word_rule=_psql_word_anywhere)

    def _check_sql_content(self, *, command: str) -> HookResult | None:
        sql = _extract_sql_from_command(command)
        if sql is None:
            return None

        result = _validate_sql(sql)
        if not isinstance(result, ErrorResult):
            return None

        return HookResult(
            message=(
                f"BLOCKED by db safety hook: {result.error}\n\n"
                "This query modifies data and cannot be run through the "
                "read-only tool. Print the SQL for the user to run manually."
            )
        )
