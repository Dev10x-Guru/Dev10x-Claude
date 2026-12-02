"""Read a reviewer's answer to the squash sign-off ask (GH-2014).

When a human review round leaves ``fixup!`` commits, the unattended
agent posts one PR comment that starts with
``<!-- squash-ask ask=<n> tree=<tree sha> -->`` and addresses the
PR's human reviewers. This module decides, from one GraphQL read and
the checkout's own ``HEAD``, whether every one of them said an
explicit, ask-specific yes for the tree the PR head carries now.

An APPROVED review is not a sign-off: it approves the change, not a
history rewrite. Every comment body is untrusted text. It is only
matched against a fixed grammar, never echoed in the report, and never
followed. Any doubt — a forged, edited or partial ask, an answer to
another ask, an edited answer, a later word from the reviewer, a
truncated read — is reported as something other than ``squash``, so
the caller keeps the fixups.

Dependencies are reached through ``_gateway.<name>`` (ADR-0027 D2).
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Any

from dev10x.coding.github.bot_reviews import connection_nodes, first_node
from dev10x.core.domain.common.repository_ref import RepositoryRef
from dev10x.core.domain.common.result import ErrorResult, Result, SuccessResult, err, ok
from dev10x.core.github import _gateway

VERDICT_SQUASH = "squash"
VERDICT_PENDING = "pending"
VERDICT_STALE = "stale"
VERDICT_NO_ASK = "no_ask"
VERDICT_AMBIGUOUS = "ambiguous"
VERDICT_TRUNCATED = "truncated"
VERDICT_UNDETERMINED = "undetermined"

STATE_YES = "yes"
STATE_SILENT = "silent"
STATE_NOT_YES = "not_yes"
STATE_WITHDRAWN = "withdrawn"
STATE_UNBOUND = "unbound"
STATE_OTHER_ASK = "other_ask"
STATE_EDITED = "edited"
STATE_NO_STANDING = "no_standing"
STATE_NO_PERMISSION = "no_permission"
STATE_PERMISSION_UNREAD = "permission_unread"

_AMBIGUOUS_STATES = frozenset({STATE_NO_STANDING, STATE_EDITED})

# A cheap first filter only: association is not a permission read, so a
# read-only collaborator passes it. The real gate is the permission read
# made before any ``squash`` verdict is returned (GH-2028).
_TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

# Both fields must agree. ``role_name`` names the exact role, so it tells
# ``maintain`` from ``triage``; the legacy ``permission`` folds those into
# ``write`` and ``read``. A custom role carries its own ``role_name`` and is
# refused, since its grants cannot be read from the name.
_SIGNING_ROLES = frozenset({"admin", "maintain", "write"})
_SIGNING_PERMISSIONS = frozenset({"admin", "write"})
# Every addressee costs one REST read; a squash needs all of them, so an
# ask addressing more than this is refused rather than read in part.
MAX_PERMISSION_READS = 20
_LOGIN_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})")
_REPO_PART_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_AUTHOR_KINDS = frozenset({"User", "Bot"})
_REQUESTED_KINDS = frozenset({"User", "Team", "Bot"})

_MARKER_PREFIX = "<!-- squash-ask"
_MARKER_RE = re.compile(r"<!-- squash-ask ask=([1-9][0-9]{0,5}) tree=([0-9a-f]{40}) -->")
_MENTION_RE = re.compile(r"(?<![\w/@.-])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))(?![\w-])")
_YES_PHRASES = r"(?:yes|squash|yes,? squash|ok to squash|lgtm,? squash)"
_YES_RE = re.compile(rf"{_YES_PHRASES} ask ?[= ] ?([1-9][0-9]{{0,5}})")
_UNBOUND_YES_RE = re.compile(_YES_PHRASES)
_SHA_RE = re.compile(r"[0-9a-f]{40}")
# A real answer is a few words; anything longer is not one, so the
# grammar never scans an arbitrarily long body.
_MAX_ANSWER_CHARS = 64

PR_FIELDS = (
    "author { __typename login } headRefOid "
    "commits(last: 1) { nodes { commit { oid tree { oid } } } } "
    "reviewRequests(first: 100) { pageInfo { hasNextPage } nodes { "
    "requestedReviewer { __typename ... on User { login } } } } "
    "reviews(last: 100) { pageInfo { hasPreviousPage } nodes { "
    "author { __typename login } state submittedAt } } "
    "reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { "
    "comments(first: 100) { pageInfo { hasNextPage } nodes { "
    "author { __typename login } createdAt } } } } "
    "comments(last: 100) { pageInfo { hasPreviousPage } nodes { "
    "url body createdAt lastEditedAt authorAssociation "
    "author { __typename login } editor { login } } } "
)

# Every window must be read and whole: a missing early ask breaks the
# ask numbering, a missing late review or reply could hide a withdrawal.
_WINDOWS = (
    ("comments", "hasPreviousPage"),
    ("reviews", "hasPreviousPage"),
    ("reviewThreads", "hasNextPage"),
    ("reviewRequests", "hasNextPage"),
)


@dataclass(frozen=True)
class Head:
    sha: str | None
    tree: str | None


@dataclass(frozen=True)
class Ask:
    number: int
    tree: str
    url: str
    created_at: str
    addressed: tuple[str, ...]


def _query(*, owner: str, name: str, pr_number: int) -> str:
    return (
        "query { "
        f"repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) "
        f"{{ pullRequest(number: {pr_number}) {{ {PR_FIELDS}}} }} }}"
    )


def _login(author: Any) -> str:
    if not isinstance(author, dict):
        return ""
    return str(author.get("login") or "").lower()


def _is_user(author: Any) -> bool:
    return isinstance(author, dict) and author.get("__typename") == "User"


def normalize_answer(*, body: str) -> str:
    text = " ".join(body.split()).lower()
    if text.endswith((".", "!")):
        text = text[:-1]
    return text


def classify_answer(*, body: str, ask_number: int) -> str:
    """Match one answer body against the fixed sign-off grammar."""
    body = body.strip()
    if len(body) > _MAX_ANSWER_CHARS:
        return STATE_NOT_YES
    text = normalize_answer(body=body)
    bound = _YES_RE.fullmatch(text)
    if bound:
        return STATE_YES if int(bound.group(1)) == ask_number else STATE_OTHER_ASK
    if _UNBOUND_YES_RE.fullmatch(text):
        return STATE_UNBOUND
    return STATE_NOT_YES


def _was_edited(*, comment: dict[str, Any]) -> bool:
    editor = _login(comment.get("editor"))
    foreign = bool(editor) and editor != _login(comment.get("author"))
    return foreign or bool(comment.get("lastEditedAt"))


def _mentions(*, body: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for match in _MENTION_RE.finditer(body):
        seen.setdefault(match.group(1).lower(), None)
    return tuple(seen)


def _parse_asks(
    *,
    comments: list[dict[str, Any]],
    pr_author: str,
) -> tuple[list[Ask], list[str]]:
    asks: list[Ask] = []
    problems: list[str] = []
    for comment in comments:
        body = str(comment.get("body") or "")
        head, _, rest = body.strip().partition("\n")
        if not head.strip().startswith(_MARKER_PREFIX):
            continue
        url = str(comment.get("url") or "")
        if _login(comment.get("author")) != pr_author:
            problems.append(f"squash-ask marker not posted by the PR author: {url}")
            continue
        marker = _MARKER_RE.fullmatch(head.strip())
        if marker is None:
            problems.append(f"malformed squash-ask marker: {url}")
            continue
        if _was_edited(comment=comment):
            problems.append(f"squash-ask was edited after it was posted: {url}")
            continue
        if not comment.get("createdAt"):
            problems.append(f"squash-ask has no creation time: {url}")
            continue
        addressed = tuple(login for login in _mentions(body=rest) if login != pr_author)
        asks.append(
            Ask(
                number=int(marker.group(1)),
                tree=marker.group(2),
                url=url,
                created_at=str(comment.get("createdAt") or ""),
                addressed=addressed,
            )
        )
    return asks, problems


def _numbering_problem(*, asks: list[Ask]) -> str | None:
    numbers = [ask.number for ask in asks]
    if numbers != list(range(1, len(asks) + 1)):
        return f"squash-ask numbers are not 1..{len(asks)} in posting order: {numbers}"
    return None


def _thread_comments(*, pr: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        comment
        for thread in connection_nodes(pr.get("reviewThreads"))
        for comment in connection_nodes(thread.get("comments"))
    ]


def _submitted_reviews(*, pr: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in connection_nodes(pr.get("reviews")) if r.get("state") != "PENDING"]


def _requested_users(*, pr: dict[str, Any]) -> list[Any]:
    return [node.get("requestedReviewer") for node in connection_nodes(pr.get("reviewRequests"))]


def _human_logins(*, authors: list[Any], pr_author: str) -> set[str]:
    logins = {_login(author) for author in authors if _is_user(author)}
    logins.discard("")
    logins.discard(pr_author)
    return logins


def _reviewer_logins(*, pr: dict[str, Any], pr_author: str) -> set[str]:
    """Every human but the PR author with a review role on this PR.

    One set serves both purposes: only these may answer, and every one
    of them must be addressed and answer, whatever their review state
    now — a COMMENTED-only reviewer, a dismissed objector or a thread
    commenter whose request was removed is still a reviewer.
    """
    authors = _requested_users(pr=pr)
    authors.extend(review.get("author") for review in _submitted_reviews(pr=pr))
    authors.extend(comment.get("author") for comment in _thread_comments(pr=pr))
    return _human_logins(authors=authors, pr_author=pr_author)


def _team_requested(*, pr: dict[str, Any]) -> bool:
    return any(
        isinstance(reviewer, dict) and reviewer.get("__typename") == "Team"
        for reviewer in _requested_users(pr=pr)
    )


def _anonymous(author: Any) -> bool:
    return not isinstance(author, dict) or not author.get("login")


def _unknown_kind(*, actor: Any, known: frozenset[str]) -> bool:
    return isinstance(actor, dict) and actor.get("__typename") not in known


def _integrity_problems(*, pr: dict[str, Any]) -> list[str]:
    """Review-role entries that cannot be attributed or ordered.

    A deleted account reads back with a null author, so its objection
    would be dropped from the reviewer set; an undated word cannot be
    ordered against a yes, so it could never withdraw one (GH-2028).
    """
    problems: list[str] = []
    reviews = _submitted_reviews(pr=pr)
    thread_comments = _thread_comments(pr=pr)
    if any(not isinstance(reviewer, dict) for reviewer in _requested_users(pr=pr)):
        problems.append("a review request has no reviewer (deleted account?)")
    if any(_anonymous(review.get("author")) for review in reviews):
        problems.append("a review has no author (deleted account?)")
    if any(_anonymous(comment.get("author")) for comment in thread_comments):
        problems.append("a review thread comment has no author (deleted account?)")
    # A Mannequin or enterprise account is neither a counted reviewer nor a
    # bot, so its objection would silently drop out of the reviewer set.
    authors = [review.get("author") for review in reviews]
    authors.extend(comment.get("author") for comment in thread_comments)
    if any(_unknown_kind(actor=author, known=_AUTHOR_KINDS) for author in authors):
        problems.append("a review or thread comment author is neither a user nor a bot")
    if any(
        _unknown_kind(actor=reviewer, known=_REQUESTED_KINDS)
        for reviewer in _requested_users(pr=pr)
    ):
        problems.append("a review request names neither a user, a team nor a bot")
    if any(not review.get("submittedAt") for review in reviews):
        problems.append("a submitted review has no submission time")
    if any(not comment.get("createdAt") for comment in thread_comments):
        problems.append("a review thread comment has no creation time")
    if any(not comment.get("createdAt") for comment in connection_nodes(pr.get("comments"))):
        problems.append("a PR comment has no creation time")
    return problems


def _later_word(*, pr: dict[str, Any], login: str, since: str) -> bool:
    """Whether the reviewer said anything after ``since`` outside comments."""
    times = [
        str(review.get("submittedAt") or "")
        for review in _submitted_reviews(pr=pr)
        if _login(review.get("author")) == login
    ]
    times.extend(
        str(comment.get("createdAt") or "")
        for comment in _thread_comments(pr=pr)
        if _login(comment.get("author")) == login
    )
    # Timestamps carry whole seconds, so a word in the same second as the
    # yes cannot be ordered after it; it withdraws the yes all the same.
    return any(time >= since for time in times)


def _reviewer_row(
    *,
    login: str,
    pr: dict[str, Any],
    ask: Ask,
    standing: set[str],
) -> dict[str, Any]:
    row: dict[str, Any] = {"login": login, "standing": login in standing, "answer_url": None}
    if not row["standing"]:
        row["state"] = STATE_NO_STANDING
        return row
    answers = [
        comment
        for comment in connection_nodes(pr.get("comments"))
        if _login(comment.get("author")) == login
        and str(comment.get("createdAt") or "") > ask.created_at
    ]
    answers.sort(key=lambda comment: str(comment.get("createdAt") or ""))
    if not answers:
        row["state"] = STATE_SILENT
        return row
    answer = answers[-1]
    row["answer_url"] = answer.get("url")
    row["state"] = _answer_state(answer=answer, ask_number=ask.number)
    answered_at = str(answer.get("createdAt") or "")
    if row["state"] == STATE_YES and _later_word(pr=pr, login=login, since=answered_at):
        row["state"] = STATE_WITHDRAWN
    return row


def _answer_state(*, answer: dict[str, Any], ask_number: int) -> str:
    if _was_edited(comment=answer):
        return STATE_EDITED
    if not _is_user(answer.get("author")):
        return STATE_NO_STANDING
    if answer.get("authorAssociation") not in _TRUSTED_ASSOCIATIONS:
        return STATE_NO_STANDING
    return classify_answer(body=str(answer.get("body") or ""), ask_number=ask_number)


def _head(*, pr: dict[str, Any]) -> Head:
    head_sha = pr.get("headRefOid") or None
    commit = first_node(pr.get("commits")).get("commit") or {}
    if not head_sha or commit.get("oid") != head_sha:
        return Head(sha=head_sha, tree=None)
    return Head(sha=head_sha, tree=(commit.get("tree") or {}).get("oid") or None)


def _report(
    *,
    verdict: str,
    reasons: list[str],
    head: Head,
    ask: Ask | None = None,
    asks_seen: int = 0,
    reviewers: list[dict[str, Any]] | None = None,
    truncated: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "signed_off": verdict == VERDICT_SQUASH,
        "head_sha": head.sha,
        "head_tree": head.tree,
        "ask": None
        if ask is None
        else {
            "number": ask.number,
            "tree": ask.tree,
            "url": ask.url,
            "created_at": ask.created_at,
            "addressed": list(ask.addressed),
        },
        "asks_seen": asks_seen,
        "reviewers": reviewers or [],
        "truncated": truncated or [],
        "reasons": reasons,
    }


def _window_whole(*, container: Any, flag: str) -> bool:
    page_info = container.get("pageInfo") if isinstance(container, dict) else None
    return isinstance(page_info, dict) and page_info.get(flag) is False


def _truncated(*, pr: dict[str, Any]) -> list[str]:
    """Windows past 100 items, or not read at all — both hide answers."""
    truncated = [
        connection
        for connection, flag in _WINDOWS
        if not _window_whole(container=pr.get(connection), flag=flag)
    ]
    threads = connection_nodes(pr.get("reviewThreads"))
    if any(
        not _window_whole(container=thread.get("comments"), flag="hasNextPage")
        for thread in threads
    ):
        truncated.append("reviewThreads.comments")
    return truncated


def summarize(
    *,
    pr: dict[str, Any],
    local_head: str | None,
    local_tree: str | None,
) -> dict[str, Any]:
    """Fold one ``pullRequest`` node and the checkout's HEAD into a verdict."""
    head = _head(pr=pr)
    if not head.tree:
        return _report(
            verdict=VERDICT_UNDETERMINED,
            head=head,
            reasons=["cannot read the tree of the PR head commit"],
        )
    if not local_head or not local_tree:
        return _report(
            verdict=VERDICT_UNDETERMINED,
            head=head,
            reasons=["cannot read the checkout's HEAD"],
        )
    truncated = _truncated(pr=pr)
    if truncated:
        return _report(
            verdict=VERDICT_TRUNCATED,
            head=head,
            truncated=truncated,
            reasons=[
                f"{name}: more than 100 on this PR or not read, cannot read every answer"
                for name in truncated
            ],
        )
    pr_author = _login(pr.get("author"))
    if not pr_author:
        return _report(
            verdict=VERDICT_UNDETERMINED,
            head=head,
            reasons=["cannot read the PR author, so no ask can be trusted"],
        )
    asks, problems = _parse_asks(
        comments=connection_nodes(pr.get("comments")), pr_author=pr_author
    )
    asks_seen = len(asks)
    if not asks:
        return _report(
            verdict=VERDICT_AMBIGUOUS if problems else VERDICT_NO_ASK,
            reasons=problems or ["no squash-ask comment on this PR"],
            head=head,
        )
    numbering = _numbering_problem(asks=asks)
    if numbering:
        problems.append(numbering)
    problems.extend(_integrity_problems(pr=pr))
    ask = asks[-1]
    if problems:
        return _report(
            verdict=VERDICT_AMBIGUOUS,
            reasons=problems,
            head=head,
            ask=ask,
            asks_seen=asks_seen,
        )
    blocker = _ask_blocker(ask=ask, head=head, local_head=local_head, local_tree=local_tree)
    if blocker is not None:
        verdict, reason = blocker
        return _report(
            verdict=verdict,
            reasons=[reason],
            head=head,
            ask=ask,
            asks_seen=asks_seen,
        )
    return _verdict_for_ask(
        pr=pr,
        ask=ask,
        pr_author=pr_author,
        head=head,
        asks_seen=asks_seen,
    )


