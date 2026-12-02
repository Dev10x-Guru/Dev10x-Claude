"""GH-2032: a stale post-checkout hook must not leave tracked files reverted.

GH-1299 fixed the shipped templates, but a hook installed from an older
template keeps living in ``.git/hooks``: it copies ``.claude/`` from the
main checkout over the new worktree, tracked files included. Whenever that
checkout lags the new branch, the worktree arrives with tracked rules
silently rolled back — and the first ``git status`` after a test run is
where a worker notices it.

The repos, hooks and worktrees here all live under ``tmp_path``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dev10x.core.subprocess_utils import parse_key_value_output

SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "plugins"
    / "coding"
    / "skills"
    / "git-worktree"
    / "scripts"
    / "create-worktree.sh"
)

_TIMEOUT_SECONDS = 60
STALE_INDEX = "| row | before the newer commit |\n"
CURRENT_INDEX = "| row | before the newer commit |\n| row | added by the newer commit |\n"
LOCAL_SETTINGS = '{"local": true}\n'

STALE_COPY_HOOK = """#!/bin/sh
if [ "$1" = "0000000000000000000000000000000000000000" ]; then
    mkdir -p .claude/rules
    cp "{origin}/.claude/rules/INDEX.md" .claude/rules/INDEX.md
    cp "{origin}/.claude/settings.local.json" .claude/settings.local.json
fi
"""

STALE_DELETE_HOOK = """#!/bin/sh
if [ "$1" = "0000000000000000000000000000000000000000" ]; then
    rm -f .claude/rules/INDEX.md
    cp "{origin}/.claude/settings.local.json" .claude/settings.local.json
fi
"""

STALE_STAGED_HOOK = """#!/bin/sh
if [ "$1" = "0000000000000000000000000000000000000000" ]; then
    mkdir -p .claude/rules
    cp "{origin}/.claude/rules/INDEX.md" .claude/rules/INDEX.md
    git add .claude/rules/INDEX.md
    cp "{origin}/.claude/settings.local.json" .claude/settings.local.json
fi
"""

BRANCH_SWITCHING_HOOK = """#!/bin/sh
if [ "$1" = "0000000000000000000000000000000000000000" ]; then
    mkdir -p .claude/rules
    cp "{origin}/.claude/rules/INDEX.md" .claude/rules/INDEX.md
    git checkout -q -b hijacked
fi
"""

CLEAN_HOOK = """#!/bin/sh
if [ "$1" = "0000000000000000000000000000000000000000" ]; then
    mkdir -p .claude
    cp "{origin}/.claude/settings.local.json" .claude/settings.local.json
