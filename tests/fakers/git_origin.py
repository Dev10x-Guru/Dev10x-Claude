"""A real clone with an `origin` remote, for tests that measure against it."""

from __future__ import annotations

import subprocess
from pathlib import Path

FEATURE_BRANCH = "janusz/GH-2045/feature"


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=30)


def commit_file(*, repo: Path, name: str) -> None:
    (repo / name).write_text(name)
    _git("add", name, cwd=repo)
    _git("commit", "-m", name, cwd=repo)


def make_clone_on_empty_feature(*, root: Path) -> Path:
    origin = root / "origin.git"
    work = root / "work"
    _git("init", "--bare", "--initial-branch=develop", str(origin), cwd=root)
    _git("clone", str(origin), str(work), cwd=root)
    _git("config", "user.email", "t@example.com", cwd=work)
    _git("config", "user.name", "t", cwd=work)
    _git("checkout", "-b", "develop", cwd=work)
    commit_file(repo=work, name="base.txt")
    _git("push", "-u", "origin", "develop", cwd=work)
    _git("checkout", "-b", FEATURE_BRANCH, cwd=work)
    return work