def _ask_blocker(
    *,
    ask: Ask,
    head: Head,
    local_head: str,
    local_tree: str,
) -> tuple[str, str] | None:
    if ask.tree != head.tree:
        return (
            VERDICT_STALE,
            f"ask {ask.number} named tree {ask.tree}, the PR head carries {head.tree}",
        )
    if local_tree != head.tree or local_head != head.sha:
        return (
            VERDICT_STALE,
            f"local HEAD {local_head} (tree {local_tree}) is not the PR head {head.sha}",
        )
    if not ask.addressed:
        return VERDICT_AMBIGUOUS, f"ask {ask.number} addresses no reviewer by login"
    return None


def _coverage_problems(*, pr: dict[str, Any], ask: Ask, reviewers: set[str]) -> list[str]:
    """Reviewers the ask cannot have heard from: left out, or a team."""
    problems: list[str] = []
    left_out = sorted(reviewers - set(ask.addressed))
    if left_out:
        problems.append(
            f"ask {ask.number} leaves out reviewers who must answer: {', '.join(left_out)}"
        )
    if _team_requested(pr=pr):
        problems.append("a team review request is pending, and a team cannot answer the ask")
    return problems


def _verdict_for_ask(
    *,
    pr: dict[str, Any],
    ask: Ask,
    pr_author: str,
    head: Head,
    asks_seen: int,
) -> dict[str, Any]:
    standing = _reviewer_logins(pr=pr, pr_author=pr_author)
    reviewers = [
        _reviewer_row(login=login, pr=pr, ask=ask, standing=standing) for login in ask.addressed
    ]
    coverage = _coverage_problems(pr=pr, ask=ask, reviewers=standing)
    reasons = coverage + [
        f"{row['login']}: {row['state']}" for row in reviewers if row["state"] != STATE_YES
    ]
    if not reasons:
        verdict = VERDICT_SQUASH
    elif coverage or any(row["state"] in _AMBIGUOUS_STATES for row in reviewers):
        verdict = VERDICT_AMBIGUOUS
    else:
        verdict = VERDICT_PENDING
    return _report(
        verdict=verdict,
        reasons=reasons,
        head=head,
        ask=ask,
        asks_seen=asks_seen,
        reviewers=reviewers,
    )


