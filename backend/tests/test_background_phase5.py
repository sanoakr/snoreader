"""Phase 5（見出し用の判断 1 行と話題の束の背景生成）のテスト。

LLM（gist_writer.write_gist）は常にモックする（実サーバーに依存させない）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select

BASE_TIME = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def _iso(offset_hours: float = 0) -> str:
    return (BASE_TIME + timedelta(hours=offset_hours)).isoformat()


@pytest_asyncio.fixture
async def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """テーブルだけ作る。lifespan は使わない（背景ループが同時に走ると干渉するため）。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SNOREADER_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")

    import importlib

    from app import config as config_module

    config_module.settings = config_module.Settings()  # type: ignore[assignment]

    from app import database as database_module

    importlib.reload(database_module)

    from app.models import Base

    async with database_module.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    from app.services import background_processor

    background_processor._gist_skip_until.clear()
    background_processor._gist_failures.clear()

    yield

    await database_module.engine.dispose()


async def _seed_genres() -> None:
    """親 ai（子 ai_llm / ai_claude）と単独の security を作る。"""
    from app.database import async_session
    from app.models import Genre

    async with async_session() as session:
        ai = Genre(key="ai", label_ja="AI")
        session.add_all([ai, Genre(key="security", label_ja="セキュリティ")])
        await session.flush()
        session.add_all(
            [
                Genre(key="ai_llm", label_ja="LLM", parent_id=ai.id),
                Genre(key="ai_claude", label_ja="Claude", parent_id=ai.id),
            ]
        )
        await session.commit()


async def _seed(**article_kwargs) -> int:
    """要約済みの未読記事を 1 件作って id を返す。"""
    from app.database import async_session
    from app.models import Article, Feed

    async with async_session() as session:
        feed = (await session.execute(select(Feed))).scalars().first()
        if feed is None:
            feed = Feed(url="https://example.com/feed", title="Example")
            session.add(feed)
            await session.flush()
        article_kwargs.setdefault("title", "記事タイトル")
        article_kwargs.setdefault("summary", "RSS 要約")
        article_kwargs.setdefault("ai_summary", "・要約")
        article_kwargs.setdefault("tag_suggestions", '["tag"]')
        article_kwargs.setdefault("published_at", _iso())
        article = Article(feed_id=feed.id, **article_kwargs)
        session.add(article)
        await session.commit()
        return article.id


async def _seed_story(label: str, last_at: str, genre: str | None = "security") -> int:
    from app.database import async_session
    from app.models import Story

    async with async_session() as session:
        story = Story(label=label, genre=genre, last_article_at=last_at)
        session.add(story)
        await session.commit()
        return story.id


def _patch_write_gist(monkeypatch: pytest.MonkeyPatch, result, seen: list | None = None):
    async def _fake(title, summary, candidates, **kwargs):
        if seen is not None:
            seen.append(candidates)
        if callable(result):
            return await result(title)
        return result

    monkeypatch.setattr("app.ai.gist_writer.write_gist", _fake)


