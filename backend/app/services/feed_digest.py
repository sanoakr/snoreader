"""まとめ表示フィードのダイジェスト記事を作る。

まとめ表示フィード（Feed.digest_interval_hours が設定済み）のエントリは articles ではなく
digest_items に入る（feed_fetcher）。ここでは、終わった窓ごとにそのエントリを 1 件の
記事（リンク付きタイトルのリスト）にまとめ、まとめ済みの印を付ける。

窓は JST の 0 時起点で並べ、各エントリの fetched_at で振り分ける。published_at は使わない:
日付だけを持つフィードは全件が同じ午前 0 時になり、窓を分けられない。
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Article, DigestItem, Feed
from app.schemas import _ALLOWED_DIGEST_HOURS  # noqa: F401  (窓の長さの許容値は schemas が持つ)
from app.services.deduplicator import normalize_url

logger = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))
# まとめ記事の guid の接頭辞（まとめ記事かどうかの判定に使う）
DIGEST_GUID_PREFIX = "digest:"
# 設定を切ったあとにステージング済みのエントリが残っていたときの窓の長さ
DEFAULT_DIGEST_HOURS = 6


def window_bounds(fetched_at: datetime, interval_hours: int) -> tuple[datetime, datetime]:
    """fetched_at を含む窓 [start, end) を、JST の 0 時起点で返す（UTC の aware datetime）。"""
    jst = fetched_at.astimezone(JST)
    start_hour = (jst.hour // interval_hours) * interval_hours
    start = jst.replace(hour=start_hour, minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=interval_hours)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _hour_label(dt_jst: datetime, start_jst: datetime) -> str:
    # 18:00–24:00 のように、日をまたぐ終端は 00 ではなく 24 と書く
    hour = 24 if dt_jst.date() != start_jst.date() and dt_jst.hour == 0 else dt_jst.hour
    return f"{hour:02d}:00"


def _digest_title(feed: Feed, start: datetime, end: datetime, count: int) -> str:
    start_jst, end_jst = start.astimezone(JST), end.astimezone(JST)
    name = feed.title or feed.url
    return (
        f"{name}（{start_jst.month}/{start_jst.day} "
        f"{_hour_label(start_jst, start_jst)}–{_hour_label(end_jst, start_jst)}・{count}件）"
    )


def _safe_href(url: str) -> str | None:
    """http(s) の絶対 URL だけを返す。フィード由来の URL は信用しない（javascript: 等を弾く）。"""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() in ("http", "https") and parts.hostname:
        return url.strip()
    return None


def _digest_content(items: list[DigestItem]) -> str:
    rows: list[str] = []
    for i in items:
        label = html.escape(i.title or i.url)
        href = _safe_href(i.url)
        if href is None:
            # リンクにできない URL でも、まとめに入ったことが分かるよう項目は残す
            rows.append(f"<li>{label}</li>")
            continue
        rows.append(
            f'<li><a href="{html.escape(href, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">{label}</a></li>'
        )
    return "<ul>\n" + "\n".join(rows) + "\n</ul>"


async def _unique_guid(session: AsyncSession, feed_id: int, base: str) -> str:
    """窓が閉じたあとに遅れて入ったエントリは、既存のまとめを書き換えず ':2' 以降の別記事にする。"""
    existing = await session.scalar(
        select(func.count())
        .select_from(Article)
        .where(Article.feed_id == feed_id, or_(Article.guid == base, Article.guid.like(f"{base}:%")))
    )
    return base if not existing else f"{base}:{existing + 1}"


async def build_digests(session: AsyncSession, now: datetime) -> int:
    """終わった窓のエントリをまとめ記事にする。作ったまとめ記事の数を返す。"""
    feeds = {f.id: f for f in (await session.execute(select(Feed))).scalars()}
    pending = (
        await session.execute(
            select(DigestItem)
            .where(DigestItem.digest_article_id.is_(None))
            .order_by(DigestItem.fetched_at)
        )
    ).scalars().all()

    groups: dict[tuple[int, datetime], list[DigestItem]] = {}
    for item in pending:
        feed = feeds.get(item.feed_id)
        if feed is None:
            continue
        hours = feed.digest_interval_hours or DEFAULT_DIGEST_HOURS
        start, end = window_bounds(datetime.fromisoformat(item.fetched_at), hours)
        if end > now:
            continue  # まだ開いている窓
        groups.setdefault((item.feed_id, start), []).append(item)

    created = 0
    for (feed_id, start), items in groups.items():
        feed = feeds[feed_id]
        hours = feed.digest_interval_hours or DEFAULT_DIGEST_HOURS
        _, end = window_bounds(start, hours)
        guid = await _unique_guid(session, feed_id, f"{DIGEST_GUID_PREFIX}{feed_id}:{start.isoformat()}")
        # 重複排除は normalized_url が同じ記事を 1 件に畳んで残りを消す。guid は
        # (フィード, 窓, 遅れの番号) ごとに一意なので、それを URL に入れる。窓だけだと ':2' の
        # まとめや、site_url が同じ別フィードのまとめが「重複」として消され、中のエントリは
        # まとめ済みの印だけ残って二度と表示されなくなる
        base = feed.site_url or feed.url
        url = f"{base}{'&' if '?' in base else '?'}digest={quote(guid, safe='')}"
        article = Article(
            feed_id=feed_id,
            guid=guid,
            url=url,
            normalized_url=normalize_url(url),
            title=_digest_title(feed, start, end, len(items)),
            summary="\n".join(i.title or i.url for i in items),
            content=_digest_content(items),
            published_at=end.isoformat(),
            fetched_at=now.isoformat(),
            # LLM の各フェーズに拾わせない（Phase 0 は content が NULL、Phase 1 は ai_summary が
            # NULL、Phase 2/3 は tag_suggestions / chat_suggestions が NULL の記事だけを選ぶ）
            ai_summary=f"{len(items)} 件のまとめ",
            tag_suggestions="[]",
            chat_suggestions="[]",
        )
        session.add(article)
        await session.flush()
        await session.execute(
            update(DigestItem)
            .where(
                DigestItem.feed_id == feed_id,
                DigestItem.guid.in_([i.guid for i in items]),
            )
            .values(digest_article_id=article.id)
        )
        await session.commit()
        created += 1

    return created