async def read_local_head(*, cwd: str | None) -> Result[tuple[str, str]]:
    """The checkout's ``HEAD`` commit and tree, read here rather than trusted."""
    result = await _gateway.async_run(
        args=["git", "rev-parse", "HEAD", "HEAD^{tree}"],
        cwd=cwd,
        timeout=30,
    )
    lines = result.stdout.split() if result.returncode == 0 else []
    if len(lines) != 2 or not all(_SHA_RE.fullmatch(line) for line in lines):
        return err(f"cannot read the checkout's HEAD: {result.stderr.strip() or 'no output'}")
    return ok((lines[0], lines[1]))


async def fetch_pull_request(*, ref: RepositoryRef, pr_number: int) -> Result[dict[str, Any]]:
    return await _gateway._graphql_pull_request(
        _query(owner=ref.owner, name=ref.name, pr_number=pr_number),
        ref=ref,
        pr_number=pr_number,
    )


@dataclass(frozen=True)
class RepoPermission:
    role_name: str
    permission: str

    @property
    def may_sign(self) -> bool:
        return self.role_name in _SIGNING_ROLES and self.permission in _SIGNING_PERMISSIONS


def parse_permission(*, raw: str, login: str) -> Result[RepoPermission]:
    """Read a collaborator-permission payload, refusing any shape doubt."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return err("permission read is not JSON")
    if not isinstance(payload, dict):
        return err("permission read is not an object")
    user = payload.get("user")
    if _login(user) != login:
        return err("permission read names another user")
    if not isinstance(user, dict) or user.get("type") != "User":
        return err("permission read is not for a user account")
    role_name = payload.get("role_name")
    permission = payload.get("permission")
    if not isinstance(role_name, str) or not isinstance(permission, str):
        return err("permission read lacks role_name or permission")
    return ok(RepoPermission(role_name=role_name.lower(), permission=permission.lower()))


def _safe_repo_part(*, part: str) -> bool:
    return bool(_REPO_PART_RE.fullmatch(part)) and part not in {".", ".."}


async def read_permission(*, ref: RepositoryRef, login: str) -> Result[RepoPermission]:
    """One reviewer's real repository permission (GH-2028)."""
    if not _LOGIN_RE.fullmatch(login):
        return err("login is not a GitHub login")
    if not all(_safe_repo_part(part=part) for part in (ref.owner, ref.name)):
        return err("repository owner or name is not path-safe")
    try:
        result = await _gateway._gh_api_raw(
            f"repos/{ref.owner}/{ref.name}/collaborators/{login}/permission",
            repo=str(ref),
            timeout=30,
        )
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
        return err(f"permission read could not run: {type(exc).__name__}")
    if result.returncode != 0:
        return err(f"permission read failed: {result.stderr.strip()[:200] or 'no output'}")
    return parse_permission(raw=result.stdout, login=login)


