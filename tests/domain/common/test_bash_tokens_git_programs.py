"""GH-2010: git accepts any unique prefix of a long option, and its
transport options name a program to run."""

from __future__ import annotations

import pytest

from dev10x.core.domain.common.bash_tokens import git_exec_commands, split_tokens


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
