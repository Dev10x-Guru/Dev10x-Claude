"""Tests for ExecutionSafetyValidator."""

from __future__ import annotations

from pathlib import Path

import pytest

from dev10x.core.validators.execution_safety import (
    INPLACE_EDIT_MSG,
    PYTHON3_INLINE_MSG,
    SHELL_INTERP_MSG,
    SHELL_WRITE_MSG,
    TOO_COMPLEX_MSG,
    ExecutionSafetyValidator,
)
from tests.fakers import BashHookInputFaker
from tests.work_reference import WORK_FACTOR, timed_against_reference


def _make_input(*, command: str) -> BashHookInputFaker:
    return BashHookInputFaker.build(
        command=command,
    )


class TestShellWrites:
    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            "cat > /tmp/file.txt",
            "cat << EOF > /tmp/file.txt",
            "echo hello > /tmp/file.txt",
            "echo hello >> /tmp/file.txt",
            "printf '%s' hello > /tmp/file.txt",
        ],
    )
    def test_blocks_shell_write_redirects(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert "Write/Edit tool" in result.message

    def test_allows_cat_without_redirect(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="cat /tmp/file.txt")
        result = validator.validate(inp=inp)
        assert result is None

    def test_steer_points_at_mktmp_mcp_tool_not_shell_fallback(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # GH-1318: the steer must send a Bash-capable agent toward the
        # mktmp MCP tool, never the mktmp.sh fallback the crew-worker
        # fatal-shapes list bans (that fallback is itself a prompt risk).
        inp = _make_input(command="echo hello > /tmp/file.txt")
        result = validator.validate(inp=inp)
        assert result is not None
        assert "mcp__plugin_dev10x_cli__mktmp" in result.message
        assert "mktmp.sh" not in result.message
        assert result.message == SHELL_WRITE_MSG

    @pytest.mark.parametrize(
        "command",
        [
            # `-printf` is a find primary writing to stdout, not a shell
            # write — with or without a stderr redirect beside it (GH-1087).
            r"find /tmp/evidence -name '*.webm' -printf '%p\t%s bytes\n'",
            r"find /tmp/evidence -name '*.webm' -printf '%p\t%s\n' 2>/dev/null",
            r"find . -type f -fprintf /dev/stdout '%p\n'",
        ],
    )
    def test_allows_find_printf_primary(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        assert validator.validate(inp=inp) is None

    def test_still_blocks_a_real_printf_redirect_after_find(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        inp = _make_input(command="find . -name '*.py' | printf '%s' > /tmp/out.txt")
        result = validator.validate(inp=inp)
        assert result is not None
        assert "Write/Edit tool" in result.message

    @pytest.mark.parametrize(
        "command",
        [
            # A write verb appearing as an ARGUMENT is not a shell write:
            # only command position counts (GH-1087).
            "ls cat > /tmp/out.txt",
            "wc -l echo > /tmp/out.txt",
            "grep -r printf src > /tmp/out.txt",
        ],
    )
    def test_allows_a_write_verb_used_as_an_argument(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        # Note these DO redirect — but the redirect belongs to ls/wc/grep,
        # which are read-only commands, not to cat/echo/printf.
        assert validator.validate(inp=_make_input(command=command)) is None

    @pytest.mark.parametrize(
        "command",
        [
            "/bin/echo hello > /tmp/file.txt",
            "cat /tmp/a | cat > /tmp/b",
            "FOO=bar printf '%s' hi > /tmp/file.txt",
            "echo hello>/tmp/file.txt",
            "cat <<EOF",
            "sh -c 'true' $(printf '%s' x > /tmp/f)",
        ],
    )
    def test_blocks_shell_writes_in_command_position(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        assert validator.validate(inp=_make_input(command=command)) is not None

    @pytest.mark.parametrize(
        "command",
        [
            # GH-1816: the redirect sits on the group, not on the verb.
            "{ echo hi; } > src/x.py",
            "(cat a b) > out.py",
            "{ printf x; } >> f",
            "( echo hi ) 2>/dev/null > f",
            "{ { echo hi; } 2>/dev/null; } > f",
            "{ true; echo hi; } > f",
            "(echo hi)>f",
            "{ echo hi; '}'; } > f",
            "{ echo hi; case x in x) :;; esac; } > f",
            "echo $(date) > f",
            "cd x && { echo hi; } > f",
            "( echo hi; case x in x) :;; esac ) > f",
            "( case x in a|b) echo hi;; esac ) > f",
            "( case x in\n x) echo hi;; esac ) > f",
            "(echo hi; 'case') > f",
            "cat <(true) > f",
            "cat < $(true) > f",
            "echo $(date) more > f",
            "echo $(a) $(b) > f",
            "(echo $(date) case) > f",
            "cat < <(a) > f",
            # GH-1876: the scanner emits substitution openers, backticks
            # included, so the redirect lands on the command holding them.
            "echo `date` > f",
            "echo `a` more > f",
            "echo $(a $(b)) > f",
            "echo > >(a) > f",
            "echo $((1+2)) > f",
            # GH-1876: a compound command carries its redirect inward.
            "if true; then echo hi; fi > f",
            "while true; do echo hi; done > f",
            "until false; do printf x; done >> f",
            "for x in a b; do echo $x; done > f",
            "case x in a) echo hi;; esac > f",
            "for x in a; do if true; then cat; fi; done > f",
            "case x in a) echo hi;; if) :;; esac > f",
            "case x in\n  a) ls ;;\n  if) echo hi ;;\nesac > f",
            "case x in a|if) echo hi;; esac > f",
            "case x in a) :;& fi) echo hi;; esac > f",
            "$(true) echo hi > f",
            "$(:)echo hi > f",
            "> o$(x) echo hi",
        ],
    )
    def test_blocks_a_write_redirected_on_a_command_group(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        assert validator.validate(inp=_make_input(command=command)) is not None

    @pytest.mark.parametrize(
        "command",
        [
            # A group redirect counts like a bare one: only a write verb
            # inside the group makes it a shell write (GH-1816).
            "{ ls; } 2>/dev/null",
            "( ls -la ) > f",
            "{ git status; git diff; } > out.txt",
            "{ echo hi; } < f",
            "ls $(cat a) > f",
            "grep x $(cat list) > out",
            "{ ls cat; } > f",
            "{ echo hi; } ; > f",
            "ls <(true) > f",
            "( case x in x) ls;; esac ) > f",
            "echo $(a); { ls; } c > f",
            "ls `cat a` > f",
            "if true; then ls; fi > f",
            "for x in a; do ls $x; done > f",
            "if true; then echo hi; fi; ls > f",
        ],
    )
    def test_allows_a_group_redirect_without_a_write_verb(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None


class TestPython3Inline:
    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    def test_blocks_python3_c(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command='python3 -c "print(1)"')
        result = validator.validate(inp=inp)
        assert result is not None
        assert "python3" in result.message.lower()

    def test_allows_python3_module(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="python3 -m json.tool input.json")
        result = validator.validate(inp=inp)
        assert result is None

    def test_allows_approved_path(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="python3 ~/.claude/tools/script.py")
        result = validator.validate(inp=inp)
        assert result is None

    def test_blocks_untrusted_abs_path(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="python3 /tmp/malicious.py")
        result = validator.validate(inp=inp)
        assert result is not None

    def test_allows_relative_path(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="python3 manage.py runserver")
        result = validator.validate(inp=inp)
        assert result is None


class TestPythonInlineAcrossNamesAndLaunchers:
    """GH-1630: every python name and launcher, not only a literal python3."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            'python -c "print(1)"',
            'python3.12 -c "print(1)"',
            '/usr/bin/python3 -c "print(1)"',
            'uv run python -c "print(1)"',
            'uv run --script python -c "print(1)"',
            'uv --project apps/api run python -c "print(1)"',
            'uv --directory apps/api run python -c "print(1)"',
            'uv run --with requests python -c "print(1)"',
            'uv run --python=3.12 python3 -c "print(1)"',
            'uv run -- python -c "print(1)"',
            'uvx python -c "print(1)"',
            'uvx python@3.12 -c "print(1)"',
            'uvx --from foo python -c "print(1)"',
            'poetry run python -c "print(1)"',
            'pipenv run python -c "print(1)"',
            "uv tool run python -c 'print(1)'",
            "uv --color always run python -c 'print(1)'",
            "uv run --upgrade-package x python -c 'print(1)'",
            "uv run --prerelease allow python -c 'print(1)'",
            "poetry -P apps/api run python -c 'print(1)'",
            "uv run -q python -c 'print(1)'",
            "uv --offline run python -c 'print(1)'",
            "python3 -Ic 'import os'",
            "python -IEc 'import os'",
            "uv run python -Ic 'import os'",
            "python -cprint(1)",
            "uv run python -c 'import os' -m",
            "python -W ignore -c 'import os'",
            "python -- -",
            "timeout 30 uv run python -c 'import os'",
            "env python -c 'import os'",
            "nice -n 5 python3 -c 'import os'",
            "exec python -c 'import os'",
            "nohup uv run python -c 'import os' &",
            "uv run python - < script.py",
            "cat script.py | uv run python",
            "uv run python <<'PY'\nprint(1)\nPY",
            "FOO=1 uv run python -c 'print(1)'",
            "python /tmp/malicious.py",
            "$'\\160ython3' -c 'import os'",
        ],
    )
    def test_blocks_inline_python(self, validator: ExecutionSafetyValidator, command: str) -> None:
        result = validator.validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "python script.py",
            "python -m pytest",
            "uv run pytest",
            "uv run python -m pytest tests/",
            "uv run python manage.py migrate",
            "uv run --script /tmp/Dev10x/tool.py",
            "uvx ruff check .",
            "poetry run pytest",
            "uv pip install python-dotenv",
            "rg -n python src",
            "uv --project python run pytest",
            "uv run --frozen pytest -k python",
            "uv tool run ruff check .",
            "uv python install 3.12",
            "uv run python tools/report.py -c config.yaml",
            "python manage.py shell -c x",
            "uv run python convert.py -",
            "python -m pytest -c pytest.ini",
            "python -Wignore -m pytest",
            "python -X dev script.py",
            "python --version",
            "python -u",
            "python -- script.py",
            "python --",
            "uv run --project python",
            "env | grep python",
        ],
    )
    def test_allows_non_inline_python(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None

    def test_unparseable_launcher_form_fails_closed(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        result = validator.validate(inp=_make_input(command="uv run python -c 'print(\"x)"))

        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG

    def test_steer_names_mktmp(self, validator: ExecutionSafetyValidator) -> None:
        result = validator.validate(inp=_make_input(command='python -c "1"'))

        assert result is not None
        assert "mcp__plugin_dev10x_cli__mktmp" in result.message

    def test_launcher_with_trailing_options_only_is_not_python(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        assert validator.validate(inp=_make_input(command="uv run --project")) is None


class TestLauncherRegexStopsAtFirstPositional:
    """GH-1733 (a): the whole-command regexes must not read an argument as
    the interpreter. Only launcher OPTIONS may sit between the launcher and
    python; the first positional is the program the launcher runs."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            "uv run pytest -k python <<'EOF'\nx\nEOF",
            "poetry run alembic --name python <<EOF\nx\nEOF",
            "uvx cowsay python <<<'hi'",
            'uv run pytest -k python "unbalanced',
            "uv run mytool tests/python/x 'unbalanced",
        ],
    )
    def test_allows_python_named_as_an_argument(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None

    @pytest.mark.parametrize(
        "command",
        [
            "uv run --with requests python <<'PY'\nprint(1)\nPY",
            "uv --project apps/api run python3 <<<'print(1)'",
            'uv --project "my dir" run python <<PY\nprint(1)\nPY',
            "poetry -P apps/api run python <<PY\nprint(1)\nPY",
            "uv run --directory my\\ dir python <<PY\nprint(1)\nPY",
            "uv --project apps/api run python -c 'print(\"x)",
            "uv run --frozen python -c 'print(\"x)",
            "uvx --from foo python -c 'print(\"x)",
        ],
    )
    def test_still_blocks_python_after_launcher_options(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        result = validator.validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG


class TestInplaceEdit:
    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    # --- Positive cases: in-place edits that must be blocked ---

    @pytest.mark.parametrize(
        "command",
        [
            # sed -i basic forms
            "sed -i 's/a/b/' file.txt",
            "sed -i.bak 's/a/b/' file.txt",
            # Combined short flags containing 'i'
            "sed -ni 's/a/b/' file.txt",
            "sed -in 's/a/b/' file.txt",
            "sed -in.bak 's/a/b/' file.txt",
            "sed -i.bak -e 's/a/b/' file.txt",
            # perl -i forms
            "perl -i -pe 's/a/b/' file.txt",
            "perl -pi -e 's/a/b/' file.txt",
            "perl -pi.bak -e 's/a/b/' file.txt",
            "perl -i.bak -pe 's/a/b/' file.txt",
            # gawk -i inplace
            "gawk -i inplace '{print}' file.txt",
            "awk -i inplace '{print}' file.txt",
            # dd of= writing to a real file
            "dd if=/dev/urandom of=/tmp/file.bin bs=1M count=1",
            "dd if=input.img of=output.img",
        ],
    )
    def test_blocks_inplace_edit(self, validator: ExecutionSafetyValidator, command: str) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == INPLACE_EDIT_MSG

    def test_blocks_inplace_edit_in_pipeline(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="cat file.txt | sed -i 's/a/b/' -")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == INPLACE_EDIT_MSG

    def test_blocks_env_prefix_stripped_sed(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="FOO=1 sed -i 's/a/b/' file.txt")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == INPLACE_EDIT_MSG

    def test_blocks_env_prefix_stripped_perl(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="LC_ALL=C perl -pi -e 's/foo/bar/' file.txt")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == INPLACE_EDIT_MSG

    # --- Negative cases: read-only / stdout forms that must NOT be flagged ---

    @pytest.mark.parametrize(
        "command",
        [
            # sed read-only
            "sed -n '1,5p' file.txt",
            "sed 's/a/b/' file.txt",
            "sed -e 's/a/b/' file.txt",
            "sed -E 's/a/b/' file.txt",
            # perl without -i
            "perl -ne 'print if /foo/' file.txt",
            "perl -pe 's/a/b/' file.txt",
            # awk without -i inplace
            "awk '{print}' file.txt",
            "awk -F, '{print $1}' file.txt",
            # gawk -i with something other than 'inplace'
            "gawk -i other_extension.awk '{print}' file.txt",
            # dd with no of= at all
            "dd if=/dev/zero bs=512 count=1",
            # dd of= pointing to /dev/null
            "dd if=/dev/zero of=/dev/null bs=1M count=1",
            # dd of= pointing to /dev/stdout
            "dd if=/dev/zero of=/dev/stdout bs=512 count=1",
        ],
    )
    def test_allows_readonly_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is None

    def test_blocks_on_unbalanced_quotes(self, validator: ExecutionSafetyValidator) -> None:
        """GH-1798: an untokenizable in-place edit fails closed."""
        inp = _make_input(command="sed -i 's/a/b")
        result = validator.validate(inp=inp)
        assert result is not None

    def test_allows_non_inplace_command_in_pipeline(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # A pipeline where neither segment is an in-place editor
        inp = _make_input(command="grep foo file.txt | sort")
        result = validator.validate(inp=inp)
        assert result is None

    def test_allows_empty_segment_after_env_strip(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # ENV=val alone (after stripping yields empty parts) in a pipeline segment
        inp = _make_input(command="grep foo file.txt | LC_ALL=C")
        result = validator.validate(inp=inp)
        assert result is None


class TestInplaceEditHelpers:
    """Unit tests for module-level helpers in execution_safety."""

    def test_has_inplace_flag_returns_false_for_unknown_cmd(self) -> None:
        from dev10x.core.validators.execution_safety import _has_inplace_flag

        assert _has_inplace_flag(argv=["-i", "file.txt"], cmd="unknown") is False

    def test_should_run_always_true(self) -> None:
        validator = ExecutionSafetyValidator()
        inp = _make_input(command="ls")
        assert validator.should_run(inp=inp) is True


class TestPython3InlineEdgeCases:
    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    def test_unbalanced_quotes_in_python3_check_fails_closed(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # GH-687: an unparseable command naming python3 is suspicious, not
        # safe. shlex.split raises ValueError → fail closed (was: returns None).
        inp = _make_input(command="python3 -c 'print(\"hello)")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG

    def test_python3_as_argument_not_command_returns_none(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # python3 appears in the string but the actual command is something else
        inp = _make_input(command="echo python3 rocks")
        result = validator.validate(inp=inp)
        assert result is None


class TestShellInterpreter:
    """GH-469: bash/sh/zsh are siblings of python3 in the interpreter guard."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    # --- Positive cases: untrusted/inline shell execution must be blocked ---

    @pytest.mark.parametrize(
        "command",
        [
            "bash /tmp/x.sh",
            "sh /tmp/x.sh",
            "zsh /tmp/x.sh",
            "bash /tmp/classify_branches.sh",
        ],
    )
    def test_blocks_untrusted_abs_script(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "bash -c 'rm -rf /tmp/x'",
            "sh -c 'echo hi'",
            "zsh -c 'print hi'",
        ],
    )
    def test_blocks_inline_c(self, validator: ExecutionSafetyValidator, command: str) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    def test_blocks_env_prefix_stripped_bash(self, validator: ExecutionSafetyValidator) -> None:
        inp = _make_input(command="FOO=1 bash /tmp/x.sh")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    # --- Negative cases: approved / relative forms must NOT be flagged ---

    @pytest.mark.parametrize(
        "command",
        [
            "bash ~/.claude/tools/x.sh",
            "bash ~/.claude/skills/foo/run.sh",
            "bash ~/.claude/hooks/h.sh",
            "bash /tmp/Dev10x/x.sh",
            "sh /tmp/Dev10x/setup.sh",
            "zsh /tmp/Dev10x/run.zsh",
            "bash ./build.sh",
            "bash build.sh",
        ],
    )
    def test_allows_approved_and_relative(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is None

    def test_unbalanced_quotes_fails_closed(self, validator: ExecutionSafetyValidator) -> None:
        # GH-687: fail closed when shlex cannot parse a command naming a shell.
        inp = _make_input(command="bash -c 'echo hi")
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    def test_interpreter_as_argument_returns_none(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # 'bash' appears only as an argument, not the command
        inp = _make_input(command="echo bash /tmp/x.sh")
        result = validator.validate(inp=inp)
        assert result is None

    def test_dev10x_tmp_not_approved_for_python3(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # /tmp/Dev10x/ is a shell-only carve-out; python3 keeps the narrow set
        inp = _make_input(command="python3 /tmp/Dev10x/x.py")
        result = validator.validate(inp=inp)
        assert result is not None


class TestScriptInsideWorkingTree:
    """GH-1683: an absolute path into the caller's own tree is not untrusted."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.fixture()
    def worktree(self, tmp_path):
        tree = tmp_path / "worktree"
        (tree / "scripts").mkdir(parents=True)
        return tree

    @pytest.mark.parametrize(
        "template",
        [
            "bash {tree}/scripts/x.sh",
            "sh {tree}/scripts/x.sh",
            "python3 {tree}/scripts/x.py",
            "bash {tree}/scripts/../scripts/x.sh",
        ],
    )
    def test_allows_absolute_script_inside_cwd(
        self,
        validator: ExecutionSafetyValidator,
        worktree,
        template: str,
    ) -> None:
        inp = BashHookInputFaker.build(command=template.format(tree=worktree), cwd=str(worktree))

        assert validator.validate(inp=inp) is None

    @pytest.mark.parametrize(
        "template",
        [
            "bash {tree}/../outside.sh",
            "bash {tree}/scripts/../../outside.sh",
            "bash {tree}-sibling/x.sh",
            "bash /tmp/x.sh",
        ],
    )
    def test_blocks_escape_out_of_cwd(
        self,
        validator: ExecutionSafetyValidator,
        worktree,
        template: str,
    ) -> None:
        inp = BashHookInputFaker.build(command=template.format(tree=worktree), cwd=str(worktree))

        result = validator.validate(inp=inp)

        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    def test_symlink_out_of_cwd_is_blocked(
        self,
        validator: ExecutionSafetyValidator,
        worktree,
        tmp_path,
    ) -> None:
        outside = tmp_path / "outside.sh"
        outside.write_text("")
        (worktree / "scripts" / "link.sh").symlink_to(outside)
        inp = BashHookInputFaker.build(
            command=f"bash {worktree}/scripts/link.sh",
            cwd=str(worktree),
        )

        assert validator.validate(inp=inp) is not None

    def test_unresolvable_path_fails_closed(
        self,
        validator: ExecutionSafetyValidator,
        worktree,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _raise(*_args: object, **_kwargs: object) -> None:
            raise OSError("loop")

        monkeypatch.setattr(Path, "resolve", _raise)
        inp = BashHookInputFaker.build(
            command=f"bash {worktree}/scripts/x.sh",
            cwd=str(worktree),
        )

        assert validator.validate(inp=inp) is not None

    @pytest.mark.parametrize("cwd", ["", "/"])
    def test_abstains_without_a_meaningful_cwd(
        self,
        validator: ExecutionSafetyValidator,
        worktree,
        cwd: str,
    ) -> None:
        inp = BashHookInputFaker.build(command=f"bash {worktree}/scripts/x.sh", cwd=cwd)

        assert validator.validate(inp=inp) is not None


class TestInterpreterStdinBypass:
    """GH-687: scripts delivered via stdin must be blocked like inline -c."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            "python3 << 'PY'\nimport os\nPY",  # heredoc
            "python3 <<-PY\nimport os\nPY",  # dash-heredoc
            "python3 <<< 'import os'",  # here-string
            "FOO=1 python3 <<EOF\nimport os\nEOF",  # env-prefixed heredoc
            "python3 << 'PY'\nx = a | b\nPY",  # heredoc body contains a pipe
            "python3 -",  # bare dash reads program from stdin
            "echo 'import os' | python3",  # pipe-fed, no script arg
        ],
    )
    def test_blocks_python3_stdin_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "bash << 'SH'\nrm -rf /tmp/x\nSH",  # heredoc
            "sh -s",  # -s reads the script from stdin
            "bash -",  # bare dash
            "zsh <<< 'print hi'",  # here-string
            "echo 'rm -rf /' | sh",  # pipe-fed, no script arg
        ],
    )
    def test_blocks_shell_stdin_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "cat data.json | python3 -m json.tool",  # -m module, piped — allowed
            "cat input.txt | python3 process.py",  # relative script arg — allowed
            "python3 -s manage.py runserver",  # python3 -s is a site-flag, not stdin
        ],
    )
    def test_allows_legit_piped_and_site_flag_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is None

    def test_node_stdin_is_scoped_out(self, validator: ExecutionSafetyValidator) -> None:
        # node/ruby/perl never had the inline `-c`/`-e` guard, so their stdin
        # channel is intentionally out of scope for GH-687 (tracked separately).
        inp = _make_input(command="echo 'console.log(1)' | node")
        result = validator.validate(inp=inp)
        assert result is None

    def test_bare_interpreter_repl_is_allowed(self, validator: ExecutionSafetyValidator) -> None:
        # A bare interpreter in the first segment is an interactive REPL with
        # no piped stdin — not a script smuggle.
        inp = _make_input(command="python3")
        result = validator.validate(inp=inp)
        assert result is None

    def test_substring_match_does_not_fail_closed(
        self, validator: ExecutionSafetyValidator
    ) -> None:
        # `gosh` merely contains the substring `sh`; an unparseable command
        # that does not name an interpreter as a whole word must not fail
        # closed (the word-boundary guard prevents a false block).
        inp = _make_input(command="gosh -c 'unterminated")
        result = validator.validate(inp=inp)
        assert result is None


class TestInterpreterInCommandSubstitution:
    """GH-986: `$(...)` and backticks open a command position too.

    The separator classes admitted `|`, `;`, `&`, newline (and `(` for
    the fail-closed path) but not `` ` `` — and `$(` only reached the
    fail-closed path. Command substitution is a command position: the
    interpreter that runs inside one executes exactly as it would at the
    start of the line, so the guard must treat it the same way.
    """

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            "echo $(python3 << 'PY'\nimport os\nPY\n)",  # heredoc in $( )
            "echo `python3 << 'PY'\nimport os\nPY`",  # heredoc in backticks
            "out=$(python3 <<< 'import os')",  # here-string in $( )
            "out=`python3 <<< 'import os'`",  # here-string in backticks
            "echo $(FOO=1 python3 <<EOF\nimport os\nEOF\n)",  # env-prefixed
            "echo $(python3 -c 'import os')",  # inline -c in $( )
            "echo `python3 -c 'import os'`",  # inline -c in backticks
        ],
    )
    def test_blocks_python3_substitution_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == PYTHON3_INLINE_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "echo $(bash << 'SH'\nrm -rf /tmp/x\nSH\n)",  # heredoc in $( )
            "echo `bash << 'SH'\nrm -rf /tmp/x\nSH`",  # heredoc in backticks
            "out=$(zsh <<< 'print hi')",  # here-string in $( )
            "out=`sh <<< 'rm -rf /'`",  # here-string in backticks
            "echo `bash -c 'rm -rf /tmp/x'`",  # inline -c in backticks
            "echo $(bash -c 'rm -rf /tmp/x')",  # inline -c in $( )
            "out=$(sh -c 'id')",  # inline -c, assignment form
        ],
    )
    def test_blocks_shell_substitution_forms(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG

    @pytest.mark.parametrize(
        "command",
        [
            # A nested substitution must not truncate its parent: a regex
            # body pattern stops at the inner `(` and hands back only
            # `echo x`, letting the outer `python3 -c` through.
            'echo $(python3 -c "$(echo x)")',
            "echo $(echo `bash -c 'rm -rf /tmp/x'`)",  # backtick inside $( )
            "echo `echo $(python3 -c 'import os')`",  # $( ) inside backticks
        ],
    )
    def test_blocks_interpreters_in_nested_substitutions(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None

    @pytest.mark.parametrize(
        "command",
        [
            "echo $(cat notes.txt)",  # read-only utility in $( )
            "echo `cat notes.txt`",  # read-only utility in backticks
            "files=$(ls bin/tachyon-env.sh)",  # `.sh` is an argument, not a run
            "echo `grep -c python3 setup.cfg`",  # interpreter named as a string
        ],
    )
    def test_allows_read_only_utilities_in_substitution(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is None


class TestReadOnlyUtilityWithShellScriptArgument:
    """GH-971 F1: a `.sh` ARGUMENT is a read target, not an interpreter."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            # An alternation `|` splits the pipeline mid-quote, shlex then
            # fails on the unbalanced quote, and the fail-closed fallback
            # used to match the `sh` in the FILENAME.
            "grep -n -E 'foo|bar' bin/tachyon-env.sh",
            "rg -e 'a|b' scripts/deploy.sh",
            "head -n 20 bin/setup.sh",
            "wc -l /usr/local/bin/release.sh",
            "grep -c 'x|y' ~/.local/bin/env.zsh",
        ],
    )
    def test_read_only_utility_reading_a_shell_script_is_allowed(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        assert validator.validate(inp=inp) is None

    @pytest.mark.parametrize(
        "command",
        [
            # Still fail closed when the interpreter IS the command.
            "bash -c 'echo a|b",
            "FOO=1 sh -c 'echo a|b",
            "/bin/sh -c 'echo a|b",
            "grep x file.txt | sh -c 'echo a|b",
        ],
    )
    def test_unparseable_command_position_interpreter_still_blocks(
        self, validator: ExecutionSafetyValidator, command: str
    ) -> None:
        inp = _make_input(command=command)
        result = validator.validate(inp=inp)
        assert result is not None
        assert result.message == SHELL_INTERP_MSG


class TestEveryOperatorAndRunner:
    """GH-1773/GH-1774: chaining or a runner must not hide the command."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        ("command", "message"),
        [
            ("true;python -c 'x'", PYTHON3_INLINE_MSG),
            ("true & python -c 'x'", PYTHON3_INLINE_MSG),
            ("true\npython -c 'x'", PYTHON3_INLINE_MSG),
            ("(python -c 'x')", PYTHON3_INLINE_MSG),
            ("true # note\npython -c 'x'", PYTHON3_INLINE_MSG),
            ("sudo python -c 'x'", PYTHON3_INLINE_MSG),
            ("sudo -iu app python -c 'x'", PYTHON3_INLINE_MSG),
            ("echo f | xargs python -c 'x'", PYTHON3_INLINE_MSG),
            ("ssh host 'python -c x'", PYTHON3_INLINE_MSG),
            ("su app -c 'bash -c x'", SHELL_INTERP_MSG),
            ("docker exec c sh -c 'x'", SHELL_INTERP_MSG),
            ("kubectl exec p -- bash -c x", SHELL_INTERP_MSG),
            ("true;sed -i s/a/b/ f", INPLACE_EDIT_MSG),
            ("find . -name '*.py' -exec sed -i s/a/b/ {} \\;", INPLACE_EDIT_MSG),
            ("echo $(true; perl -pi -e s/a/b/ f)", INPLACE_EDIT_MSG),
            ("true;dd if=/dev/zero of=f", INPLACE_EDIT_MSG),
            ("true;echo x > f", SHELL_WRITE_MSG),
            ("true&&echo x > f", SHELL_WRITE_MSG),
            ("sudo echo x > f", SHELL_WRITE_MSG),
            ("true;echo x &>f", SHELL_WRITE_MSG),
            ("true;echo 'x > f", SHELL_WRITE_MSG),
            ("echo ';' > f", SHELL_WRITE_MSG),
            ("sed -e ';' -i f", INPLACE_EDIT_MSG),
            ("sed -i s/a/b/ f # don't", INPLACE_EDIT_MSG),
            ("find . \\( -name a -o -name b \\) -exec python3 -c x {} \\;", PYTHON3_INLINE_MSG),
            ("find . -exec echo {} \\; -exec sed -i s/a/b/ {} \\;", INPLACE_EDIT_MSG),
            ("docker run --rm img python -c x", PYTHON3_INLINE_MSG),
            ("kubectl exec mypod -n prod -- python -c x", PYTHON3_INLINE_MSG),
            ("ssh db01 -t python -c x", PYTHON3_INLINE_MSG),
            ("s''sh h 'python -c x'", PYTHON3_INLINE_MSG),
            ("su app -c 'python /srv/untrusted.py'", PYTHON3_INLINE_MSG),
            (">/dev/null python -c 'x'", PYTHON3_INLINE_MSG),
            ("echo x | cat | python", PYTHON3_INLINE_MSG),
            ("true; echo x | python", PYTHON3_INLINE_MSG),
            ("2>/dev/null python3 -c x", PYTHON3_INLINE_MSG),
            ("sudo python3 <<'EOF'\nprint(1)\nEOF", PYTHON3_INLINE_MSG),
            ("timeout 5 bash <<EOF\necho hi\nEOF", SHELL_INTERP_MSG),
        ],
    )
    def test_blocks(self, validator: ExecutionSafetyValidator, command: str, message: str) -> None:
        result = validator.validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == message

    @pytest.mark.parametrize(
        "command",
        [
            "cd x; python",
            "echo x | cat; python",
            "cd x && python script.py",
            "true; python -m pytest",
            "make 2>&1 | tee build.log",
            "ssh host uptime",
            "find . -name x -exec grep foo {} +",
            "sudo ls /var/lib && echo done",
            "true;dd if=f of=/dev/null",
            "kubectl exec p -- python /app/manage.py migrate",
            "docker exec c bash /docker-entrypoint.sh",
            "ssh host python /srv/app.py",
            "docker images python",
        ],
    )
    def test_allows(self, validator: ExecutionSafetyValidator, command: str) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None


class TestSharedSegmenterRouting:
    """GH-1798: probes, redirects and heredocs go through one segmenter."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        ("command", "message"),
        [
            ("p''ython -c x", PYTHON3_INLINE_MSG),
            ("py\\thon3 -c x", PYTHON3_INLINE_MSG),
            ("ba''sh -c x", SHELL_INTERP_MSG),
            ("python >/dev/null -c x", PYTHON3_INLINE_MSG),
            ("python 2>&1 -c x", PYTHON3_INLINE_MSG),
            ("python3<<EOF\nimport os\nEOF", PYTHON3_INLINE_MSG),
            ("python3 0<<EOF\nimport os\nEOF", PYTHON3_INLINE_MSG),
            ("python3 x.py 2>err <<<'import os'", PYTHON3_INLINE_MSG),
            ("echo a>f", SHELL_WRITE_MSG),
            ("echo 'a'>>f", SHELL_WRITE_MSG),
            ("printf x >| f", SHELL_WRITE_MSG),
            ("cat<<EOF > f\nbody\nEOF", SHELL_WRITE_MSG),
            ("ssh h 'python -c x' > out.log", PYTHON3_INLINE_MSG),
        ],
    )
    def test_blocks(self, validator: ExecutionSafetyValidator, command: str, message: str) -> None:
        result = validator.validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == message

    @pytest.mark.parametrize(
        "command",
        [
            "echo 'a>b'",
            'echo "x > y" "<<EOF"',
            "echo \\> x",
            "python3 tool.py | sort <<EOF\nbody\nEOF",
            "uv run pytest -k python <<EOF\nbody\nEOF",
            "ssh host python /srv/app.py > out.log",
        ],
    )
    def test_allows(self, validator: ExecutionSafetyValidator, command: str) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None


class TestInplaceEditFailsClosed:
    """GH-1798: an untokenizable in-place edit is blocked, not skipped."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        "command",
        [
            "sed -i 's/a/b/ f",
            "true; sudo sed -ni 's/a/b/ f",
            "perl -pi -e 's/a/b/ f",
            "gawk -i inplace '{print} f",
            "dd if=/dev/zero of=disk.img 'x",
            "su app -c 'sed -i s/a/b/ f",
        ],
    )
    def test_blocks(self, validator: ExecutionSafetyValidator, command: str) -> None:
        result = validator._check_inplace_edit(command=command)

        assert result is not None
        assert result.message == INPLACE_EDIT_MSG

    @pytest.mark.parametrize(
        "command",
        [
            "sed -n 's/a/b/ f",
            "awk '{print} f",
            "dd if=f of=/dev/null 'x",
            "grep sed -i 'x",
        ],
    )
    def test_allows(self, validator: ExecutionSafetyValidator, command: str) -> None:
        assert validator._check_inplace_edit(command=command) is None


class TestExtraRunners:
    """GH-1798: setsid, pkexec, chroot, nsenter, flock, watch, eval, env -S."""

    @pytest.fixture()
    def validator(self) -> ExecutionSafetyValidator:
        return ExecutionSafetyValidator()

    @pytest.mark.parametrize(
        ("command", "message"),
        [
            ("setsid -f python -c x", PYTHON3_INLINE_MSG),
            ("pkexec --user root bash -c x", SHELL_INTERP_MSG),
            ("chroot /srv/root python3 -c x", PYTHON3_INLINE_MSG),
            ("nsenter -t 1 -m python -c x", PYTHON3_INLINE_MSG),
            ("flock /tmp/l python -c x", PYTHON3_INLINE_MSG),
            ("flock -w 5 /tmp/l -c 'python -c x'", PYTHON3_INLINE_MSG),
            ("flock --command='bash -c x' /tmp/l", SHELL_INTERP_MSG),
            ("watch -n 5 python -c x", PYTHON3_INLINE_MSG),
            ("eval 'python -c x'", PYTHON3_INLINE_MSG),
            ("eval sed -i s/a/b/ f", INPLACE_EDIT_MSG),
            ("env -S 'python -c x'", PYTHON3_INLINE_MSG),
            ("env -u HOME -S'bash -c x'", SHELL_INTERP_MSG),
            ("env --split-string='-i python -c x'", PYTHON3_INLINE_MSG),
            ("setsid sed -i s/a/b/ f", INPLACE_EDIT_MSG),
            ("/bin/bash -c x", SHELL_INTERP_MSG),
            ("sudo /usr/bin/sh -c x", SHELL_INTERP_MSG),
            ("/usr/bin/zsh <<EOF\nrm x\nEOF", SHELL_INTERP_MSG),
        ],
    )
    def test_blocks(self, validator: ExecutionSafetyValidator, command: str, message: str) -> None:
        result = validator.validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == message

    @pytest.mark.parametrize(
        "command",
        [
            "watch -n 2 git status",
            "flock /tmp/l make build",
            "eval echo hi",
            "env -S 'git status'",
            "setsid python script.py",
        ],
    )
    def test_allows(self, validator: ExecutionSafetyValidator, command: str) -> None:
        assert validator.validate(inp=_make_input(command=command)) is None


class TestExpansionBudget:
    """GH-2017: a command too nested to expand in time is blocked, fast."""

    @pytest.mark.parametrize("size", [1000, 5000])
    def test_nested_container_clis_are_blocked_quickly(self, size: int) -> None:
        command = "docker run" + " docker" * size + " python -c x"

        with timed_against_reference() as timing:
            result = ExecutionSafetyValidator().validate(inp=_make_input(command=command))

        assert result is not None
        assert result.message == TOO_COMPLEX_MSG
        assert timing.references < WORK_FACTOR