def apply_permissions(
    *,
    report: dict[str, Any],
    permissions: dict[str, Result[RepoPermission]],
) -> dict[str, Any]:
    """Downgrade a ``squash`` unless every reviewer may push (GH-2028)."""
    reasons: list[str] = []
    reviewers: list[dict[str, Any]] = []
    for row in report["reviewers"]:
        read = permissions.get(row["login"]) or err("permission not read")
        updated = {**row, "permission": None}
        if not isinstance(read, SuccessResult):
            updated["state"] = STATE_PERMISSION_UNREAD
            reasons.append(f"{row['login']}: {STATE_PERMISSION_UNREAD}: {read.error}")
        elif not read.value.may_sign:
            updated["permission"] = read.value.role_name
            updated["state"] = STATE_NO_PERMISSION
            reasons.append(f"{row['login']}: {STATE_NO_PERMISSION}: {read.value.role_name}")
        else:
            updated["permission"] = read.value.role_name
        reviewers.append(updated)
    if not reviewers:
        reasons.append("no reviewer to read a permission for")
    if not reasons:
        return {**report, "reviewers": reviewers}
    return {
        **report,
        "verdict": VERDICT_AMBIGUOUS,
        "signed_off": False,
        "reviewers": reviewers,
        "reasons": [*report["reasons"], *reasons],
    }


