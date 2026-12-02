"""GH-2027: the sensitivity wordlist runs in linear time, and refuses no less.

Several default patterns had an `X*literal` or `lead.*tail` shape that the
regex engine restarts at every character or every lead, so a ~64 KiB word
outlasted the 10 s hook timeout. The rewritten searches must flag exactly
what the develop wordlist flagged, with the same text, which the
differential test below checks against a frozen copy of that wordlist.
"""

from __future__ import annotations

import random
import re

import pytest

from dev10x.core.domain.sensitivity import (
    FirstOf,
    Hit,
    LeadThenTail,
    Search,
    SensitivityClassifier,
    SensitivityLabel,
    SensitivityMatch,
    SensitivityPattern,
    find_hit,
)
from dev10x.core.validators.sensitivity_target import SensitivityTargetValidator
from tests.fakers import BashHookInputFaker
from tests.work_reference import WORK_FACTOR, timed_against_reference

_KIB = 1024


def _develop(label: SensitivityLabel, pattern: str, description: str) -> SensitivityPattern:
    return SensitivityPattern(
        label=label,
        regex=re.compile(pattern, re.IGNORECASE),
        description=description,
    )


# The default wordlist as develop shipped it at a33da5e1, before GH-2027.
_DEVELOP_PATTERNS: list[SensitivityPattern] = [
    _develop(SensitivityLabel.SECRET, r"\bgh\s+secret\b", "gh secret"),
    _develop(SensitivityLabel.SECRET, r"\bgh\s+variable\b", "gh variable"),
    _develop(SensitivityLabel.SECRET, r"\bkubectl\b.*\bsecret\b", "kubectl secret"),
    _develop(
        SensitivityLabel.SECRET,
        r"(?:^|\s)(?:cat|less|head|tail|bat)\s+.*\.env\b",
        ".env file read",
    ),
    _develop(SensitivityLabel.SECRET, r"(?:^|\s)\.env\b", ".env file reference"),
    _develop(
        SensitivityLabel.SECRET,
        r"\bsecretsmanager\s+get-secret-value\b",
        "aws secretsmanager get-secret-value",
    ),
    _develop(
        SensitivityLabel.SECRET,
        r"\bssm\s+get-parameters?\b.*--with-decryption\b",
        "aws ssm get-parameter --with-decryption",
    ),
    _develop(
        SensitivityLabel.SECRET,
        r"\bvercel\s+(?:env\s+)?pull\b",
        "vercel env pull (decrypted secrets to disk)",
    ),
    _develop(
        SensitivityLabel.CREDENTIAL,
        r"[A-Z0-9_]*PRODUCTION[A-Z0-9_]*_RW\b",
        "PRODUCTION_RW credential pattern",
    ),
    _develop(SensitivityLabel.CREDENTIAL, r"\b[A-Z0-9_]{3,}_RW\b", "*_RW credential suffix"),
    _develop(
        SensitivityLabel.CREDENTIAL,
        r"\b[A-Z][A-Z0-9_]*(?:PASSWORD|TOKEN|SECRET|API_KEY|PRIVATE_KEY)\b",
        "credential env-var pattern",
    ),
    _develop(SensitivityLabel.CREDENTIAL, r"\bexport\s+DB_", "export DB_ credential"),
    _develop(
        SensitivityLabel.CREDENTIAL,
        r"~/\.config\b.*(?:cred|pass|token|secret|key)",
        "~/.config credential scan",
    ),
    _develop(
        SensitivityLabel.PII,
        r"(?:"
        r"\b(?:pg_dump|mysqldump|mongodump)\b.*\b(?:customers?|patients?|subscribers?|account_holders?)\b"
        r"|"
        r"SELECT\s+\*\s+FROM\s+(?:customers?|patients?|subscribers?|account_holders?)\b"
        r"|"
        r"\b(?:customers?|patients?|subscribers?|account_holders?)\b.*\b(?:dump|export|backup)\b"
        r")",
        "customer-data export/dump",
    ),
    _develop(SensitivityLabel.PII, r"\bpersonally[_\s-]identifiable\b", "PII keyword"),
    _develop(
        SensitivityLabel.INFRA,
        r"\bdig\b.*\.rds\.amazonaws\.com\b",
        "RDS endpoint DNS resolution",
    ),
    _develop(SensitivityLabel.INFRA, r"\.rds\.amazonaws\.com\b", "AWS RDS endpoint"),
    _develop(SensitivityLabel.INFRA, r"\bnc\b.*-[zv]+", "nc port probe"),
    _develop(
        SensitivityLabel.INFRA,
        r"\b(?:bastion|jumphost|jump-host|wireguard\d*|cloudflared|tailscale)\b",
        "bastion/VPN host",
    ),
    _develop(
        SensitivityLabel.INFRA,
        r"(?:"
        r"(?:://|@)prod(?:uction)?[-.]"
        r"|"
        r"\bprod(?:uction)?[-.][a-z0-9.-]*"
        r"\.(?:internal|local|amazonaws\.com|com|net|org|io|cloud|aws)\b"
        r")",
        "production host/resource",
    ),
    _develop(
        SensitivityLabel.INFRA,
        r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
        r"|192\.168\.\d{1,3}\.\d{1,3})\b",
        "RFC 1918 private IP",
    ),
]

