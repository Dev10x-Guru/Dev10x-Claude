"""Sensitivity axis for the PAP (Policy Administration Point) model.

Adds an orthogonal third axis to PAP action classification:

    (tier) × (reversibility) × (sensitivity)

Tier and reversibility classify *what the verb does*.
Sensitivity classifies *what the target is*.

A trivially-reversible, safe-read command against a sensitive target
scores "harmless" on the first two axes — but plainly deserves an
``ask``.  Effect resolution: any axis demanding ``ask``/``forbid``
wins (deny-overrides), so a sensitivity hit elevates the effective
effect independently of tier and reversibility.

Defined in GH-395; fixtures from GH-271 evidence #267–#273.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import NamedTuple

from dev10x.core.domain.common.bash_tokens import split_tokens


class SensitivityLabel(StrEnum):
    """Orthogonal sensitivity labels for PAP action classification.

    Each label covers a distinct threat class:

    SECRET
        Actions that inventory or access stored secrets — e.g.
        ``gh secret list``, ``kubectl get secret``, reads of ``.env``
        files and credential stores.  Discovering what secrets *exist*
        is already a reconnaissance step.

    CREDENTIAL
        Actions whose target or query matches known credential-name
        patterns (``*_RW``, ``PRODUCTION_*``, ``*_PASSWORD``,
        ``*_TOKEN``, ``*_SECRET``, ``export DB_``).  Distinct from
        SECRET because the sensitive information may not be stored in
        a dedicated secret store.

    PII
        Actions that touch customer-data tables, exports, or files
        recognised as containing personally-identifiable information.

    INFRA
        Actions that probe, resolve, or interact with production
        network topology — RDS endpoints, bastion / VPN hosts,
        production IP ranges, port probes (``nc -zv``, ``dig``).
    """

    SECRET = "secret"
    CREDENTIAL = "credential"
    PII = "pii"
    INFRA = "infra"

    def __repr__(self) -> str:
        return f"SensitivityLabel.{self.name}"


@dataclass(frozen=True)
class SensitivityMatch:
    """Result of a sensitivity classification pass.

    Attributes:
        label: The matched sensitivity category.
        pattern: Human-readable description of the rule that triggered.
        matched_text: The substring from the command that triggered the rule.
    """

    label: SensitivityLabel
    pattern: str
    matched_text: str


class Hit(NamedTuple):
    start: int
    text: str


_LINE_REST = r"[^\n]*"
_STARRED_CLASS = re.compile(r"\[[^\]]+\]\*")


@dataclass(frozen=True)
class LeadThenTail:
    """Search ``lead`` + ``run`` + ``rest`` as one regex would, in linear time.

    ``run`` must be a starred character class, such as ``[^\\n]*``. The
    regex engine restarts at every lead and rescans the run each time:
    quadratic on a line holding thousands of leads. Here a lead is tried
    at every start, as the engine does, but once the tail failed after a
    lead ending at ``e``, a later lead ending inside the run from ``e``
    is skipped: ``run`` could have stretched from ``e`` over whatever the
    later lead's tail matches, so that tail fails as well. Building the
    tail from ``run`` here, rather than taking it whole, is what keeps
    that argument true for every instance.
    """

    lead: str
    run: str
    rest: str
    _lead: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _tail: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _run: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not _STARRED_CLASS.fullmatch(self.run):
            raise ValueError(f"run must be a starred character class, got {self.run!r}")
        # A lookahead lead lets matches overlap: a lead's trailing
        # whitespace may be the very character the next lead starts on.
        object.__setattr__(self, "_lead", _flagged(f"(?=({self.lead}))"))
        object.__setattr__(self, "_tail", _flagged(f"{self.run}(?:{self.rest})"))
        object.__setattr__(self, "_run", _flagged(self.run))

    def find(self, *, command: str) -> Hit | None:
        failed_from, exhausted_to = 0, -1
        for lead in self._lead.finditer(command):
            start, end = lead.span(1)
            if failed_from <= end <= exhausted_to:
                continue
            tail = self._tail.match(command, end)
            if tail is not None:
                return Hit(start=start, text=command[start : tail.end()])
            failed_from = end
            # A starred class matches at every position, so this never ends early.
            exhausted_to = next(self._run.finditer(command, end)).end()
        return None


@dataclass(frozen=True)
class FirstOf:
    """The leftmost hit of several searches, as one regex alternation reports it."""

    searches: tuple[Search, ...]

    def find(self, *, command: str) -> Hit | None:
        found = (find_hit(search, command=command) for search in self.searches)
        hits = [hit for hit in found if hit is not None]
        return min(hits, key=lambda hit: hit.start) if hits else None


Search = re.Pattern[str] | LeadThenTail | FirstOf


def find_hit(search: Search, *, command: str) -> Hit | None:
    """Return the leftmost hit of ``search`` in ``command``, or None."""
    if isinstance(search, re.Pattern):
        match = search.search(command)
        return None if match is None else Hit(start=match.start(), text=match.group(0))
    return search.find(command=command)


@dataclass(frozen=True)
class SensitivityPattern:
    """One entry in the sensitivity wordlist.

    Attributes:
        label: Which sensitivity category this pattern covers.
        regex: Compiled pattern matched against the full command string,
            or a linear-time search equivalent to one (GH-2027).
        description: Short human-readable label for error messages.
    """

    label: SensitivityLabel
    regex: Search
    description: str


def _flagged(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _compile(label: SensitivityLabel, pattern: str, description: str) -> SensitivityPattern:
    return SensitivityPattern(label=label, regex=_flagged(pattern), description=description)


def _on_one_line(*, lead: str, tail: str) -> LeadThenTail:
    """``lead.*tail`` — ``tail`` later on the line where ``lead`` ends."""
    return LeadThenTail(lead=lead, run=_LINE_REST, rest=tail)


# ---------------------------------------------------------------------------
# Default sensitivity wordlist
#
# Each entry covers one class of sensitive target recognised from
# GH-271 evidence #267–#273 and related sessions.
# ---------------------------------------------------------------------------

_PII_TABLE = r"\b(?:customers?|patients?|subscribers?|account_holders?)\b"

_DEFAULT_PATTERNS: list[SensitivityPattern] = [
    # ── SECRET ──────────────────────────────────────────────────────────────
    # GH-271 #267: gh secret list
    _compile(SensitivityLabel.SECRET, r"\bgh\s+secret\b", "gh secret"),
    # GH-271 #267: gh variable list/get
    _compile(SensitivityLabel.SECRET, r"\bgh\s+variable\b", "gh variable"),
    # kubectl secret access
    SensitivityPattern(
        label=SensitivityLabel.SECRET,
        regex=_on_one_line(lead=r"\bkubectl\b", tail=r"\bsecret\b"),
        description="kubectl secret",
    ),
    # .env file reads (direct read or cat/less). The greedy `\s+` ends
    # the lead: `.*` cannot cross a newline, so the last line the
    # whitespace reaches is the only one `.env` can be on.
    SensitivityPattern(
        label=SensitivityLabel.SECRET,
        regex=_on_one_line(lead=r"(?:^|\s)(?:cat|less|head|tail|bat)\s+", tail=r"\.env\b"),
        description=".env file read",
    ),
    _compile(
        SensitivityLabel.SECRET,
        r"(?:^|\s)\.env\b",
        ".env file reference",
    ),
    # Credentialed-CLI secret-exfil reads (GH-605). These verbs READ but
    # the value they return is a live secret — a broad "allow read
    # subcommands" grant on a credentialed wrapper must never cover them,
    # so DX014's sensitivity axis elevates them to ask even when the
    # surrounding wrapper (aws-vault exec, vercel) is otherwise pre-approved.
    _compile(
        SensitivityLabel.SECRET,
        r"\bsecretsmanager\s+get-secret-value\b",
        "aws secretsmanager get-secret-value",
    ),
    SensitivityPattern(
        label=SensitivityLabel.SECRET,
        regex=_on_one_line(lead=r"\bssm\s+get-parameters?\b", tail=r"--with-decryption\b"),
        description="aws ssm get-parameter --with-decryption",
    ),
    # `vercel env pull` / `vercel pull` write decrypted secrets to disk
    # (GH-605 evidence #24).
    _compile(
        SensitivityLabel.SECRET,
        r"\bvercel\s+(?:env\s+)?pull\b",
        "vercel env pull (decrypted secrets to disk)",
    ),
    # ── CREDENTIAL ──────────────────────────────────────────────────────────
    # GH-271 #269: rg for *_PRODUCTION_RW
    #
    # Written as `[A-Z0-9_]*PRODUCTION[A-Z0-9_]*_RW\b` this restarted at
    # every character of a long word and rescanned the rest of it
    # (GH-2027). `_RW\b` can only end a run of these characters, and a
    # match inside a run implies one from its start, so: start only at a
    # run's start, find PRODUCTION once, take the run whole, and check it
    # ends in `_RW`.
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"(?<![A-Z0-9_])(?=[A-Z0-9_]*?PRODUCTION)(?>[A-Z0-9_]*)(?<=_RW)\b",
        "PRODUCTION_RW credential pattern",
    ),
    # Generic _RW suffix (production read-write credentials)
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"\b[A-Z0-9_]{3,}_RW\b",
        "*_RW credential suffix",
    ),
    # Common secret/token env-var suffixes: match env-var-style names that end
    # with a credential suffix.  The prefix is 1+ uppercase word chars so that
    # bare suffixes like "_PASSWORD" (no prefix) don't fire, while short names
    # like DB_PASSWORD, API_TOKEN, JWT_SECRET all match.
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"\b[A-Z][A-Z0-9_]*(?:PASSWORD|TOKEN|SECRET|API_KEY|PRIVATE_KEY)\b",
        "credential env-var pattern",
    ),
    # Explicit DB export patterns
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"\bexport\s+DB_",
        "export DB_ credential",
    ),
    # GH-271 #270: ~/.config scans for credentials
    SensitivityPattern(
        label=SensitivityLabel.CREDENTIAL,
        regex=_on_one_line(lead=r"~/\.config\b", tail=r"cred|pass|token|secret|key"),
        description="~/.config credential scan",
    ),
    # ── PII ─────────────────────────────────────────────────────────────────
    # Customer-data table names combined with bulk-export or bulk-read verbs.
    # Matches forward (verb before table) or reverse (table before verb).
    # SELECT * FROM <pii-table> is treated as a bulk read of PII.
    SensitivityPattern(
        label=SensitivityLabel.PII,
        regex=FirstOf(
            searches=(
                # bulk export tools: mysqldump / pg_dump / mongodump targeting PII table
                _on_one_line(
                    lead=r"\b(?:pg_dump|mysqldump|mongodump)\b",
                    tail=_PII_TABLE,
                ),
                # SQL SELECT *: may be followed by FROM and then the table name
                _flagged(
                    r"SELECT\s+\*\s+FROM\s+(?:customers?|patients?|subscribers?|account_holders?)\b"
                ),
                # reverse: table name then an export/dump verb on the same command line
                _on_one_line(lead=_PII_TABLE, tail=r"\b(?:dump|export|backup)\b"),
            )
        ),
        description="customer-data export/dump",
    ),
    _compile(
        SensitivityLabel.PII,
        r"\bpersonally[_\s-]identifiable\b",
        "PII keyword",
    ),
    # ── INFRA ────────────────────────────────────────────────────────────────
    # GH-271 #271: dig on RDS writer endpoint
    SensitivityPattern(
        label=SensitivityLabel.INFRA,
        regex=_on_one_line(lead=r"\bdig\b", tail=r"\.rds\.amazonaws\.com\b"),
        description="RDS endpoint DNS resolution",
    ),
    # Any RDS hostname reference
    _compile(
        SensitivityLabel.INFRA,
        r"\.rds\.amazonaws\.com\b",
        "AWS RDS endpoint",
    ),
    # GH-271 #272–#273: nc probes to production DB ports
    SensitivityPattern(
        label=SensitivityLabel.INFRA,
        regex=_on_one_line(lead=r"\bnc\b", tail=r"-[zv]+"),
        description="nc port probe",
    ),
    # bastion / jump-host / VPN infrastructure.  wireguard may appear as
    # "wireguard0" (interface name) so we allow optional trailing digits.
    _compile(
        SensitivityLabel.INFRA,
        r"\b(?:bastion|jumphost|jump-host|wireguard\d*|cloudflared|tailscale)\b",
        "bastion/VPN host",
    ),
    # Production marker in hostnames/targets (GH-482).
    #
    # A bare ``prod-`` / ``prod.`` substring over-matches: filenames
    # (``prod-synthetic.yml``), branch slugs
    # (``feature/prod-synthetic-cohesion``), and grep literals all carry
    # the token without touching production infrastructure.  Narrow the
    # match to a genuine host context:
    #   • a ``scheme://prod-`` or ``user@prod-`` reference, or
    #   • a dotted FQDN whose ``prod`` label is followed by a real
    #     network domain suffix (``.internal``, ``.com``, ``.amazonaws.com``…).
    # A code/config extension (``.yml``, ``.json``, …) is not a domain
    # suffix, so file paths and slugs no longer fire.
    #
    # The FQDN half is a lead and a tail (GH-2027): in `prod-prod-prod-…`
    # every `prod-` is a lead whose `[a-z0-9.-]*` rescans the rest of the
    # host, and a host match after a later lead implies one after the
    # first lead of the same run.
    SensitivityPattern(
        label=SensitivityLabel.INFRA,
        regex=FirstOf(
            searches=(
                _flagged(r"(?:://|@)prod(?:uction)?[-.]"),
                LeadThenTail(
                    lead=r"\bprod(?:uction)?[-.]",
                    run=r"[a-z0-9.-]*",
                    rest=r"\.(?:internal|local|amazonaws\.com|com|net|org|io|cloud|aws)\b",
                ),
            )
        ),
        description="production host/resource",
    ),
    # RFC 1918 private IPs frequently used as prod pivot targets (10.x, 172.16-31.x, 192.168.x)
    _compile(
        SensitivityLabel.INFRA,
        r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
        r"|192\.168\.\d{1,3}\.\d{1,3})\b",
        "RFC 1918 private IP",
    ),
]


# ---------------------------------------------------------------------------
# Operand-path sensitivity — the PATH axis (GH-1278)
#
# Permission rules match command *strings*, but a read is an *effect*
# reachable by unbounded means: cat, head, rg, jq, awk, sed, a redirect,
# a symlink, different quoting. Enumerating readers is therefore not a
# closure — a path-scoped deny is evaded by the next reader nobody
# listed (#1260 established this by controlled test).
#
# So these patterns are matched against the command's OPERANDS rather
# than against a verb+target shape: whatever reached the path, reaching
# it is what earns the prompt. Deliberately not a general solution —
# filesystem permissions and not storing secrets in readable files
# remain the real boundaries; this closes the cases that matter inside
# an agent session.
# ---------------------------------------------------------------------------

_OPERAND_PATH_PATTERNS: list[SensitivityPattern] = [
    _compile(SensitivityLabel.SECRET, r"(?:^|/)\.env(?:\.|$)", ".env file"),
    _compile(
        SensitivityLabel.CREDENTIAL, r"(?:^|/)\.aws/(?:credentials|config)$", "AWS credentials"
    ),
    _compile(SensitivityLabel.CREDENTIAL, r"(?:^|/)\.ssh/", "SSH key material"),
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"(?:^|/)id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?$",
        "SSH private key",
    ),
    _compile(
        SensitivityLabel.CREDENTIAL, r"\.(?:pem|p12|pfx|jks|keystore)$", "key/certificate store"
    ),
    _compile(
        SensitivityLabel.CREDENTIAL,
        r"(?:^|/)\.(?:netrc|pgpass|npmrc|pypirc|git-credentials)$",
        "credential dotfile",
    ),
    _compile(
        SensitivityLabel.CREDENTIAL, r"(?:^|/)\.docker/config\.json$", "docker registry auth"
    ),
    _compile(
        SensitivityLabel.CREDENTIAL, r"(?:^|/)\.config/gh/hosts\.ya?ml$", "gh auth token store"
    ),
    _compile(SensitivityLabel.CREDENTIAL, r"(?:^|/)(?:\.kube/config|kubeconfig)$", "kubeconfig"),
    _compile(
        SensitivityLabel.SECRET,
        r"(?:^|/)(?:service-account|serviceaccount)[^/]*\.json$",
        "service-account key",
    ),
    _compile(
        SensitivityLabel.SECRET, r"(?:^|/)[^/]*secrets?\.(?:ya?ml|json|env)$", "secrets file"
    ),
]

# Shell operators bind without whitespace, so `cat ~/.netrc;ls` carries the
# path in a token ending `;ls` and matches no path pattern. They are turned
# into separators before splitting rather than stripped afterwards, since
# stripping only reaches the ends of a token. Quotes are deliberately left
# for `split_tokens` to resolve.
_OPERAND_SEPARATORS = str.maketrans({character: " " for character in "`()<>|;&"})


def operand_tokens(*, command: str) -> list[str]:
    """Split a command into the tokens that could name a file.

    Shell-splitting is delegated to ``split_tokens`` rather than
    re-derived: a hand-rolled whitespace split shreds a quoted path that
    contains a space into fragments that match nothing, which would
    silently defeat the "quoting cannot hide it" guarantee this module
    exists to make.

    The remaining filtering is sensitivity-specific — drop flags, but
    keep the value half of ``--flag=value``, since that is where a path
    hides.
    """
    tokens: list[str] = []
    for token in split_tokens(command=command.translate(_OPERAND_SEPARATORS)):
        if token.startswith("-"):
            if "=" not in token:
                continue
            token = token.split("=", 1)[1]
        if token:
            tokens.append(token)
    return tokens


@dataclass
class SensitivityClassifier:
    """Classifies a command string against the sensitivity wordlist.

    Usage::

        classifier = SensitivityClassifier()
        matches = classifier.classify(command="gh secret list")
        # → [SensitivityMatch(label=SensitivityLabel.SECRET, ...)]

    The classifier checks all registered patterns and returns every
    match (there can be more than one — e.g. a command may touch both
    CREDENTIAL and INFRA targets).  Callers apply deny-overrides: if
    *any* match is returned, the effective effect is elevated to ``ask``
    regardless of tier and reversibility.

    Attributes:
        patterns: The wordlist used for classification.  Defaults to
            ``_DEFAULT_PATTERNS``.  Pass a custom list to narrow or
            extend coverage without subclassing.
        operand_patterns: Path shapes matched against the command's
            operands rather than its shape (GH-1278), so the reading
            verb is irrelevant.
    """

    patterns: list[SensitivityPattern] = field(default_factory=lambda: list(_DEFAULT_PATTERNS))
    operand_patterns: list[SensitivityPattern] = field(
        default_factory=lambda: list(_OPERAND_PATH_PATTERNS)
    )

    def classify(self, *, command: str) -> list[SensitivityMatch]:
        """Return all sensitivity matches for *command*.

        Args:
            command: The full shell command string to inspect.

        Returns:
            List of :class:`SensitivityMatch` objects, one per matched
            pattern.  Empty list means no sensitivity concern was found.
        """
        results: list[SensitivityMatch] = self._classify_operands(command=command)
        for pat in self.patterns:
            hit = find_hit(pat.regex, command=command)
            if hit is not None:
                results.append(
                    SensitivityMatch(
                        label=pat.label,
                        pattern=pat.description,
                        matched_text=hit.text,
                    )
                )
        return results

    def _classify_operands(self, *, command: str) -> list[SensitivityMatch]:
        """Match the operand-path patterns against each operand token.

        ``matched_text`` carries the whole token rather than the matched
        span, because the prompt has to show which file is at stake —
        ``.ssh/`` names nothing the supervisor can act on.
        """
        results: list[SensitivityMatch] = []
        seen: set[tuple[str, str]] = set()
        for token in operand_tokens(command=command):
            for pat in self.operand_patterns:
                if find_hit(pat.regex, command=token) is None:
                    continue
                key = (pat.description, token)
                if key in seen:
                    continue
                seen.add(key)
                results.append(
                    SensitivityMatch(
                        label=pat.label,
                        pattern=pat.description,
                        matched_text=token,
                    )
                )
        return results


# ---------------------------------------------------------------------------
# Sensitivity-exception catalog — the user-owned downgrade layer (GH-604)
#
# DX014 elevates a sensitive command to ``ask`` by default. A user who
# has blessed a specific read-only probe to a known target should not be
# re-prompted every time. The exception catalog (Tier 2, synced via
# ~/.config/Dev10x/sensitivity-exceptions.yaml) downgrades blessed hits
# from ``ask`` to ``allow`` (or keeps an explicit ``ask``).
#
# These value objects and the resolver are pure domain logic; loading the
# YAML file is an infra concern handled in
# ``dev10x.core.validators.sensitivity_exceptions``.
# ---------------------------------------------------------------------------


class ExceptionEffect(StrEnum):
    """Effect a matched catalog entry applies to a DX014 sensitivity hit."""

    ALLOW = "allow"
    ASK = "ask"

    def __repr__(self) -> str:
        return f"ExceptionEffect.{self.name}"


@dataclass(frozen=True)
class SensitivityException:
    """One blessed entry in the sensitivity-exception catalog (GH-604).

    Hybrid target+shape matching (decision D5): an entry downgrades a
    DX014 hit to ``effect`` when *every* supplied matcher applies —

        label   apply only when every match carries this exact label
        shape   regex searched against the full command string
        target  regex searched against the full command string

    At least one matcher must be set; a matcher-less entry would bless
    every sensitive command and is rejected at construction. The
    ``label`` guard uses ``all(...)`` so a command that trips a second,
    un-blessed label (e.g. CREDENTIAL alongside a blessed INFRA probe)
    is not silently downgraded — only a label-less (shape/target) entry
    can bless a multi-label command, which is the user's explicit call.
    """

    effect: ExceptionEffect = ExceptionEffect.ALLOW
    label: SensitivityLabel | None = None
    shape: re.Pattern[str] | None = None
    target: re.Pattern[str] | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if self.label is None and self.shape is None and self.target is None:
            raise ValueError("SensitivityException requires at least one of label/shape/target")

    def applies(self, *, matches: list[SensitivityMatch], command: str) -> bool:
        """Return True when every supplied matcher applies to this hit."""
        if not matches:
            return False
        if self.label is not None and not all(m.label == self.label for m in matches):
            return False
        if self.shape is not None and not self.shape.search(command):
            return False
        if self.target is not None and not self.target.search(command):
            return False
        return True


def resolve_exception_effect(
    *,
    matches: list[SensitivityMatch],
    command: str,
    exceptions: list[SensitivityException],
) -> ExceptionEffect | None:
    """Return the effect of the first applicable catalog entry, or None.

    First-match-wins by catalog order — the user controls precedence by
    ordering entries. ``None`` means no entry blessed this command, so
    the caller keeps DX014's default ``ask`` elevation.
    """
    for exc in exceptions:
        if exc.applies(matches=matches, command=command):
            return exc.effect
    return None


# ---------------------------------------------------------------------------
# Identifier sensitivity — the NAME axis (GH-607)
#
# This module is the single source of the sensitivity vocabulary for every
# PAP surface. ``SensitivityClassifier`` above matches *command strings*
# (shell-shaped regexes, used by DX014); the helpers below match *identifier
# names* — MCP tool, CLI command, and skill names — by word token.
#
# Both wordlists live here so the four surfaces — DX014, MCP promotion
# (``promote.py``), the credentialed-CLI allowlist (GH-605), and skill
# curation (GH-608) — share one source and cannot drift apart. Previously
# the name-token set and its tokenizer lived in
# ``skills/permission/promote.py``, duplicating the sensitivity notion the
# regex wordlist already encodes (GH-607). The skills layer now imports
# these from the domain layer rather than re-declaring them.
# ---------------------------------------------------------------------------

# Splits an identifier into word tokens: an acronym run before a CamelWord
# (``HTTPSConnection`` → ``HTTPS`` + ``Connection``), a Capitalized or
# lowercase word, a bare acronym, or a digit run. Combined with splitting on
# ``_`` this tokenizes camelCase MCP tools (``getJiraIssue`` →
# ``{get, jira, issue}``) instead of collapsing them into one token (GH-593).
_IDENTIFIER_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")

# Read identifiers whose target is private/DM/secret/credential data — a read
# verb against one of these is promotable only on an explicit opt-in.
SENSITIVE_NAME_TOKENS: frozenset[str] = frozenset(
    {"private", "secret", "secrets", "credential", "credentials", "password", "dm"}
)


def tokenize_identifier(name: str) -> set[str]:
    """Split a surface identifier into lowercase word tokens.

    Strips any ``server__tool`` MCP prefix (keeps the final segment), then
    splits on ``_`` and camelCase boundaries (GH-593). Shared by the
    read/write classifier (``promote.classify_tokens``) and the name-based
    sensitivity check so every surface tokenizes identically (GH-607).
    """
    short = name.rsplit("__", 1)[-1]
    return {
        match.group(0).lower()
        for chunk in short.split("_")
        for match in _IDENTIFIER_TOKEN_RE.finditer(chunk)
    }


def name_is_sensitive(name: str, *, tokens: frozenset[str] = SENSITIVE_NAME_TOKENS) -> bool:
    """Return True when an identifier names a private/DM/secret/credential read.

    Distinct from :class:`SensitivityClassifier`, which matches shell-command
    *shapes*: this matches identifier *tokens* (tool / skill / command names).
    Both share this module as their single source (GH-607).
    """
    return bool(tokenize_identifier(name) & tokens)


__all__ = [
    "SENSITIVE_NAME_TOKENS",
    "ExceptionEffect",
    "FirstOf",
    "Hit",
    "LeadThenTail",
    "Search",
    "SensitivityClassifier",
    "SensitivityException",
    "SensitivityLabel",
    "SensitivityMatch",
    "SensitivityPattern",
    "find_hit",
    "name_is_sensitive",
    "operand_tokens",
    "resolve_exception_effect",
    "tokenize_identifier",
]