@pytest.mark.asyncio
async def test_phase5_creates_new_story(db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ai.gist_writer import GIST_PROMPT_VERSION, GistResult
    from app.database import async_session
    from app.models import Article, Story
    from app.services import background_processor

    article_id = await _seed(guid="a1", url="https://example.com/1", genre="security")
    _patch_write_gist(monkeypatch, GistResult("判断用の1行", None, "ヨドバシ情報流出"))

    assert await background_processor._process_phase5_one() is True

    async with async_session() as session:
        article = await session.get(Article, article_id)
        assert article is not None
        assert article.gist == "判断用の1行"
        assert article.gist_version == GIST_PROMPT_VERSION
        story = await session.get(Story, article.story_id)
        assert story is not None
        assert story.label == "ヨドバシ情報流出"
        assert story.last_article_at == _iso()


@pytest.mark.asyncio
async def test_phase5_joins_existing_story(db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ai.gist_writer import GistResult
    from app.database import async_session
    from app.models import Article, Story
    from app.services import background_processor

    story_id = await _seed_story("ヨドバシ情報流出", _iso(-10))
    await _seed(
        guid="m1",
        url="https://example.com/m1",
        genre="security",
        story_id=story_id,
        gist="既存",
        published_at=_iso(-10),
    )
    new_id = await _seed(guid="a1", url="https://example.com/1", genre="security")
    seen: list = []
    _patch_write_gist(monkeypatch, GistResult("続報の1行", story_id, None), seen)

    assert await background_processor._process_phase5_one() is True

    assert [c.id for c in seen[0]] == [story_id]
    async with async_session() as session:
        article = await session.get(Article, new_id)
        assert article is not None and article.story_id == story_id
        story = await session.get(Story, story_id)
        assert story is not None and story.last_article_at == _iso()
        assert len((await session.execute(select(Story))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_candidates_use_top_level_genre(db: None) -> None:
    from app.database import async_session
    from app.services import background_processor

    await _seed_genres()
    claude_story = await _seed_story("Claude の話", _iso(-1), genre="ai_claude")
    await _seed(
        guid="m1", url="https://example.com/m1", genre="ai_claude", story_id=claude_story
    )
    sec_story = await _seed_story("漏えい", _iso(-1), genre="security")
    await _seed(guid="m2", url="https://example.com/m2", genre="security", story_id=sec_story)

    async with async_session() as session:
        found = await background_processor._story_candidates(session, "ai_llm", BASE_TIME)

    assert [c.id for c in found] == [claude_story]


@pytest.mark.asyncio
async def test_candidates_window_is_around_article_time(db: None) -> None:
    from app.database import async_session
    from app.services import background_processor

    near = await _seed_story("前日", _iso(-24))
    await _seed(guid="m1", url="https://example.com/m1", genre="security", story_id=near,
                published_at=_iso(-24))
    far = await _seed_story("十日後", _iso(240))
    await _seed(guid="m2", url="https://example.com/m2", genre="security", story_id=far,
                published_at=_iso(240))

    async with async_session() as session:
        found = await background_processor._story_candidates(session, "security", BASE_TIME)

    assert [c.id for c in found] == [near]


@pytest.mark.asyncio
async def test_candidates_other_and_null_share_bucket(db: None) -> None:
    from app.database import async_session
    from app.services import background_processor

    story_id = await _seed_story("未分類の話", _iso(-1), genre=None)
    await _seed(guid="m1", url="https://example.com/m1", genre=None, story_id=story_id)
    other_id = await _seed_story("その他の話", _iso(-1), genre="other")
    await _seed(guid="m2", url="https://example.com/m2", genre="other", story_id=other_id)

    async with async_session() as session:
        for genre in (None, "other"):
            found = await background_processor._story_candidates(session, genre, BASE_TIME)
            assert {c.id for c in found} == {story_id, other_id}


@pytest.mark.asyncio
async def test_phase5_skips_read_dismissed_and_unsummarized(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import background_processor

    await _seed(guid="a1", url="https://example.com/1", is_read=True)
    await _seed(guid="a2", url="https://example.com/2", dismissed_at=_iso())
    await _seed(guid="a3", url="https://example.com/3", ai_summary=None)
    await _seed(guid="a4", url="https://example.com/4", gist="既にある")

    seen: list = []
    _patch_write_gist(monkeypatch, None, seen)

    assert await background_processor._process_phase5_one() is False
    assert seen == []


@pytest.mark.asyncio
async def test_phase5_gist_failure_backs_off_and_writes_nothing(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import async_session
    from app.models import Article, Story
    from app.services import background_processor

    article_id = await _seed(guid="a1", url="https://example.com/1")
    _patch_write_gist(monkeypatch, None)

    assert await background_processor._process_phase5_one() is True

    assert article_id in background_processor._gist_skip_until
    async with async_session() as session:
        article = await session.get(Article, article_id)
        assert article is not None and article.gist is None
        assert (await session.execute(select(Story))).scalars().all() == []
    # バックオフ中は同じ記事を選ばない
    assert await background_processor._process_phase5_one() is False


@pytest.mark.asyncio
async def test_phase5_story_part_unusable_writes_gist_only(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.gist_writer import GistResult
    from app.database import async_session
    from app.models import Article, Story
    from app.services import background_processor

    article_id = await _seed(guid="a1", url="https://example.com/1")
    _patch_write_gist(monkeypatch, GistResult("1行だけ", None, None))

    assert await background_processor._process_phase5_one() is True

    async with async_session() as session:
        article = await session.get(Article, article_id)
        assert article is not None
        assert article.gist == "1行だけ"
        assert article.story_id is None
        assert (await session.execute(select(Story))).scalars().all() == []


@pytest.mark.asyncio
async def test_phase5_article_deleted_during_call_writes_nothing(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.gist_writer import GistResult
    from app.database import async_session
    from app.models import Article, Story
    from app.services import background_processor

    article_id = await _seed(guid="a1", url="https://example.com/1")

    async def _delete_then_result(title):
        async with async_session() as session:
            article = await session.get(Article, article_id)
            assert article is not None
            await session.delete(article)
            await session.commit()
        return GistResult("消えた記事の1行", None, "孤児の話題")

    _patch_write_gist(monkeypatch, _delete_then_result)

    assert await background_processor._process_phase5_one() is True

    async with async_session() as session:
        assert (await session.execute(select(Story))).scalars().all() == []


@pytest.mark.asyncio
async def test_phase5_skips_articles_whose_genre_is_not_decided_yet(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """要約はあるがタグ候補（＝ジャンル）がまだ無い記事は、束に入れない。

    束は一度決めたら組み替えないので、ジャンル未決のまま NULL/other の範囲で束ねると
    本来の話題に入れなくなる。Phase 2 がタグを付けてから対象になる。
    """
    from app.services import background_processor

    await _seed(guid="a1", url="https://example.com/1", tag_suggestions=None)
    seen: list = []
    _patch_write_gist(monkeypatch, None, seen)

    assert await background_processor._process_phase5_one() is False
    assert seen == []


@pytest.mark.asyncio
async def test_phase5_backoff_doubles_on_repeated_failure_and_resets_on_success(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """検証に落ち続ける記事で毎回 5 分ごとに LLM を呼ばない（Phase 4 と同じ倍々のバックオフ）。"""
    import time

    from app.ai.gist_writer import GistResult
    from app.services import background_processor

    article_id = await _seed(guid="a1", url="https://example.com/1")
    skip = background_processor._SKIP_DURATION

    _patch_write_gist(monkeypatch, None)
    await background_processor._process_phase5_one()
    first = background_processor._gist_skip_until[article_id] - time.monotonic()
    assert skip - 5 < first <= skip

    background_processor._gist_skip_until.clear()  # バックオフ明けを再現する
    await background_processor._process_phase5_one()
    second = background_processor._gist_skip_until[article_id] - time.monotonic()
    assert 2 * skip - 5 < second <= 2 * skip

    background_processor._gist_skip_until.clear()
    _patch_write_gist(monkeypatch, GistResult("成功の1行", None, None))
    await background_processor._process_phase5_one()
    assert article_id not in background_processor._gist_failures


@pytest.mark.asyncio
async def test_phase5_skips_feed_digest_articles(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """まとめ表示フィードのまとめ記事（リンクの一覧）には、1 行も束も付けない。"""
    from app.services import background_processor
    from app.services.feed_digest import DIGEST_GUID_PREFIX

    await _seed(guid=f"{DIGEST_GUID_PREFIX}18:2026-12-10T06", url="https://example.com/d")
    seen: list = []
    _patch_write_gist(monkeypatch, None, seen)

    assert await background_processor._process_phase5_one() is False
    assert seen == []