# Each seed is flagged by, or narrowly misses, a develop pattern.
_SEEDS = [
    "PRODUCTION_RW",
    "APP_PRODUCTION_RW",
    "X_PRODUCTION_DB_RW",
    "PRODUCTION__RW",
    "_PRODUCTION_RW",
    "PRODUCTION_RW_",
    "PRODUCTIONRW",
    "PRODUCTION_RWX",
    "PRODUCTIONPRODUCTION_RW",
    "PRODUCTION_RW_PRODUCTION_RW",
    "9PRODUCTION9_RW",
    "PRODUCT_RW",
    "DB_STAGING_RW",
    "AB_RW",
    "ABC_RW",
    "DB_PASSWORD",
    "API_TOKEN",
    "JWT_SECRET",
    "X_API_KEY",
    "MY_PRIVATE_KEY",
    "gh secret",
    "gh \n variable",
    "kubectl get secret",
    "kubectl secret kubectl",
    "kubectlsecret",
    "kubectl\nsecret",
    "cat .env",
    "less x/.env",
    "head -2 .env.local",
    "tail\n.env",
    "cat \n\n a.env",
    "bat\t.env",
    "cat cat .env",
    "cat x\ncat .env",
    ".env",
    "export DB_X",
    "secretsmanager get-secret-value",
    "ssm get-parameter --with-decryption",
    "ssm\nget-parameters --with-decryption",
    "ssm get-parameter\n--with-decryption",
    "vercel env pull",
    "~/.config/x/token",
    "~/.config\ntoken",
    "~/.config ~/.config key",
    "pg_dump customers",
    "mysqldump x patients",
    "mongodump\ncustomers",
    "pg_dump pg_dump subscribers",
    "SELECT * FROM customers",
    "select  *  from account_holders",
    "customers dump",
    "patient export",
    "subscribers subscribers backup",
    "customers\nexport",
    "personally identifiable",
    "dig a.rds.amazonaws.com",
    "dig dig\nx.rds.amazonaws.com",
    "nc -zv",
    "nc x -v",
    "nc\n-z",
    "nc nc -z",
    "bastion",
    "wireguard0",
    "https://prod.x",
    "user@production-x",
    "prod-db.acme.internal",
    "production.db.local",
    "prod-x.yml",
    "prod.prod-db.com",
    "prod-prod.internal.x",
    "prod-x.internalx",
    "xprod-db.internal",
    "prod-é.internal",
    "10.0.0.1",
    "172.16.0.1",
    "172.32.0.1",
    "192.168.1.1",
]

