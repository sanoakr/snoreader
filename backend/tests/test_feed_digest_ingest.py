"""まとめ表示フィードの取り込み（fetch_feed）のテスト。

digest_interval_hours が設定されたフィードのエントリは articles ではなく
digest_items に入る。まとめ済みの行も残るので、同じエントリを再取得しても
記事として復活しない（「一度まとめたものは二度と出さない」の実体）。
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

_RSS_TEMPLATE = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>T</title><link>https://example.com</link>
{items}
</channel></rss>"""


def _rss(urls: list[str]) -> str:
    items = "\n".join(
        f"<item><title>t{i}</title><link>{u}</link><guid>{u}</guid></item>"
        for i, u in enumerate(urls)
    )
    return _RSS_TEMPLATE.format(items=items)


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


def _patch_http(monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    import httpx

    async def _get(self, url, *args, **kwargs):  # noqa: ANN001, ANN202
        return _FakeResponse(body)

    monkeypatch.setattr(httpx.AsyncClient, "get", _get)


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

    await database_module.engine.dispose()


async def _make_feed(digest_hours: int | None) -> int:
    from app.database import async_session
    from app.models import Feed

    async with async_session() as session:
        feed = Feed(url="https://example.com/feed", digest_interval_hours=digest_hours)
        session.add(feed)
        await session.commit()
        return feed.id


async def _fetch(feed_id: int) -> int:
    from app.database import async_session
    from app.models import Feed
    from app.services.feed_fetcher import fetch_feed

    async with async_session() as session:
        feed = await session.get(Feed, feed_id)
        return await fetch_feed(feed, session)


async def _counts(feed_id: int) -> tuple[int, int]:
    from sqlalchemy import func, select

    from app.database import async_session
    from app.models import Article, DigestItem

    async with async_session() as session:
        articles = await session.scalar(
            select(func.count()).select_from(Article).where(Article.feed_id == feed_id)
        )
        items = await session.scalar(
            select(func.count()).select_from(DigestItem).where(DigestItem.feed_id == feed_id)
        )
    return articles, items


@pytest.mark.asyncio
async def test_digest_feed_entries_go_to_staging_not_articles(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import select

    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed(6)
    _patch_http(monkeypatch, _rss(["https://example.com/a", "https://example.com/b"]))

    assert await _fetch(feed_id) == 2

    assert await _counts(feed_id) == (0, 2)
    async with async_session() as session:
        items = (await session.execute(select(DigestItem))).scalars().all()
    assert {i.url for i in items} == {"https://example.com/a", "https://example.com/b"}
    assert all(i.digest_article_id is None for i in items)
    assert all(i.fetched_at for i in items)


@pytest.mark.asyncio
async def test_non_digest_feed_unchanged(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed_id = await _make_feed(None)
    _patch_http(monkeypatch, _rss(["https://example.com/a", "https://example.com/b"]))

    assert await _fetch(feed_id) == 2
    assert await _counts(feed_id) == (2, 0)


@pytest.mark.asyncio
async def test_refetching_a_folded_item_does_not_resurrect_it(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import update

    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed(6)
    _patch_http(monkeypatch, _rss(["https://example.com/a"]))
    assert await _fetch(feed_id) == 1

    # まとめ済みにしたあと（digest_article_id が付いたあと）に同じ RSS をもう一度取る
    async with async_session() as session:
        await session.execute(update(DigestItem).values(digest_article_id=999))
        await session.commit()

    assert await _fetch(feed_id) == 0
    assert await _counts(feed_id) == (0, 1)


@pytest.mark.asyncio
async def test_exclude_pattern_still_applies_to_digest_feed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import async_session
    from app.models import ExcludePattern

    feed_id = await _make_feed(6)
    async with async_session() as session:
        session.add(ExcludePattern(pattern="skip-me"))
        await session.commit()
    _patch_http(
        monkeypatch, _rss(["https://example.com/skip-me/1", "https://example.com/keep/2"])
    )

    assert await _fetch(feed_id) == 1
    assert await _counts(feed_id) == (0, 1)


@pytest.mark.asyncio
async def test_enabling_digest_does_not_restage_existing_articles(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ON にした直後、RSS に残っている既存の記事を取り込み直して最初のまとめに混ぜない。"""
    from app.database import async_session
    from app.models import Feed

    feed_id = await _make_feed(None)
    _patch_http(monkeypatch, _rss(["https://example.com/a", "https://example.com/b"]))
    assert await _fetch(feed_id) == 2

    async with async_session() as session:
        feed = await session.get(Feed, feed_id)
        feed.digest_interval_hours = 6
        await session.commit()

    _patch_http(
        monkeypatch,
        _rss(["https://example.com/a", "https://example.com/b", "https://example.com/c"]),
    )
    assert await _fetch(feed_id) == 1  # 新しい c だけ

    assert await _counts(feed_id) == (2, 1)


@pytest.mark.asyncio
async def test_disabling_digest_does_not_resurrect_folded_items(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OFF にしても、まとめ済み（や溜め済み）のエントリを個別の未読記事として出し直さない。"""
    from sqlalchemy import update

    from app.database import async_session
    from app.models import DigestItem, Feed

    feed_id = await _make_feed(6)
    _patch_http(monkeypatch, _rss(["https://example.com/a", "https://example.com/b"]))
    assert await _fetch(feed_id) == 2
    async with async_session() as session:
        # a だけまとめ済み、b は溜まったまま
        await session.execute(
            update(DigestItem).where(DigestItem.url.endswith("/a")).values(digest_article_id=1)
        )
        feed = await session.get(Feed, feed_id)
        feed.digest_interval_hours = None
        await session.commit()

    assert await _fetch(feed_id) == 0
    assert await _counts(feed_id) == (0, 2)
