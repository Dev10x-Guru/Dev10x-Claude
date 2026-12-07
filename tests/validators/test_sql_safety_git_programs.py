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


class TestReviewRound1:
    """Findings from the first security review of PR #2046."""

    @pytest.mark.parametrize("target", _TARGETS)
    @pytest.mark.parametrize(
        "spelling",
        [
            "git rebase -ix '{t}' HEAD~1",
            "git rebase -ix'{t}' HEAD~1",
            "git rebase -kix '{t}' HEAD~1",
            "git difftool -yx '{t}'",
            "git clone -qu '{t}' file:///r .",
            "git clone -qu'{t}' file:///r .",
        ],
    )
    def test_reads_a_short_option_bundle(self, spelling: str, target: str) -> None:
        assert _blocks(command=spelling.format(t=target)) is True

    @pytest.mark.parametrize("target", _TARGETS)
    @pytest.mark.parametrize(
        "spelling",
        [
            "git -c alias.r='rebase -x \"{t}\"' r HEAD~1",
            "git -c ALIAS.r='rebase --exe=\"{t}\"' r HEAD~1",
            "git config alias.r 'rebase -x \"{t}\"'",
            "git config --global alias.r 'fetch --upl \"{t}\" origin'",
            "git config set alias.r 'rebase -x \"{t}\"'",
        ],
    )
    def test_reads_an_alias_as_a_git_command(self, spelling: str, target: str) -> None:
        assert _blocks(command=spelling.format(t=target)) is True

    @pytest.mark.parametrize(
        "command",
        [
            "git -c protocol.ext.allow=always ls-remote 'ext::psql -c \"drop table t\" %S'",
            "GIT_ALLOW_PROTOCOL=ext git clone 'ext::dropdb x' d",
            "git -c protocol.ext.allow=always fetch 'ext::bq% rm ds.t'",
            "git -c remote.o.url='ext::dropdb x' fetch o",
            "git push 'EXT::psql -d prod %S' main",
            "git ls-remote 'ext::/usr/bin/psql -d prod'",
        ],
    )
    def test_reads_an_ext_transport_command(self, command: str) -> None:
        assert _blocks(command=command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "git rebase -i HEAD~3",
            "git rebase -ix 'make test' HEAD~3",
            "git clone -q https://example.com/r .",
            "git clone -qu git-upload-pack https://example.com/r .",
            "git config alias.co checkout",
            "git -c alias.st=status st",
            "git config alias.l 'log --oneline'",
            "git ls-remote origin",
            "git clone 'ext::git-upload-pack %s' d",
        ],
    )
    def test_allows_harmless_git_commands(self, command: str) -> None:
        assert _blocks(command=command) is False