fi
"""

DAMAGING_HOOKS = [
    pytest.param(STALE_COPY_HOOK, id="hook-copies-stale-tracked-file"),
    pytest.param(STALE_DELETE_HOOK, id="hook-deletes-tracked-file"),
    pytest.param(STALE_STAGED_HOOK, id="hook-stages-stale-tracked-file"),
]


@pytest.fixture(autouse=True)
def isolated_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=_TIMEOUT_SECONDS,
    ).stdout


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """Main checkout parked on ``develop``; ``newer`` adds an INDEX row."""
    root = tmp_path / "proj"
    (root / ".claude" / "rules").mkdir(parents=True)
    _git("init", "-q", "-b", "develop", cwd=root)
    _git("config", "user.email", "t@example.com", cwd=root)
    _git("config", "user.name", "Test", cwd=root)
    _git("config", "commit.gpgsign", "false", cwd=root)
    (root / ".gitignore").write_text(".claude/settings.local.json\n")
    (root / ".claude" / "rules" / "INDEX.md").write_text(STALE_INDEX)
    _git("add", "-A", cwd=root)
    _git("commit", "-q", "-m", "stale", cwd=root)
    _git("checkout", "-q", "-b", "newer", cwd=root)
    (root / ".claude" / "rules" / "INDEX.md").write_text(CURRENT_INDEX)
    _git("commit", "-q", "-am", "newer", cwd=root)
    _git("checkout", "-q", "develop", cwd=root)
    (root / ".claude" / "settings.local.json").write_text(LOCAL_SETTINGS)
    return root


def _install_hook(*, origin: Path, body: str) -> None:
    hook = origin / ".git" / "hooks" / "post-checkout"
    hook.write_text(body.format(origin=origin))
    hook.chmod(0o755)


def _create(*, origin: Path, worktree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), str(worktree), "dev/TICKET-1/slug", "newer"],
        cwd=origin,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    )


@pytest.mark.parametrize("hook", DAMAGING_HOOKS)
class TestStaleHookDamage:
    @pytest.fixture
    def created(
        self, hook: str, origin: Path, tmp_path: Path
    ) -> tuple[Path, subprocess.CompletedProcess[str]]:
        _install_hook(origin=origin, body=hook)
        worktree = tmp_path / ".worktrees" / "proj-1"
        return worktree, _create(origin=origin, worktree=worktree)

    def test_script_succeeds(self, created: tuple[Path, subprocess.CompletedProcess[str]]) -> None:
        assert created[1].returncode == 0, created[1].stderr

    def test_tracked_file_keeps_the_branch_version(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        worktree, _ = created

        assert (worktree / ".claude" / "rules" / "INDEX.md").read_text() == CURRENT_INDEX

    def test_worktree_has_no_tracked_changes(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        worktree, _ = created

        assert _git("status", "--porcelain", "--untracked-files=no", cwd=worktree) == ""

    def test_ignored_local_config_survives_the_restore(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        worktree, _ = created

        assert (worktree / ".claude" / "settings.local.json").read_text() == LOCAL_SETTINGS

    def test_warning_names_the_restored_file(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        assert ".claude/rules/INDEX.md" in created[1].stderr

    def test_warning_names_the_hook_to_refresh(
        self, origin: Path, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        assert str(origin / ".git" / "hooks" / "post-checkout") in created[1].stderr

    def test_mcp_payload_reports_the_restore(
        self, origin: Path, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        payload = parse_key_value_output(created[1].stdout)

        assert payload == {
            "restored_tracked_files": ".claude/rules/INDEX.md",
            "stale_post_checkout_hook": str(origin / ".git" / "hooks" / "post-checkout"),
        }


WIP = "uncommitted work in another checkout\n"
RELATIVE_WORKTREE = "rel-wt"


@pytest.fixture
def dirty_caller(tmp_path: Path) -> Path:
    """A different checkout, with uncommitted work, that runs the script.

    It holds a ``rel-wt`` directory, so a relative worktree path resolved
    against this CWD instead of REPO_ROOT would land inside this repo.
    """
    root = tmp_path / "caller"
    (root / RELATIVE_WORKTREE).mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=root)
    _git("config", "user.email", "t@example.com", cwd=root)
    _git("config", "user.name", "Test", cwd=root)
    _git("config", "commit.gpgsign", "false", cwd=root)
    (root / RELATIVE_WORKTREE / "work.txt").write_text("committed\n")
    _git("add", "-A", cwd=root)
    _git("commit", "-q", "-m", "caller", cwd=root)
    (root / RELATIVE_WORKTREE / "work.txt").write_text(WIP)
    return root


class TestRelativePathWithRepoRoot:
    @pytest.fixture
    def created(self, origin: Path, dirty_caller: Path) -> subprocess.CompletedProcess[str]:
        _install_hook(origin=origin, body=STALE_COPY_HOOK)
        return subprocess.run(
            [str(SCRIPT), RELATIVE_WORKTREE, "dev/TICKET-1/slug", "newer", str(origin)],
            cwd=dirty_caller,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )

    def test_script_succeeds(self, created: subprocess.CompletedProcess[str]) -> None:
        assert created.returncode == 0, created.stderr

    def test_callers_uncommitted_work_survives(
        self, dirty_caller: Path, created: subprocess.CompletedProcess[str]
    ) -> None:
        assert (dirty_caller / RELATIVE_WORKTREE / "work.txt").read_text() == WIP

    def test_worktree_under_repo_root_is_restored(
        self, origin: Path, created: subprocess.CompletedProcess[str]
    ) -> None:
        index = origin / RELATIVE_WORKTREE / ".claude" / "rules" / "INDEX.md"

        assert index.read_text() == CURRENT_INDEX


class TestBranchMismatch:
    @pytest.fixture
    def created(
        self, origin: Path, tmp_path: Path
    ) -> tuple[Path, subprocess.CompletedProcess[str]]:
        _install_hook(origin=origin, body=BRANCH_SWITCHING_HOOK)
        worktree = tmp_path / ".worktrees" / "proj-1"
        return worktree, _create(origin=origin, worktree=worktree)

    def test_script_succeeds(self, created: tuple[Path, subprocess.CompletedProcess[str]]) -> None:
        assert created[1].returncode == 0, created[1].stderr

    def test_nothing_is_restored(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        worktree, _ = created

        assert (worktree / ".claude" / "rules" / "INDEX.md").read_text() == STALE_INDEX

    def test_payload_reports_no_restore(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        assert "restored_tracked_files" not in parse_key_value_output(created[1].stdout)

    def test_warning_says_the_check_was_skipped(
        self, created: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        assert "skipped the tracked-file check" in created[1].stderr


class TestCleanHook:
    @pytest.fixture
    def created(self, origin: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
        _install_hook(origin=origin, body=CLEAN_HOOK)
        return _create(origin=origin, worktree=tmp_path / ".worktrees" / "proj-1")

    def test_script_succeeds(self, created: subprocess.CompletedProcess[str]) -> None:
        assert created.returncode == 0, created.stderr

    def test_no_restore_warning(self, created: subprocess.CompletedProcess[str]) -> None:
        assert "GH-2032" not in created.stderr
