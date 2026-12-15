"""未保存かつ既読の記事を、保持期間を過ぎた時点で自動削除する。

読み終えて保存していない記事は一時的な情報とみなし、ストレージの肥大化を
防ぐため一定期間後に削除する。保存済み記事や未読記事は対象外。
非表示（dismissed_at）記事も対象外— 非表示は既読化ではないため
（`is_read` を立てる経路が別に生まれても、ここで最終防御する）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Article, Story

logger = logging.getLogger(__name__)


async def delete_empty_stories(session: AsyncSession) -> int:
    """所属記事が 1 件も無い話題（stories）を削除し、削除件数を返す。

    記事の削除（掃除・重複整理）で空になった話題は、候補にも表示にも出ないので残す意味がない。
    記事側の story_id は ON DELETE SET NULL なので、空の話題を消しても記事には影響しない。
    """
    result = await session.execute(
        delete(Story).where(~Story.id.in_(select(Article.story_id).where(Article.story_id.isnot(None))))
    )
    await session.commit()
    return result.rowcount or 0


async def cleanup_old_articles(session: AsyncSession) -> int:
    """保持期間を過ぎた未保存の既読記事を削除し、削除件数を返す。

    基準日時は published_at を優先し、NULL の場合は fetched_at を使う。
    """
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=settings.article_retention_days)
    ).isoformat()

    stmt = select(Article).where(
        Article.is_saved == False,  # noqa: E712
        Article.is_read == True,  # noqa: E712
        Article.dismissed_at.is_(None),  # 非表示は既読化ではないので自動削除の対象にしない
        func.coalesce(Article.published_at, Article.fetched_at) < cutoff,
    )
    targets = (await session.execute(stmt)).scalars().all()

    for article in targets:
        await session.delete(article)

    deleted = len(targets)
    if deleted:
        await session.commit()
    # 記事の削除で空になった話題もここで片付ける（話題は記事から削除されないため）
    await delete_empty_stories(session)

    logger.info(
        "Cleaned up %d old unsaved articles (retention=%d days)",
        deleted,
        settings.article_retention_days,
    )
    return deleted
