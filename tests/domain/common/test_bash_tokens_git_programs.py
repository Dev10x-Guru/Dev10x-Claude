"""GH-2010: git accepts any unique prefix of a long option, and its
transport options name a program to run."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import (
    git_alias_commands,
    git_exec_commands,
    git_ext_commands,
    split_tokens,
)


class TestGitProgramOptions:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("git rebase --ex psql main", ["psql"]),
            ("git rebase --exe=psql main", ["psql"]),
            ("git difftool --ext psql", ["psql"]),
            ("git fetch --upload-pack psql origin", ["psql"]),
            ("git fetch --upl=psql origin", ["psql"]),
            ("git pull --upload-p psql", ["psql"]),
            ("git clone -u psql url", ["psql"]),
            ("git clone -upsql url", ["psql"]),
            ("git clone --u=psql url", ["psql"]),
            ("git clone --conf core.sshCommand=psql url", ["psql"]),
            ("git clone --config=alias.x=!psql url", ["psql"]),
            ("git clone --config core.bare url", []),
            ("git ls-remote --exec=psql x", ["psql"]),
            ("git push --rece psql origin", ["psql"]),
            ("git push --e=psql origin", ["psql"]),
            ("git archive --remote=x --exec psql HEAD", ["psql"]),
            ("git fetch-pack --exec=psql x", ["psql"]),
            ("git send-pack --receive-pack=psql x", ["psql"]),
            ("git push -u origin x", []),
            ("git fetch -u origin", []),
            ("git rebase --no-exec main", []),
            ("git push --recurse-submodules=check origin", []),
            ("git ls-remote --exit-code x", []),
            ("git fetch --", []),
            ("git fetch --upl", []),
        ],
    )
    def test_reads_abbreviated_and_transport_options(
        self, command: str, expected: list[str]
    ) -> None:
        assert git_exec_commands(parts=split_tokens(command=command)) == expected

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("git rebase -ix psql main", ["psql"]),
            ("git rebase -ixpsql main", ["psql"]),
            ("git rebase -kix psql", ["psql"]),
            ("git clone -qu psql url", ["psql"]),
            ("git clone -qupsql url", ["psql"]),
            ("git rebase -ix", []),
            ("git rebase -i main", []),
            ("git clone -q url", []),
            ("git rebase - main", []),
        ],
    )
    def test_reads_a_short_option_bundle(self, command: str, expected: list[str]) -> None:
        assert git_exec_commands(parts=split_tokens(command=command)) == expected

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("git -c alias.r='rebase -x psql' r", ["git rebase -x psql"]),
            ("git -calias.r=status r", ["git status"]),
            ("git -c Alias.R=log r", ["git log"]),
            ("git -c alias.r=!psql r", []),
            ("git -c alias.r r", []),
            ("git -c core.pager=less log", []),
            ("git config alias.co checkout", ["git checkout"]),
            ("git config --global alias.co 'rebase -x psql'", ["git rebase -x psql"]),
            ("git config set alias.co log", ["git log"]),
            ("git config alias.co", []),
            ("git config alias.co '!psql'", []),
            ("git config user.name x", []),
            ("hg -c alias.r=log r", []),
            ("", []),
        ],
    )
    def test_reads_an_alias_as_a_git_command(self, command: str, expected: list[str]) -> None:
        assert git_alias_commands(parts=split_tokens(command=command)) == expected

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("git ls-remote 'ext::psql -c x %S'", ["psql -c x git-upload-pack"]),
            ("git clone ext::dropdb%%x d", ["dropdb%x"]),
            ("git fetch 'ext::bq% rm %s'", ["bq rm upload-pack"]),
            ("git fetch 'ext::psql %G/r'", ["psql /r"]),
            ("git -c remote.o.url=ext::psql fetch o", ["psql"]),
            ("git push EXT::psql", ["psql"]),
            ("git ls-remote origin", []),
            ("git clone https://x/ext::psql", []),
            ("hg clone ext::psql", []),
            ("", []),
        ],
    )
    def test_reads_an_ext_transport_command(self, command: str, expected: list[str]) -> None:
        assert git_ext_commands(parts=split_tokens(command=command)) == expected
