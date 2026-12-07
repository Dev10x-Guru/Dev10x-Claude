"""GH-2010: git runs a program named by an abbreviated long option or a
transport option, and DX004 judges that program."""

from __future__ import annotations

import pytest

from dev10x.core.validators.sql_safety import SqlSafetyValidator
from tests.fakers import BashHookInputFaker

_TARGETS = [
    "ls; psql -d mydb",
    "ls; dropdb prod",
    "ls; bq rm -f ds.t",
]

_SPELLINGS = [
    "git rebase -x '{t}' main",
    "git rebase --exec '{t}' main",
    "git difftool --extcmd '{t}'",
    "git rebase --exe '{t}' main",
    "git rebase --ex='{t}' main",
    "git rebase --exe='{t}' main",
    "git difftool --ext '{t}'",
    "git difftool --extc='{t}'",
    "git fetch --upload-pack '{t}' origin",
    "git fetch --upl='{t}' origin",
    "git pull --upload-p '{t}' origin",
    "git clone -u '{t}' https://example.com/r",
    "git clone --upl='{t}' https://example.com/r",
    "git clone --conf 'core.sshCommand={t}' https://example.com/r",
    "git clone --config='core.sshCommand={t}' https://example.com/r",
    "git ls-remote --upl '{t}' origin",
    "git ls-remote --exec='{t}' origin",
    "git ls-remote --exe '{t}' origin",
    "git push --receive-pack='{t}' origin x",
    "git push --rece '{t}' origin x",
    "git push --exec '{t}' origin x",
    "git push --e='{t}' origin x",
    "git archive --remote=origin --exec='{t}' HEAD",
    "git fetch-pack --upload-pack='{t}' origin",
    "git send-pack --receive-pack='{t}' origin",
    "git -C /tmp/r fetch --upl='{t}' origin",
]


def _blocks(*, command: str) -> bool:
    validator = SqlSafetyValidator()
    inp = BashHookInputFaker.build(command=command)
    return validator.should_run(inp=inp) and validator.validate(inp=inp) is not None


class TestGitProgramOptions:
    @pytest.mark.parametrize("target", _TARGETS)
    @pytest.mark.parametrize("spelling", _SPELLINGS)
    def test_blocks_the_program_an_option_names(self, spelling: str, target: str) -> None:
        assert _blocks(command=spelling.format(t=target)) is True

    @pytest.mark.parametrize(
        "command",
        [
            "git rebase --exec 'make test' main",
            "git rebase --exe 'make test' main",
            "git rebase --edit-todo",
            "git rebase --no-exec main",
            "git fetch origin",
            "git fetch --update-shallow origin",
            "git push -u origin x",
            "git push --recurse-submodules=check origin x",
            "git push --receive-pack=git-receive-pack origin x",
            "git archive HEAD",
            "git archive --remote=origin --exec=git-upload-archive HEAD",
            "git clone https://example.com/r",
            "git clone --config core.autocrlf=false https://example.com/r",
            "git ls-remote --exit-code origin",
            "git difftool --extcmd 'diff -u'",
        ],
    )
    def test_allows_harmless_git_commands(self, command: str) -> None:
        assert _blocks(command=command) is False
