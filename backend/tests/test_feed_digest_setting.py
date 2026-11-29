"""フィードのまとめ表示（digest）設定の API テスト。

digest_interval_hours は NULL = まとめなし。1 日を等分する窓の長さだけを許す
（窓は JST の 0 時起点で並べるので、24 を割り切れない長さだと窓が日をまたいで揃わない）。
"""

from __future__ import annotations

import importlib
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

    await database_module.engine.dispose()


async def _make_feed(url: str = "https://example.com/feed") -> int:
    from app.database import async_session
    from app.models import Feed

    async with async_session() as session:
        feed = Feed(url=url, title="Example")
        session.add(feed)
        await session.commit()
        return feed.id


@pytest.mark.asyncio
async def test_put_sets_and_clears_digest_interval(client: AsyncClient) -> None:
    feed_id = await _make_feed()

    res = await client.put(f"/api/feeds/{feed_id}", json={"digest_interval_hours": 6})
    assert res.status_code == 200
    assert res.json()["digest_interval_hours"] == 6

    # 他のフィールドだけの更新では触らない（省略と null を区別する）
    res = await client.put(f"/api/feeds/{feed_id}", json={"title": "x"})
    assert res.json()["digest_interval_hours"] == 6

    res = await client.put(f"/api/feeds/{feed_id}", json={"digest_interval_hours": None})
    assert res.status_code == 200
    assert res.json()["digest_interval_hours"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0, 5, 7, 25, -1])
async def test_put_rejects_window_that_does_not_divide_a_day(
    client: AsyncClient, hours: int
) -> None:
    feed_id = await _make_feed()
    res = await client.put(f"/api/feeds/{feed_id}", json={"digest_interval_hours": hours})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_feed_list_includes_digest_interval(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    await client.put(f"/api/feeds/{feed_id}", json={"digest_interval_hours": 12})

    res = await client.get("/api/feeds")
    assert res.status_code == 200
    assert [f["digest_interval_hours"] for f in res.json()] == [12]


@pytest.mark.asyncio
async def test_deleting_feed_deletes_its_digest_items(client: AsyncClient) -> None:
    from sqlalchemy import select

    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed()
    async with async_session() as session:
        session.add(
            DigestItem(
                feed_id=feed_id,
                guid="g1",
                url="https://example.com/1",
                title="t",
                fetched_at="2026-11-30T00:00:00+00:00",
            )
        )
        await session.commit()

    res = await client.delete(f"/api/feeds/{feed_id}")
    assert res.status_code == 204

    async with async_session() as session:
        rows = (await session.execute(select(DigestItem))).scalars().all()
    assert rows == []