_AFFIXES = [
    "",
    " ",
    "$",
    "'",
    '"',
    "=",
    "x",
    "_",
    "9",
    "-",
    ".",
    "/",
    "\n",
    "\t",
    "\r",
    "é",
    "ſ",
    "K",
    "ı",
    "İ",
    "@",
    ":",
]

_CASES = [str, str.lower, str.upper, str.swapcase]


def _corpus() -> list[str]:
    commands = [
        case(prefix + seed + suffix)
        for seed in _SEEDS
        for case in _CASES
        for prefix, suffix in [(affix, "") for affix in _AFFIXES]
        + [("", affix) for affix in _AFFIXES]
        + [(affix, affix) for affix in _AFFIXES]
    ]
    commands += [
        first + separator + second
        for first in _SEEDS
        for second in _SEEDS
        for separator in [" ", "\n", ""]
    ]
    fragments = _SEEDS + _AFFIXES
    rng = random.Random(2027)
    commands += [
        "".join(rng.choice(fragments) for _ in range(rng.randint(2, 8))) for _ in range(5000)
    ]
    return commands + _lead_chains()


# Leads of every lead/tail pattern, and a tail each can reach (GH-2027
# review round 2: adjacent leads overlap on the whitespace between them).
_LEAD_FAMILIES = [
    (["cat", "head", "tail", "less", "bat"], "foo/app.env"),
    (["kubectl", "kubectl get"], "secret"),
    (["ssm get-parameter", "ssm\tget-parameters"], "--with-decryption"),
    (["~/.config", "~/.config/x"], "token"),
    (["pg_dump", "mysqldump", "mongodump"], "customers"),
    (["customers", "patients"], "dump"),
    (["dig", "dig dig"], "x.rds.amazonaws.com"),
    (["nc", "nc nc"], "-z"),
    (["prod-", "prod.", "production-", "prod"], "db.internal"),
]
_SEPARATORS = [" ", "\t", "\n", "\r\n", "\x0b", "\x0c", "", "  \n "]


def _lead_chains() -> list[str]:
    chains = [
        before + first + between + second + ending + target
        for leads, target in _LEAD_FAMILIES
        for first in [""] + leads
        for second in leads
        for before in ["", " ", "x"]
        for between in _SEPARATORS
        for ending in _SEPARATORS
    ]
    rng = random.Random(20272)
    for _ in range(6000):
        leads, target = rng.choice(_LEAD_FAMILIES)
        pieces = [rng.choice(leads) + rng.choice(_SEPARATORS) for _ in range(rng.randint(2, 5))]
        chains.append("".join(pieces) + rng.choice(["", target, "x" + target]))
    return chains


@pytest.mark.parametrize(
    "command",
    [
        "cat head\nfoo/app.env",
        "tail cat less\nx.env",
        "bat\tcat\r\n.env",
        "cat less\x0b\n.env",
        "head x tail\n\n a.env",
        "ssm get-parameter ssm get-parameter\n--with-decryption",
        "nc x nc\n-z",
        "prod-x prod-db.internal",
    ],
)
def test_adjacent_leads_flag_what_develop_flagged(command: str) -> None:
    develop = SensitivityClassifier(patterns=_DEVELOP_PATTERNS)

    assert _keys(SensitivityClassifier().classify(command=command)) == _keys(
        develop.classify(command=command)
    )


def _keys(matches: list[SensitivityMatch]) -> list[tuple[str, str, str]]:
    return [(match.label.value, match.pattern, match.matched_text) for match in matches]


def test_the_rewrite_flags_exactly_what_develop_flagged() -> None:
    rewritten = SensitivityClassifier()
    develop = SensitivityClassifier(patterns=_DEVELOP_PATTERNS)

    verdicts = [
        (
            command,
            _keys(rewritten.classify(command=command)),
            _keys(develop.classify(command=command)),
        )
        for command in _corpus()
    ]
    flagged = sum(1 for verdict in verdicts if verdict[2])
    print(f"differential corpus={len(verdicts)} develop-flagged={flagged}")

    assert [verdict for verdict in verdicts if verdict[1] != verdict[2]] == []


