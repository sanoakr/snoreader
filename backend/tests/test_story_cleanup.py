"""所属記事が 1 件も無くなった話題（stories）の掃除のテスト。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select


@pytest_asyncio.fixture
async def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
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

    yield

    await database_module.engine.dispose()


async def _story_ids() -> set[int]:
    from app.database import async_session
    from app.models import Story

    async with async_session() as session:
        return set((await session.execute(select(Story.id))).scalars().all())


@pytest.mark.asyncio
async def test_delete_empty_stories_keeps_stories_with_members(db: None) -> None:
    from app.database import async_session
    from app.models import Article, Feed, Story
    from app.services.article_cleanup import delete_empty_stories

    async with async_session() as session:
        feed = Feed(url="https://example.com/feed", title="F")
        kept, empty = Story(label="残る"), Story(label="空")
        session.add_all([feed, kept, empty])
        await session.flush()
        session.add(Article(feed_id=feed.id, guid="a", url="https://example.com/a", story_id=kept.id))
        await session.commit()
        kept_id, empty_id = kept.id, empty.id

    async with async_session() as session:
        assert await delete_empty_stories(session) == 1

    assert await _story_ids() == {kept_id}
    assert empty_id not in await _story_ids()


@pytest.mark.asyncio
async def test_cleanup_old_articles_also_removes_story_left_empty(db: None) -> None:
    from app.database import async_session
    from app.models import Article, Feed, Story
    from app.services.article_cleanup import cleanup_old_articles

    old = (datetime.now(timezone.utc) - timedelta(days=3650)).isoformat()
    async with async_session() as session:
        feed = Feed(url="https://example.com/feed", title="F")
        story = Story(label="古い話題")
        session.add_all([feed, story])
        await session.flush()
        session.add(
            Article(
                feed_id=feed.id, guid="a", url="https://example.com/a", story_id=story.id,
                is_read=True, published_at=old,
            )
        )
        await session.commit()

    async with async_session() as session:
        assert await cleanup_old_articles(session) == 1

    assert await _story_ids() == set()
