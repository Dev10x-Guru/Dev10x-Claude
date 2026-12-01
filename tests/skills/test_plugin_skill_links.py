"""Every relative markdown link under ``plugins/*/skills/**`` resolves (GH-2016)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from dev10x.core.subprocess_utils import get_plugin_root

LINK = re.compile(r"\]\(\s*(?![a-z]+:|#|/)([^)\s#]+)(?:#[^)\s]*)?\s*\)")


FENCE = re.compile(r"^ *(`{3,}|~{3,}).*?^ *\1", re.DOTALL | re.MULTILINE)
CODE_SPAN = re.compile(r"(`+)[^\n]*?(?<!`)\1(?!`)")
PLACEHOLDER = re.compile(r"<|NNNN|^URL$|^relative-link\.md$")


def _skill_docs() -> list[Path]:
    return sorted(get_plugin_root().glob("plugins/*/skills/**/*.md"))


def _dead_links(*, doc: Path) -> list[str]:
    prose = CODE_SPAN.sub("`", FENCE.sub("", doc.read_text(encoding="utf-8")))
    return [
        target
        for target in LINK.findall(prose)
        if not PLACEHOLDER.search(target) and not (doc.parent / target).exists()
    ]


class TestPluginSkillLinks:
    def test_scan_finds_skill_docs(self) -> None:
        assert _skill_docs()

    @pytest.mark.parametrize(
        "doc",
        _skill_docs(),
        ids=lambda doc: str(doc.relative_to(get_plugin_root())),
    )
    def test_relative_links_resolve(self, doc: Path) -> None:
        assert _dead_links(doc=doc) == []