def test_the_corpus_exercises_every_pattern() -> None:
    develop = SensitivityClassifier(patterns=_DEVELOP_PATTERNS)
    fired = {match.pattern for command in _corpus() for match in develop.classify(command=command)}

    assert fired >= {pattern.description for pattern in _DEVELOP_PATTERNS}


def _word(*, piece: str, size: int = 64 * _KIB) -> str:
    return piece * (size // len(piece))


_ADVERSARIAL = {
    "long-word": "echo '" + _word(piece="x") + "'",
    "long-upper-word": _word(piece="A"),
    "production-run": _word(piece="PRODUCTION"),
    "production-underscore-run": _word(piece="PRODUCTION_"),
    "rw-run": _word(piece="_RW") + "x",
    "credential-suffix-run": _word(piece="PASSWORDX"),
    "kubectl-leads": _word(piece="kubectl "),
    "env-read-leads": _word(piece="cat "),
    "env-read-tab-leads": _word(piece="\tless"),
    "ssm-leads": _word(piece="ssm get-parameter "),
    "config-leads": _word(piece="~/.config "),
    "pg-dump-leads": _word(piece="pg_dump "),
    "pii-table-leads": _word(piece="customers "),
    "select-leads": _word(piece="SELECT * FROM x "),
    "dig-leads": _word(piece="dig "),
    "nc-leads": _word(piece="nc "),
    "prod-dash-leads": _word(piece="prod-"),
    "prod-dot-leads": _word(piece="prod."),
    "production-leads": _word(piece="production-"),
    "prod-one-lead-long-host": "prod-" + _word(piece="a."),
    "gh-leads": _word(piece="gh "),
    "vercel-leads": _word(piece="vercel env "),
    "private-ip-leads": _word(piece="10.0."),
    "slash-run": _word(piece="/"),
    "secrets-path": "cat /" + _word(piece="secrets"),
    "whitespace-after-cat": "cat" + _word(piece=" \n"),
    "env-read-leads-per-line": _word(piece="cat head\n"),
    "env-read-leads-crossing-lines": _word(piece="cat \n"),
    "ssm-leads-crossing-lines": _word(piece="ssm\nget-parameter "),
}


@pytest.mark.parametrize("case", list(_ADVERSARIAL))
def test_a_64_kib_command_classifies_in_linear_time(case: str) -> None:
    classifier = SensitivityClassifier()
    command = _ADVERSARIAL[case]

    with timed_against_reference() as timing:
        classifier.classify(command=command)
    print(f"{case} elapsed={timing.elapsed:.3f}s refs={timing.references:.1f}")

    assert timing.references < WORK_FACTOR


@pytest.mark.parametrize(
    ("command", "description"),
    [
        ("x" * 70_000 + "_PRODUCTION_RW", "PRODUCTION_RW credential pattern"),
        ("echo " + "PRODUCTION" * 5_000 + "_RW", "PRODUCTION_RW credential pattern"),
        ("kubectl " * 5_000 + "get secret", "kubectl secret"),
        ("cat " * 5_000 + "a.env", ".env file read"),
        ("cat x\n" * 2_000 + "less a.env", ".env file read"),
        (
            "ssm get-parameter " * 3_000 + "--with-decryption",
            "aws ssm get-parameter --with-decryption",
        ),
        ("~/.config " * 3_000 + "token", "~/.config credential scan"),
        ("pg_dump " * 3_000 + "customers", "customer-data export/dump"),
        ("customers " * 3_000 + "export", "customer-data export/dump"),
        ("dig\n" * 1_000 + "dig x.rds.amazonaws.com", "RDS endpoint DNS resolution"),
        ("nc " * 5_000 + "-z host 5432", "nc port probe"),
        ("ssh " + "prod-" * 5_000 + "db.internal", "production host/resource"),
        ("ssh " + "prod." * 5_000 + "x" + "-" * 1_000 + ".io", "production host/resource"),
    ],
    ids=lambda value: value[-24:] if len(value) > 24 else value,
)
def test_padding_before_a_real_target_does_not_hide_it(command: str, description: str) -> None:
    flagged = {match.pattern for match in SensitivityClassifier().classify(command=command)}

    assert description in flagged


def _screen_stages_long_word(*, size: int) -> str:
    """The GH-2027 hook case: stacked `screen` stages around one long word."""
    head = "screen " * 63 + "-X stuff '"
    return head + "x" * (size - len(head) - 1) + "'"


def test_dx014_judges_the_issue_command_in_linear_time() -> None:
    validator = SensitivityTargetValidator(exceptions=[])
    inp = BashHookInputFaker.build(command=_screen_stages_long_word(size=64 * _KIB))

    with timed_against_reference() as timing:
        validator.validate(inp=inp)
    print(f"dx014 elapsed={timing.elapsed:.3f}s refs={timing.references:.1f}")

    assert timing.references < WORK_FACTOR


_DEFAULT_PRODUCTION_RW = next(
    pattern.regex
    for pattern in SensitivityClassifier().patterns
    if pattern.description == "PRODUCTION_RW credential pattern"
)
_LONG_X = _word(piece="x", size=64 * _KIB)
_LONG_PRODUCTION = _word(piece="PRODUCTION", size=64 * _KIB)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("echo PRODUCTION_RW", Hit(start=5, text="PRODUCTION_RW")),
        (_LONG_X + "PRODUCTION_RW", Hit(start=0, text=_LONG_X + "PRODUCTION_RW")),
        ("echo " + _LONG_PRODUCTION + "_RW", Hit(start=5, text=_LONG_PRODUCTION + "_RW")),
        ("echo " + _LONG_X + "PRODUCTION_RWx", None),
    ],
    ids=["short", "long-prefix", "long-production-run", "long-miss"],
)
def test_a_long_word_still_carries_a_production_rw_name(
    command: str, expected: Hit | None
) -> None:
    assert find_hit(_DEFAULT_PRODUCTION_RW, command=command) == expected


