"""まとめ記事の生成（feed_digest.build_digests）のテスト。

窓は JST の 0 時起点で並べ、各エントリの fetched_at で振り分ける。終わった窓だけを
1 件の記事にまとめ、まとめた行には digest_article_id を付けて残す。
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

UTC = timezone.utc


def _utc(day: int, hour: int, minute: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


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


async def _make_feed(digest_hours: int | None = 6, title: str = "Incident Monitor") -> int:
    from app.database import async_session
    from app.models import Feed

    async with async_session() as session:
        feed = Feed(
            url="https://example.com/feed",
            title=title,
            site_url="https://example.com",
            digest_interval_hours=digest_hours,
        )
        session.add(feed)
        await session.commit()
        return feed.id


async def _stage(feed_id: int, name: str, fetched_at: datetime, title: str | None = None) -> None:
    from app.database import async_session
    from app.models import DigestItem

    async with async_session() as session:
        session.add(
            DigestItem(
                feed_id=feed_id,
                guid=name,
                url=f"https://example.com/{name}",
                title=title or f"title {name}",
                # 日付だけのフィード（全件が同じ午前 0 時）を再現する
                published_at="2026-11-28T15:00:00+00:00",
                fetched_at=fetched_at.isoformat(),
            )
        )
        await session.commit()


async def _build(now: datetime) -> int:
    from app.database import async_session
    from app.services.feed_digest import build_digests

    async with async_session() as session:
        return await build_digests(session, now)


async def _articles(feed_id: int):
    from sqlalchemy import select

    from app.database import async_session
    from app.models import Article

    async with async_session() as session:
        return (
            await session.execute(
                select(Article).where(Article.feed_id == feed_id).order_by(Article.id)
            )
        ).scalars().all()


# --- window_bounds -------------------------------------------------------


@pytest.mark.parametrize(
    "fetched_at,hours,start,end",
    [
        # JST 11/30 06:30 -> JST 06:00-12:00
        (_utc(29, 21, 30), 6, _utc(29, 21), _utc(30, 3)),
        # JST 11/29 23:59 -> JST 18:00-24:00
        (_utc(29, 14, 59), 6, _utc(29, 9), _utc(29, 15)),
        # 24 時間窓は JST の暦日（JST 11/30 05:00 -> 11/30 の 1 日）
        (_utc(29, 20), 24, _utc(29, 15), _utc(30, 15)),
        # ちょうど境界は次の窓に入る（窓は [start, end)）
        (_utc(29, 21), 6, _utc(29, 21), _utc(30, 3)),
    ],
)
def test_window_bounds_aligned_to_jst(fetched_at, hours, start, end) -> None:
    from app.services.feed_digest import window_bounds

    assert window_bounds(fetched_at, hours) == (start, end)


# --- build_digests -------------------------------------------------------

# JST 11/30 06:00-12:00 の窓 = UTC 11/29 21:00 - 11/30 03:00
WINDOW_START = _utc(29, 21)
WINDOW_END = _utc(30, 3)


@pytest.mark.asyncio
async def test_open_window_is_not_digested(client: AsyncClient) -> None:
    from sqlalchemy import select

    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22, 10))

    # now は窓の途中（JST 07:30）
    assert await _build(_utc(29, 22, 30)) == 0

    assert await _articles(feed_id) == []
    async with async_session() as session:
        item = (await session.execute(select(DigestItem))).scalars().one()
    assert item.digest_article_id is None


@pytest.mark.asyncio
async def test_closed_window_becomes_one_article_with_linked_titles(client: AsyncClient) -> None:
    from sqlalchemy import select

    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed()
    await _stage(feed_id, "c", _utc(29, 23, 30), "third")
    await _stage(feed_id, "a", _utc(29, 22, 10), "first")
    await _stage(feed_id, "b", _utc(29, 22, 20), "second")

    assert await _build(WINDOW_END) == 1

    (article,) = await _articles(feed_id)
    assert article.guid == f"digest:{feed_id}:{WINDOW_START.isoformat()}"
    assert "Incident Monitor" in article.title
    assert "3件" in article.title
    assert "11/30" in article.title and "06:00" in article.title and "12:00" in article.title
    assert article.published_at == WINDOW_END.isoformat()
    # まとめごとに別 URL（重複排除で同じフィードのまとめ同士が消されないように）
    assert article.url.startswith("https://example.com?digest=")
    # fetched_at 順に並ぶ
    content = article.content
    assert content.index("first") < content.index("second") < content.index("third")
    for name in "abc":
        assert f'<a href="https://example.com/{name}"' in content
    assert 'target="_blank"' in content and 'rel="noopener noreferrer"' in content
    # 検索で引けるよう summary にタイトルを平文で入れる
    assert "first" in article.summary and "third" in article.summary

    async with async_session() as session:
        items = (await session.execute(select(DigestItem))).scalars().all()
    assert {i.digest_article_id for i in items} == {article.id}


@pytest.mark.asyncio
async def test_html_in_titles_is_escaped(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22), "<script>x</script> & more")

    await _build(WINDOW_END)

    (article,) = await _articles(feed_id)
    assert "<script>" not in article.content
    assert "&lt;script&gt;x&lt;/script&gt; &amp; more" in article.content


@pytest.mark.asyncio
async def test_windows_split_by_fetched_at_not_published_at(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    # published_at は 4 件とも同じ。fetched_at だけが 2 つの窓に分かれる
    await _stage(feed_id, "a", _utc(29, 22))
    await _stage(feed_id, "b", _utc(29, 22, 30))
    await _stage(feed_id, "c", _utc(30, 3, 30))
    await _stage(feed_id, "d", _utc(30, 4))

    assert await _build(_utc(30, 9, 30)) == 2

    articles = await _articles(feed_id)
    assert len(articles) == 2
    assert [a.content.count("<a href") for a in articles] == [2, 2]


@pytest.mark.asyncio
async def test_empty_window_creates_nothing_and_rerun_is_idempotent(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    assert await _build(WINDOW_END) == 0  # 空の窓は何も作らない

    await _stage(feed_id, "a", _utc(29, 22))
    assert await _build(WINDOW_END) == 1
    assert await _build(WINDOW_END) == 0
    assert len(await _articles(feed_id)) == 1


@pytest.mark.asyncio
async def test_straggler_gets_suffixed_digest(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22))
    await _build(WINDOW_END)
    (first,) = await _articles(feed_id)
    first_content = first.content

    # 窓が閉じたあとに、その窓の fetched_at を持つエントリが遅れて入った
    await _stage(feed_id, "late", _utc(29, 22, 50), "late one")
    assert await _build(WINDOW_END) == 1

    articles = await _articles(feed_id)
    assert len(articles) == 2
    assert articles[1].guid == f"{first.guid}:2"
    assert "late one" in articles[1].content
    # 最初のまとめは書き換えない
    assert articles[0].content == first_content


@pytest.mark.asyncio
async def test_feed_switched_off_still_folds_staged_items(client: AsyncClient) -> None:
    feed_id = await _make_feed(digest_hours=None)
    await _stage(feed_id, "a", _utc(29, 22))

    # 設定を切ったあとでも、ステージング済みのエントリは既定の 6 時間窓でまとめる
    assert await _build(WINDOW_END) == 1
    assert len(await _articles(feed_id)) == 1


@pytest.mark.asyncio
async def test_digest_article_is_invisible_to_llm_phases(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """まとめ記事を LLM 系の 4 フェーズ（抽出・要約・タグ・質問候補）が拾わないこと。"""
    from app.database import async_session
    from app.models import Article
    from app.services import background_processor as bp

    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22), "digest member")
    await _build(WINDOW_END)
    (digest,) = await _articles(feed_id)

    # 対照: 各フェーズが実際に動いて拾う通常記事を 1 件ずつ置く（動いていない空振りと区別する）
    async with async_session() as session:
        session.add_all(
            [
                Article(feed_id=feed_id, guid="p0", url="https://example.com/p0",
                        title="ctl-p0", summary="short"),
                Article(feed_id=feed_id, guid="p1", url="https://example.com/p1",
                        title="ctl-p1", summary="s", content="<p>body</p>"),
                Article(feed_id=feed_id, guid="p2", url="https://example.com/p2",
                        title="ctl-p2", summary="s", content="<p>body</p>",
                        ai_summary="・x", chat_suggestions="[]"),
                Article(feed_id=feed_id, guid="p3", url="https://example.com/p3",
                        title="ctl-p3", summary="s", content="<p>body</p>",
                        ai_summary="・x", tag_suggestions="[]"),
            ]
        )
        await session.commit()

    monkeypatch.setattr(bp, "_llm_skip_until", {})
    monkeypatch.setattr(bp, "_extract_skip_until", {})
    monkeypatch.setattr(bp, "_phase1_in_flight", [])

    seen: dict[str, list[str]] = {"p0": [], "p1": [], "p2": [], "p3": []}

    async def _extract(url: str):
        seen["p0"].append(url)
        return None, "error"

    async def _summarize(title, text, **kwargs):
        # Phase 1 は lane="bulk"、Phase 2 は lane="reserved"
        seen["p1" if kwargs.get("lane") == "bulk" else "p2"].append(title)
        return "", []

    async def _questions(title, text, **kwargs):
        seen["p3"].append(title)
        return []

    monkeypatch.setattr("app.services.content_extractor.extract_content", _extract)
    monkeypatch.setattr("app.ai.processor.summarize_and_tag", _summarize)
    monkeypatch.setattr("app.ai.question_suggester.suggest_questions", _questions)

    for phase in (bp._extract_one, bp._process_phase1_one, bp._process_phase2_one,
                  bp._process_phase3_one):
        await phase()

    # 各フェーズが対照記事は拾った（空振りではない）
    assert seen["p0"] == ["https://example.com/p0"]
    assert seen["p1"] == ["ctl-p1"]
    assert seen["p2"] == ["ctl-p2"]
    assert seen["p3"] == ["ctl-p3"]
    # まとめ記事の URL・タイトルはどのフェーズにも渡っていない
    everything = [x for xs in seen.values() for x in xs]
    assert digest.url not in everything
    assert digest.title not in everything


@pytest.mark.asyncio
async def test_fetch_all_feeds_survives_digest_failure(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import feed_fetcher

    calls: list[str] = []

    async def _boom(session, now):
        calls.append("called")
        raise RuntimeError("digest broke")

    monkeypatch.setattr("app.services.feed_digest.build_digests", _boom)

    # まとめの失敗で取得サイクル全体を落とさない
    await feed_fetcher.fetch_all_feeds()
    assert calls == ["called"]


@pytest.mark.asyncio
async def test_digests_of_one_feed_survive_dedup(client: AsyncClient) -> None:
    """重複排除は normalized_url が同じ記事を 1 件に畳んで残りを削除する。

    まとめ記事の url がフィード共通だと、窓の違うまとめ同士が「重複」とみなされて
    消える。窓ごとに別の URL（?digest=<窓の開始>）を持たせて、それを防ぐ。
    """
    from app.database import async_session
    from app.services.deduplicator import dedup_articles

    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22))
    await _stage(feed_id, "b", _utc(30, 3, 30))
    assert await _build(_utc(30, 9, 30)) == 2
    first, second = await _articles(feed_id)
    assert first.url != second.url
    assert first.normalized_url != second.normalized_url

    async with async_session() as session:
        await dedup_articles(session)

    assert len(await _articles(feed_id)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<b>x</b>", "vbscript:x", "//evil.example/x", ""],
)
async def test_non_http_urls_are_not_emitted_as_links(client: AsyncClient, bad_url: str) -> None:
    """フィードのエントリ URL は信用しない。http(s) 以外は href にせず、タイトルだけを平文で出す。"""
    from app.database import async_session
    from app.models import DigestItem

    feed_id = await _make_feed()
    async with async_session() as session:
        session.add(
            DigestItem(
                feed_id=feed_id,
                guid="bad",
                url=bad_url,
                title="suspicious entry",
                fetched_at=_utc(29, 22).isoformat(),
            )
        )
        await session.commit()
    await _stage(feed_id, "ok", _utc(29, 22, 5), "fine entry")

    await _build(WINDOW_END)

    (article,) = await _articles(feed_id)
    assert "suspicious entry" in article.content  # 項目自体は残す
    assert 'href="https://example.com/ok"' in article.content  # 正常な URL はリンクのまま
    assert article.content.count("<a ") == 1  # 不正な URL はリンクにしない
    assert "javascript" not in article.content.lower().replace("&", "")


@pytest.mark.asyncio
async def test_straggler_digest_survives_dedup(client: AsyncClient) -> None:
    """':2' のまとめも別 URL にする。同じ URL だと重複排除が古い方だけ残して消し、
    その中のエントリは digest_article_id だけ付いたまま二度と表示されなくなる。"""
    from app.database import async_session
    from app.services.deduplicator import dedup_articles

    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22))
    await _build(WINDOW_END)
    await _stage(feed_id, "late", _utc(29, 22, 50))
    assert await _build(WINDOW_END) == 1
    first, second = await _articles(feed_id)
    assert first.url != second.url

    async with async_session() as session:
        await dedup_articles(session)

    assert len(await _articles(feed_id)) == 2


@pytest.mark.asyncio
async def test_same_window_digests_of_different_feeds_survive_dedup(client: AsyncClient) -> None:
    """site_url が同じフィード同士でも、同じ窓のまとめが互いに消されない。"""
    from app.database import async_session
    from app.models import Feed
    from app.services.deduplicator import dedup_articles

    feed_a = await _make_feed(title="Feed A")
    async with async_session() as session:
        other = Feed(
            url="https://example.com/other-feed",
            title="Feed B",
            site_url="https://example.com",
            digest_interval_hours=6,
        )
        session.add(other)
        await session.commit()
        feed_b = other.id
    await _stage(feed_a, "a", _utc(29, 22))
    # guid は (feed_id, guid) の主キーなので、別フィードなら同じ名前でも良い
    await _stage(feed_b, "a", _utc(29, 22))
    assert await _build(WINDOW_END) == 2

    async with async_session() as session:
        await dedup_articles(session)

    assert len(await _articles(feed_a)) == 1
    assert len(await _articles(feed_b)) == 1


@pytest.mark.asyncio
async def test_digest_url_is_valid_when_site_url_has_a_query(client: AsyncClient) -> None:
    from app.database import async_session
    from app.models import Feed

    feed_id = await _make_feed()
    async with async_session() as session:
        feed = await session.get(Feed, feed_id)
        feed.site_url = "https://example.com/?p=1"
        await session.commit()
    await _stage(feed_id, "a", _utc(29, 22))

    await _build(WINDOW_END)

    (article,) = await _articles(feed_id)
    assert article.url.count("?") == 1
    assert article.url.startswith("https://example.com/?p=1&digest=")


@pytest.mark.asyncio
async def test_extract_endpoint_refuses_a_digest_article(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「本文再取得」はまとめ記事を壊す（url はサイトの入口なので、リストが入口の本文に置き換わる）。"""
    feed_id = await _make_feed()
    await _stage(feed_id, "a", _utc(29, 22), "member")
    await _build(WINDOW_END)
    (digest,) = await _articles(feed_id)
    before = digest.content

    async def _no_fetch(url: str):  # pragma: no cover - 呼ばれたら失敗
        raise AssertionError("extract_content must not be called for a digest")

    monkeypatch.setattr("app.services.content_extractor.extract_content", _no_fetch)

    res = await client.post(f"/api/articles/{digest.id}/extract")

    assert res.status_code == 409
    (after,) = await _articles(feed_id)
    assert after.content == before


