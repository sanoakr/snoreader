"""gist_writer（判断用 1 行 + 話題への所属）の解析・検証・呼び出しのテスト。

LLM は常にモックする（実サーバーに依存させない）。
"""

from __future__ import annotations

import pytest

from app.ai import gist_writer
from app.ai.gist_writer import GistResult, StoryCandidate, parse_gist_output

TITLE = "ヨドバシ 顧客メアド1043万件流出"
IDS = {3, 7}
GIST = "外部連携システム経由、メールニュースは配信停止"


def test_parse_existing_story() -> None:
    raw = f'{{"gist":"{GIST}","story":7}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, 7, None)


def test_parse_new_story_with_label() -> None:
    raw = f'{{"gist":"{GIST}","story":"new","label":"ヨドバシ情報流出"}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, None, "ヨドバシ情報流出")


def test_parse_new_story_empty_label_uses_title() -> None:
    raw = f'{{"gist":"{GIST}","story":"new","label":""}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, None, TITLE)


def test_parse_caps_overlong_story_label() -> None:
    long_label = "あ" * (gist_writer.MAX_LABEL_LENGTH + 30)
    raw = f'{{"gist":"{GIST}","story":"new","label":"{long_label}"}}'
    result = parse_gist_output(raw, TITLE, IDS)
    assert result is not None and result.new_label is not None
    assert len(result.new_label) == gist_writer.MAX_LABEL_LENGTH


def test_parse_unknown_story_id_becomes_new() -> None:
    raw = f'{{"gist":"{GIST}","story":99}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, None, TITLE)


def test_parse_story_id_as_string() -> None:
    raw = f'{{"gist":"{GIST}","story":"3"}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, 3, None)


def test_parse_fenced_and_prose() -> None:
    raw = f'結果です。\n```json\n{{"gist":"{GIST}","story":7}}\n```\n'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, 7, None)


def test_parse_strips_think_leak() -> None:
    raw = f'<think>候補 7 に近い</think>{{"gist":"{GIST}","story":7}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, 7, None)


def test_parse_rejects_gist_equal_to_title() -> None:
    raw = f'{{"gist":"{TITLE}","story":7}}'
    assert parse_gist_output(raw, TITLE, IDS) is None


def test_parse_rejects_empty_gist() -> None:
    assert parse_gist_output('{"gist":"  ","story":7}', TITLE, IDS) is None


def test_parse_rejects_overlong_gist() -> None:
    raw = '{"gist":"' + "あ" * (gist_writer.MAX_GIST_LENGTH + 1) + '","story":7}'
    assert parse_gist_output(raw, TITLE, IDS) is None


def test_parse_story_part_garbage_keeps_gist() -> None:
    raw = f'{{"gist":"{GIST}","story":{{"x":1}}}}'
    assert parse_gist_output(raw, TITLE, IDS) == GistResult(GIST, None, None)


def test_parse_not_json_returns_none() -> None:
    assert parse_gist_output("要約できませんでした", TITLE, IDS) is None


@pytest.mark.asyncio
async def test_write_gist_sends_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return f'{{"gist":"{GIST}","story":7}}'

    monkeypatch.setattr(gist_writer, "chat_completion", fake_chat)
    candidates = [
        StoryCandidate(id=7, label="ヨドバシ情報流出", titles=["ヨドバシ 1043万件", "公式のお詫び"]),
        StoryCandidate(id=3, label="お名前.com 停止", titles=["全サーバー停止"]),
    ]
    result = await gist_writer.write_gist(
        TITLE, "・流出した\n・配信停止", candidates, priority=10, lane="bulk"
    )

    assert result == GistResult(GIST, 7, None)
    joined = "\n".join(m["content"] for m in captured["messages"])
    for needle in ("7", "ヨドバシ情報流出", "公式のお詫び", "3", "お名前.com 停止", "全サーバー停止", TITLE):
        assert needle in joined
    # 思考が混入した返答でも </think> に届くだけの余裕（予算が小さいと混入のたびに途中で切れて失敗する）
    assert captured["kwargs"]["max_tokens"] == gist_writer.GIST_MAX_TOKENS >= 1024
    assert captured["kwargs"]["lane"] == "bulk"
    assert captured["kwargs"]["priority"] == 10


@pytest.mark.asyncio
async def test_write_gist_llm_none_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_chat(messages, **kwargs):
        return None

    monkeypatch.setattr(gist_writer, "chat_completion", fake_chat)
    assert await gist_writer.write_gist(TITLE, "要約", [], priority=10, lane="bulk") is None
