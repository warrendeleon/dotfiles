"""The README and config template describe what the code does."""

from __future__ import annotations

import re
from pathlib import Path

RAG_ROOT = Path(__file__).resolve().parent.parent
NUMBER_WORDS = {6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}


def _tool_names() -> list[str]:
    source = (RAG_ROOT / "src" / "server.py").read_text(encoding="utf-8")
    return re.findall(r"@mcp\.tool\(\)\s+def (\w+)\(", source)


def test_readme_lists_every_mcp_tool_and_counts_them() -> None:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    names = _tool_names()
    assert names
    for name in names:
        assert f"`{name}(" in readme, f"README does not list the {name} tool"
    assert f"All {NUMBER_WORDS[len(names)]} are surfaced" in readme


def test_readme_and_template_name_ollama_as_the_default_backend() -> None:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    template = (RAG_ROOT / "config.yaml.template").read_text(encoding="utf-8")
    assert "legacy" not in readme.lower()
    assert "qwen3-embedding:8b" in readme and "qwen3-embedding:8b" in template
    assert "Qwen/Qwen3-Embedding-4B" not in readme


def test_template_has_no_unused_settings() -> None:
    template = (RAG_ROOT / "config.yaml.template").read_text(encoding="utf-8")
    sources = "".join(p.read_text(encoding="utf-8") for p in (RAG_ROOT / "src").rglob("*.py"))
    for key in re.findall(r"^#?\s*([a-z_]+):", template, flags=re.MULTILINE):
        assert key in sources or key in {"watch_paths", "db_path", "queue_path", "audit_path"}, key