# --- URL の重複（本番のインシデント監視は 1,729 件中 98 の URL を複数エントリが共有する） ---


async def _stage_url(feed_id: int, guid: str, url: str, fetched_at: datetime, title: str) -> None:
    from app.database import async_session
    from app.models import DigestItem

    async with async_session() as session:
        session.add(
            DigestItem(feed_id=feed_id, guid=guid, url=url, title=title,
                       fetched_at=fetched_at.isoformat())
        )
        await session.commit()


async def _digest_marks(feed_id: int) -> dict[str, int | None]:
    from sqlalchemy import select

    from app.database import async_session
    from app.models import DigestItem

    async with async_session() as session:
        rows = (
            await session.execute(select(DigestItem).where(DigestItem.feed_id == feed_id))
        ).scalars().all()
    return {r.guid: r.digest_article_id for r in rows}


@pytest.mark.asyncio
async def test_item_whose_url_already_exists_as_an_article_is_not_listed(
    client: AsyncClient,
) -> None:
    """記事として既にある URL は、まとめに載せない（重複排除を通らないので、ここで落とす）。"""
    from app.database import async_session
    from app.models import Article
    from app.services.deduplicator import normalize_url

    feed_id = await _make_feed()
    seen_url = "https://news.example/story?utm_source=x"
    async with async_session() as session:
        session.add(
            Article(
                feed_id=feed_id, guid="old", url=seen_url, normalized_url=normalize_url(seen_url),
                title="already read", is_read=True,
            )
        )
        await session.commit()
    await _stage_url(feed_id, "dup", "https://news.example/story", _utc(29, 22), "dup entry")
    await _stage_url(feed_id, "new", "https://news.example/other", _utc(29, 22, 5), "new entry")

    assert await _build(WINDOW_END) == 1

    digest = [a for a in await _articles(feed_id) if a.guid.startswith("digest:")]
    assert len(digest) == 1
    assert "new entry" in digest[0].content and "dup entry" not in digest[0].content
    assert "1件" in digest[0].title
    marks = await _digest_marks(feed_id)
    assert marks["new"] == digest[0].id
    assert marks["dup"] == 0  # 重複として処理済み（もう取り込み直さない）


