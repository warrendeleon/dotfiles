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


def test_documented_script_commands_exist() -> None:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    modules = set(re.findall(r"python -m scripts\.(\w+)", readme))
    assert "rebuild_index" in modules and "index_wiki" in modules
    for module in modules:
        assert (RAG_ROOT / "scripts" / f"{module}.py").is_file(), f"README names scripts.{module}, which does not exist"


def test_documented_rebuild_subcommands_exist() -> None:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    script = (RAG_ROOT / "scripts" / "rebuild_index.py").read_text(encoding="utf-8")
    subcommands = set(re.findall(r"python -m scripts\.rebuild_index ([\w-]+)", readme))
    assert subcommands == {"conversations", "embedding", "drop-previous", "discard-unfinished"}
    for name in subcommands:
        assert f'add_parser("{name}"' in script, f"rebuild_index has no {name} subcommand"


def test_readme_promises_the_search_error_the_tools_give() -> None:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Search failed" in readme and "ollama pull" in readme
    assert "answer with an error that names the model to pull" not in readme


def _rebuilding_section() -> str:
    readme = (RAG_ROOT / "README.md").read_text(encoding="utf-8")
    return readme.split("### Rebuilding the index", 1)[1].split("\n## ", 1)[0]


def test_readme_says_how_often_embedding_re_embeds_a_store_with_no_recorded_model() -> None:
    section = _rebuilding_section()
    assert "re-embeds every row each time" not in section
    assert "re-embeds every row once" in section


def test_readme_says_no_check_protects_a_store_that_records_no_model_and_how_to_see_it() -> None:
    section = _rebuilding_section()
    assert "no model check protects it until its first migration" in section
    command = re.search(r"python -c '([^']*recorded_model[^']*)'", section)
    assert command, "the README gives no command that shows which model each collection records"
    assert "DEFAULT_DB_PATH" in command.group(1)


def test_readme_says_the_configured_model_must_match_the_recorded_one_exactly() -> None:
    section = _rebuilding_section()
    assert "`mxbai-embed-large:latest`" in section and "capital letters" in section
    assert "rebuild command at a time" in section


def test_readme_names_what_discard_unfinished_refuses_besides_a_begun_swap() -> None:
    section = _rebuilding_section()
    assert "no original collection" in section
    assert "different models" in section
