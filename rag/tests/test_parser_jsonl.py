"""The parser keeps a turn's whole answer, not just the record after the prompt."""

from __future__ import annotations

import json
from pathlib import Path

from src.parsers.jsonl import parse_conversation


def _user(content) -> dict:
    return {"type": "user", "message": {"role": "user", "content": content}}


def _assistant(blocks: list[dict]) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks}}


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _tool_use() -> dict:
    return {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}


def _tool_result() -> dict:
    return _user([{"type": "tool_result", "tool_use_id": "t1", "content": "output"}])


def _parse(tmp_path: Path, records: list[dict]) -> list[dict]:
    path = tmp_path / "sess.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return parse_conversation(path)


def test_answer_after_a_thinking_record_is_kept(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("what is the retry policy?"),
        _assistant([{"type": "thinking", "thinking": "hmm"}]),
        _assistant([_text("Four attempts with backoff.")]),
        _user("thanks"),
    ])
    assert [t["text"] for t in turns] == [
        "User: what is the retry policy?\n\nAssistant: Four attempts with backoff.",
        "User: thanks",
    ]


def test_final_answer_after_tool_calls_joins_its_prompt(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("find the bug"),
        _assistant([_tool_use()]),
        _tool_result(),
        _assistant([_text("The bug is in complete().")]),
    ])
    assert [t["text"] for t in turns] == [
        "User: find the bug\n\nAssistant: The bug is in complete()."
    ]


def test_text_between_tool_calls_is_kept_in_order(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("fix it"),
        _assistant([_text("Reading the file first.")]),
        _assistant([_tool_use()]),
        _tool_result(),
        _assistant([_text("Found it.")]),
        _assistant([_tool_use()]),
        _tool_result(),
        _assistant([_text("Fixed and tested.")]),
        _user("next question"),
        _assistant([_text("Next answer.")]),
    ])
    assert [t["text"] for t in turns] == [
        "User: fix it\n\nAssistant: Reading the file first.\n\nFound it.\n\nFixed and tested.",
        "User: next question\n\nAssistant: Next answer.",
    ]


def test_tool_noise_never_reaches_the_text(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("go"),
        _assistant([{"type": "thinking", "thinking": "SECRET-THOUGHT"}, _tool_use(), _text("Done.")]),
        _tool_result(),
    ])
    assert len(turns) == 1
    assert "SECRET-THOUGHT" not in turns[0]["text"]
    assert "output" not in turns[0]["text"]
    assert turns[0]["text"] == "User: go\n\nAssistant: Done."


def test_only_text_blocks_of_a_message_are_kept(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("go"),
        _assistant([
            {"type": "thinking", "thinking": "SECRET-THOUGHT"},
            _text("First."),
            _tool_use(),
            {"type": "tool_result", "tool_use_id": "t1", "content": "SECRET-OUTPUT"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "SECRET-IMAGE"}},
            _text("Second."),
        ]),
    ])
    assert turns[0]["text"] == "User: go\n\nAssistant: First.\nSecond."


def test_turn_numbers_count_prompts_and_ids_follow(tmp_path: Path) -> None:
    turns = _parse(tmp_path, [
        _user("one"),
        _assistant([_tool_use()]),
        _tool_result(),
        _assistant([_text("a1")]),
        _user("two"),
        _assistant([_text("a2")]),
    ])
    assert [t["metadata"]["turn_number"] for t in turns] == [1, 2]
    assert [t["identifier"] for t in turns] == ["sess:turn:1", "sess:turn:2"]


def test_plain_prompt_and_reply_keep_their_old_text(tmp_path: Path) -> None:
    """The simple shape, one prompt and one reply, is unchanged so its id and text hold."""
    turns = _parse(tmp_path, [
        {"type": "user", "timestamp": "2026-01-01T00:00:00Z",
         "message": {"role": "user", "content": "q"}},
        _assistant([_text("a")]),
    ])
    assert turns[0]["text"] == "User: q\n\nAssistant: a"
    assert turns[0]["identifier"] == "sess:turn:1"
    assert turns[0]["metadata"]["timestamp"] == "2026-01-01T00:00:00Z"