@pytest.mark.asyncio
async def test_same_url_repeated_within_a_window_is_listed_once(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    await _stage_url(feed_id, "g1", "https://x.example/p", _utc(29, 22), "first")
    await _stage_url(feed_id, "g2", "https://x.example/p/", _utc(29, 22, 5), "second")

    assert await _build(WINDOW_END) == 1

    (digest,) = await _articles(feed_id)
    assert digest.content.count("<a ") == 1 and "first" in digest.content
    assert "1件" in digest.title
    marks = await _digest_marks(feed_id)
    assert marks["g1"] == digest.id and marks["g2"] == 0


@pytest.mark.asyncio
async def test_url_already_folded_into_an_earlier_digest_is_not_listed_again(
    client: AsyncClient,
) -> None:
    feed_id = await _make_feed()
    await _stage_url(feed_id, "g1", "https://x.example/p", _utc(29, 22), "first")
    assert await _build(WINDOW_END) == 1

    # 次の窓に、同じ URL の別 guid のエントリが来た
    await _stage_url(feed_id, "g2", "https://x.example/p", _utc(30, 4), "again")
    assert await _build(_utc(30, 9, 30)) == 0  # 重複しかない窓はまとめを作らない

    assert len(await _articles(feed_id)) == 1
    assert (await _digest_marks(feed_id))["g2"] == 0


@pytest.mark.asyncio
async def test_duplicate_mark_is_final_and_not_refolded(client: AsyncClient) -> None:
    feed_id = await _make_feed()
    await _stage_url(feed_id, "g1", "https://x.example/p", _utc(29, 22), "first")
    await _stage_url(feed_id, "g2", "https://x.example/p", _utc(29, 22, 5), "second")
    await _build(WINDOW_END)

    assert await _build(WINDOW_END) == 0
    assert len(await _articles(feed_id)) == 1