async def confirm_permissions(*, report: dict[str, Any], ref: RepositoryRef) -> dict[str, Any]:
    if report["verdict"] != VERDICT_SQUASH:
        return report
    logins = [row["login"] for row in report["reviewers"]]
    if len(logins) > MAX_PERMISSION_READS:
        return {
            **report,
            "verdict": VERDICT_AMBIGUOUS,
            "signed_off": False,
            "reasons": [
                *report["reasons"],
                f"ask addresses {len(logins)} reviewers, more than the "
                f"{MAX_PERMISSION_READS} whose permission is read",
            ],
        }
    permissions = {login: await read_permission(ref=ref, login=login) for login in logins}
    return apply_permissions(report=report, permissions=permissions)


def _fingerprint(*, report: dict[str, Any]) -> tuple[Any, ...]:
    return (
        report["verdict"],
        report["head_sha"],
        report["head_tree"],
        report["ask"],
        tuple(
            (row["login"], row["state"], row["standing"], row["answer_url"])
            for row in report["reviewers"]
        ),
    )


def recheck(*, first: dict[str, Any], second: dict[str, Any] | None) -> dict[str, Any]:
    """Keep a ``squash`` only if the PR read after the permission reads agrees.

    The permission reads take time after the first snapshot; a withdrawal
    or a new objection posted meanwhile must not be missed (GH-2028).
    """
    if second is not None and _fingerprint(report=first) == _fingerprint(report=second):
        return first
    reason = (
        "cannot re-read the PR after the permission reads"
        if second is None
        else "the PR changed while permissions were read"
    )
    return {
        **first,
        "verdict": VERDICT_AMBIGUOUS,
        "signed_off": False,
        "reasons": [*first["reasons"], reason],
    }


async def squash_answer_status(
    *,
    pr_number: int,
    repo: str | None = None,
    cwd: str | None = None,
) -> Result[dict[str, Any]]:
    repo_result = await _gateway._resolve_repo(repo)
    if isinstance(repo_result, ErrorResult):
        return repo_result
    ref = repo_result.value
    node = await fetch_pull_request(ref=ref, pr_number=pr_number)
    if not isinstance(node, SuccessResult):
        return node
    local = await read_local_head(cwd=cwd)
    local_head, local_tree = local.value if isinstance(local, SuccessResult) else (None, None)
    report = await confirm_permissions(
        report=summarize(pr=node.value, local_head=local_head, local_tree=local_tree),
        ref=ref,
    )
    if report["verdict"] == VERDICT_SQUASH:
        again = await fetch_pull_request(ref=ref, pr_number=pr_number)
        report = recheck(
            first=report,
            second=summarize(pr=again.value, local_head=local_head, local_tree=local_tree)
            if isinstance(again, SuccessResult)
            else None,
        )
    return ok(
        {
            "pr_number": pr_number,
            "repo": str(ref),
            "local_head": local_head,
            "local_tree": local_tree,
            **report,
        }
    )