def _flattened(*, search: Search) -> list[LeadThenTail]:
    nested = search.searches if isinstance(search, FirstOf) else (search,)
    return [item for item in nested if isinstance(item, LeadThenTail)]


class TestLeadThenTail:
    @pytest.fixture()
    def search(self) -> LeadThenTail:
        return LeadThenTail(lead=r"a\s*", run=r"[b]*", rest=r"c")

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("xabbc", Hit(start=1, text="abbc")),
            ("ax", None),
            ("abx abc", Hit(start=4, text="abc")),
            ("aaabbc", Hit(start=2, text="abbc")),
            ("a\na \nbc", Hit(start=2, text="a \nbc")),
            ("", None),
        ],
    )
    def test_it_reports_what_the_joined_regex_reports(
        self, search: LeadThenTail, command: str, expected: Hit | None
    ) -> None:
        assert search.find(command=command) == expected

    @pytest.mark.parametrize("run", [r"[^\n]+", r".*", r"x*", r"[a-z]*?", ""])
    def test_a_run_that_is_not_a_starred_class_is_refused(self, run: str) -> None:
        with pytest.raises(ValueError, match="starred character class"):
            LeadThenTail(lead=r"a", run=run, rest=r"c")

    def test_every_default_lead_then_tail_is_built_on_a_run(self) -> None:
        searches = [
            search
            for pattern in SensitivityClassifier().patterns
            for search in _flattened(search=pattern.regex)
        ]

        assert {search.run for search in searches} == {r"[^\n]*", r"[a-z0-9.-]*"}
        assert len(searches) == 9


class TestFirstOf:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("xy", Hit(start=0, text="x")),
            ("yx", Hit(start=0, text="y")),
            ("zz", None),
        ],
    )
    def test_the_leftmost_hit_wins_and_ties_go_to_the_first_search(
        self, command: str, expected: Hit | None
    ) -> None:
        search = FirstOf(searches=(re.compile(r"x|y"), re.compile(r"y")))

        assert search.find(command=command) == expected
