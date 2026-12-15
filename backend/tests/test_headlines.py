"""見出しスキャン表示用 API（GET /articles/headlines・POST /articles/mark-read）のテスト。"""

from __future__ import annotations

import importlib
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SNOREADER_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")

    from app import config as config_module

    config_module.settings = config_module.Settings()  # type: ignore[assignment]

    from app import database as database_module

    importlib.reload(database_module)

    from app import main as main_module

    importlib.reload(main_module)

    async with main_module.lifespan(main_module.app):
        transport = ASGITransport(app=main_module.app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac


async def _seed(rows: list[dict]) -> list[int]:
    """Test Feed に記事を作り、作成順の id を返す。tags があればジャンルを再分類する。"""
    from app.database import async_session
    from app.models import Article, Feed
    from app.services.genre_classifier import reclassify_all

    async with async_session() as session:
        feed = Feed(url="https://example.com/feed", title="Test Feed")
        session.add(feed)
        await session.flush()
        ids = []
        for i, row in enumerate(rows):
            row = dict(row)
            tags = row.pop("tags", None)
            article = Article(
                feed_id=feed.id,
                guid=f"g{i}",
                url=f"https://example.com/{i}",
                summary="",
                tag_suggestions=json.dumps(tags) if tags is not None else None,
                **row,
            )
            session.add(article)
            await session.flush()
            ids.append(article.id)
        await reclassify_all(session)
        await session.commit()
        return ids


async def _get(article_id: int):
    from app.database import async_session
    from app.models import Article

    async with async_session() as session:
        return await session.get(Article, article_id)


# --- GET /articles/headlines ---


@pytest.mark.asyncio
async def test_headlines_returns_light_rows_excluding_dismissed(client: AsyncClient) -> None:
    await _seed([
        {"title": "old", "published_at": "2026-12-01T00:00:00+00:00"},
        {"title": "new", "published_at": "2026-12-02T00:00:00+00:00"},
        {"title": "read", "published_at": "2026-12-03T00:00:00+00:00", "is_read": True},
        {"title": "gone", "published_at": "2026-12-04T00:00:00+00:00",
         "dismissed_at": "2026-12-05T00:00:00+00:00"},
    ])

    res = await client.get("/api/articles/headlines", params={"is_read": "false"})
    assert res.status_code == 200
    body = res.json()
    assert body["truncated"] is False
    assert [i["title"] for i in body["items"]] == ["new", "old"]
    assert set(body["items"][0]) == {
        "id", "title", "url", "feed_title", "published_at", "genre", "is_read", "is_saved",
        "gist", "ai_summary", "story_id", "story_label",
    }
    assert body["items"][0]["feed_title"] == "Test Feed"


@pytest.mark.asyncio
async def test_headlines_include_gist_and_story_label(client: AsyncClient) -> None:
    from app.database import async_session
    from app.models import Story

    async with async_session() as session:
        story = Story(label="ヨドバシ情報流出")
        session.add(story)
        await session.commit()
        story_id = story.id

    await _seed([
        {"title": "束あり", "published_at": "2026-12-02T00:00:00+00:00", "gist": "判断用の1行",
         "ai_summary": "・要約", "story_id": story_id},
        {"title": "束なし", "published_at": "2026-12-01T00:00:00+00:00"},
    ])

    items = (await client.get("/api/articles/headlines")).json()["items"]
    bundled, plain = items
    assert bundled["gist"] == "判断用の1行"
    assert bundled["ai_summary"] == "・要約"
    assert bundled["story_id"] == story_id
    assert bundled["story_label"] == "ヨドバシ情報流出"
    assert plain["gist"] is None
    assert plain["story_id"] is None
    assert plain["story_label"] is None


@pytest.mark.asyncio
async def test_headlines_genre_filter_includes_descendants(client: AsyncClient) -> None:
    await _seed([
        {"title": "野球", "tags": ["baseball"]},
        {"title": "サッカー", "tags": ["soccer"]},
        {"title": "AI", "tags": ["llm"]},
    ])

    res = await client.get("/api/articles/headlines", params={"genre": "sports"})
    assert sorted(i["title"] for i in res.json()["items"]) == ["サッカー", "野球"]


@pytest.mark.asyncio
async def test_headlines_truncated_flag(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import articles as articles_router

    monkeypatch.setattr(articles_router, "HEADLINES_MAX", 2)
    await _seed([{"title": f"t{i}"} for i in range(3)])

    body = (await client.get("/api/articles/headlines")).json()
    assert len(body["items"]) == 2
    assert body["truncated"] is True


# --- POST /articles/mark-read ---


@pytest.mark.asyncio
async def test_mark_read_changes_only_unread_and_returns_changed_ids(client: AsyncClient) -> None:
    a1, a2, a3 = await _seed([
        {"title": "unread"},
        {"title": "read", "is_read": True},
        {"title": "dismissed", "dismissed_at": "2026-12-05T00:00:00+00:00"},
    ])

    res = await client.post("/api/articles/mark-read", json={"ids": [a1, a2, a3]})
    assert res.status_code == 200
    assert res.json() == {"updated": 1, "ids": [a1]}

    first = await _get(a1)
    assert first.is_read is True
    assert first.read_at is not None
    # 非表示記事は既読にしない（既読化すると自動削除の保護が外れる）
    assert (await _get(a3)).is_read is False


@pytest.mark.asyncio
async def test_mark_read_false_reverts_and_clears_read_at(client: AsyncClient) -> None:
    (a1,) = await _seed([{"title": "unread"}])
    await client.post("/api/articles/mark-read", json={"ids": [a1]})

    res = await client.post("/api/articles/mark-read", json={"ids": [a1], "is_read": False})
    assert res.json() == {"updated": 1, "ids": [a1]}
    article = await _get(a1)
    assert article.is_read is False
    assert article.read_at is None


@pytest.mark.asyncio
async def test_mark_read_rejects_empty_ids(client: AsyncClient) -> None:
    res = await client.post("/api/articles/mark-read", json={"ids": []})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_headlines_respects_tag_and_untagged_filters(client: AsyncClient) -> None:
    from app.database import async_session
    from app.models import ArticleTag, Tag

    a1, a2 = await _seed([{"title": "tagged"}, {"title": "plain"}])
    async with async_session() as session:
        tag = Tag(name="rust")
        session.add(tag)
        await session.flush()
        session.add(ArticleTag(article_id=a1, tag_id=tag.id))
        await session.commit()
        tag_id = tag.id

    tagged = (await client.get("/api/articles/headlines", params={"tag_id": tag_id})).json()
    assert [i["title"] for i in tagged["items"]] == ["tagged"]
    untagged = (await client.get("/api/articles/headlines", params={"untagged": "true"})).json()
    assert [i["title"] for i in untagged["items"]] == ["plain"]
