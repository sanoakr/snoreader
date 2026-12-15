"""Article list, detail, state update, and search endpoints."""

import math
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import Integer, case, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

# この割合を超える保存記事に付いているタグは、好みを判別できない汎用タグとみなして
# Recommend スコアから除外する。0.3 では最頻タグ（保存 1,865 件で book が 23%）にも
# 届かず一度も発火しなかったので 0.2 に下げた
_HIGH_COVERAGE_THRESHOLD = 0.2

# Recommend に必要な一致タグの本数。1 本の偶然の一致で推薦されないようにする。
# これをスコアの下限値で表そうとすると効かない: スコアは log(n_saved / freq + 1) を
# 含むので値域が保存件数とともに広がり、タグ 1 本でも二桁のスコアが付く
# （保存 1,865 件の実測で単一一致は 5.2〜13.8 点）。一致本数なら保存が貯まっても
# 意味がズレない
_RECOMMEND_MIN_MATCHED_TAGS = 2

# 見出しスキャン表示が一度に返す最大件数。未読は通常 500 前後なので十分な余裕がある
HEADLINES_MAX = 2000

from app.config import settings
from app.database import get_session
from app.models import Article, ArticleTag, Feed, Genre, Story, Tag
from app.schemas import (
    ArticleChatRequest,
    ArticleChatResponse,
    ArticleDetail,
    ArticleOut,
    ArticleUpdate,
    ChatFollowupRequest,
    ChatSource,
    ChatSuggestionsResponse,
    DedupRequest,
    DedupResponse,
    DismissRequest,
    ExtractActionRequest,
    GenreCountOut,
    HeadlineOut,
    HeadlinesResponse,
    MarkAllReadRequest,
    MarkReadRequest,
    PaginatedArticles,
    TagSuggestion,
)
from app.services.deduplicator import dedup_articles

router = APIRouter(tags=["articles"])


@router.get("/articles", response_model=PaginatedArticles)
async def list_articles(
    feed_id: int | None = None,
    is_read: bool | None = None,
    is_saved: bool | None = None,
    tag_id: int | None = None,
    untagged: bool = False,
    genre: str | None = None,
    genre_exact: bool = False,
    dismissed: bool = False,
    sort: str = "published_at",
    order: str = "desc",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    stmt = select(Article, Feed.title.label("feed_title")).join(Feed)
    count_stmt = select(func.count()).select_from(Article)

    if feed_id is not None:
        stmt = stmt.where(Article.feed_id == feed_id)
        count_stmt = count_stmt.where(Article.feed_id == feed_id)
    if is_read is not None:
        stmt = stmt.where(Article.is_read == is_read)
        count_stmt = count_stmt.where(Article.is_read == is_read)
    if is_saved is not None:
        stmt = stmt.where(Article.is_saved == is_saved)
        count_stmt = count_stmt.where(Article.is_saved == is_saved)
    if tag_id is not None:
        stmt = stmt.where(Article.id.in_(select(ArticleTag.article_id).where(ArticleTag.tag_id == tag_id)))
        count_stmt = count_stmt.where(Article.id.in_(select(ArticleTag.article_id).where(ArticleTag.tag_id == tag_id)))
    if untagged:
        stmt = stmt.where(~Article.id.in_(select(ArticleTag.article_id)))
        count_stmt = count_stmt.where(~Article.id.in_(select(ArticleTag.article_id)))
    if genre is not None:
        from app.services.genre_scope import genre_keys

        keys = await genre_keys(session, genre, exact=genre_exact)
        stmt = stmt.where(Article.genre.in_(keys))
        count_stmt = count_stmt.where(Article.genre.in_(keys))

    # 通常の読書導線からは外し、Dismissed ビューでだけ見せる
    if dismissed:
        stmt = stmt.where(Article.dismissed_at.isnot(None))
        count_stmt = count_stmt.where(Article.dismissed_at.isnot(None))
    else:
        stmt = stmt.where(Article.dismissed_at.is_(None))
        count_stmt = count_stmt.where(Article.dismissed_at.is_(None))

    # Sort
    allowed_sorts = {"published_at", "fetched_at", "title"}
    sort_col = getattr(Article, sort) if sort in allowed_sorts else Article.published_at
    sort_col = Article.dismissed_at if dismissed else sort_col
    stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())
    stmt = stmt.offset(offset).limit(limit)

    total = (await session.execute(count_stmt)).scalar() or 0
    result = await session.execute(stmt)

    items = []
    for row in result:
        article = row[0]
        out = ArticleOut.model_validate(article)
        out.feed_title = row[1]
        items.append(out)

    return PaginatedArticles(items=items, total=total, offset=offset, limit=limit)


@router.get("/articles/genres", response_model=list[GenreCountOut])
async def get_genre_counts(session: AsyncSession = Depends(get_session)):
    """未読・未保存・未非表示の記事をジャンル別に数える。親は子の合計を含む。件数降順。"""
    from app.services.genre_classifier import OTHER_GENRE

    # 集計は変えない: 3 列だけを読む単一の group_by（本番 17,387 件で 0.16s）。
    # 親子への畳み込みは軽量な Python 処理として後段に置く。
    rows = (
        await session.execute(
            select(Article.genre, func.count().label("cnt"))
            .where(
                Article.is_read == False,  # noqa: E712
                Article.is_saved == False,  # noqa: E712
                Article.dismissed_at.is_(None),
                Article.genre.isnot(None),
            )
            .group_by(Article.genre)
        )
    ).all()
    direct = {genre: cnt for genre, cnt in rows}

    genre_rows = (
        await session.execute(select(Genre.id, Genre.key, Genre.label_ja, Genre.parent_id))
    ).all()
    label_by_key = {key: label for _gid, key, label, _parent in genre_rows}
    key_by_id = {gid: key for gid, key, _label, _parent in genre_rows}
    children_keys: dict[str, list[str]] = {}
    for _gid, key, _label, parent_id in genre_rows:
        parent_key = key_by_id.get(parent_id) if parent_id is not None else None
        if parent_key:
            children_keys.setdefault(parent_key, []).append(key)

    def node(key: str) -> GenreCountOut:
        # 階層は 2 段固定だが、将来深くなっても壊れないよう再帰で畳む
        children = [node(c) for c in children_keys.get(key, [])]
        children = [c for c in children if c.unread_count > 0]
        children.sort(key=lambda c: (-c.unread_count, c.genre))
        own = direct.get(key, 0)
        return GenreCountOut(
            genre=key,
            label_ja=label_by_key.get(key, key),
            direct_count=own,
            unread_count=own + sum(c.unread_count for c in children),
            children=children,
        )

    # トップレベル = 親を持たないジャンル + 予約キー + 定義が消えた孤児キー
    top_keys = [key for _gid, key, _label, parent_id in genre_rows if parent_id is None]
    top_keys += [
        key for key in direct if key not in label_by_key and key != OTHER_GENRE
    ]
    if OTHER_GENRE in direct:
        top_keys.append(OTHER_GENRE)

    out = [node(key) for key in top_keys]
    out = [n for n in out if n.unread_count > 0]
    for n in out:
        if n.genre == OTHER_GENRE:
            n.label_ja = "その他"
    out.sort(key=lambda n: (-n.unread_count, n.genre))
    return out


@router.get("/articles/headlines", response_model=HeadlinesResponse)
async def get_headlines(
    feed_id: int | None = None,
    is_read: bool | None = None,
    tag_id: int | None = None,
    untagged: bool = False,
    genre: str | None = None,
    genre_exact: bool = False,
    session: AsyncSession = Depends(get_session),
):
    """見出しスキャン表示用に、条件に合う記事を列だけで一括して返す。

    ジャンル別にまとめて見せるにはページ分割できない（同じジャンルが途中で切れる）。
    そのため本文・概要は読まず、必要な列だけを上限付きで全件返す。
    """
    stmt = (
        select(
            Article.id,
            Article.title,
            Article.url,
            Feed.title.label("feed_title"),
            Article.published_at,
            Article.genre,
            Article.is_read,
            Article.is_saved,
            Article.gist,
            Article.ai_summary,
            Article.story_id,
            Story.label.label("story_label"),
        )
        .join(Feed)
        .outerjoin(Story, Story.id == Article.story_id)
        .where(Article.dismissed_at.is_(None))
    )
    if feed_id is not None:
        stmt = stmt.where(Article.feed_id == feed_id)
    if is_read is not None:
        stmt = stmt.where(Article.is_read == is_read)
    # 絞り込みは GET /articles と同じ意味にそろえる（タグを選んだまま見出し表示にしても効くように）
    if tag_id is not None:
        stmt = stmt.where(Article.id.in_(select(ArticleTag.article_id).where(ArticleTag.tag_id == tag_id)))
    if untagged:
        stmt = stmt.where(~Article.id.in_(select(ArticleTag.article_id)))
    if genre is not None:
        from app.services.genre_scope import genre_keys

        keys = await genre_keys(session, genre, exact=genre_exact)
        stmt = stmt.where(Article.genre.in_(keys))

    # 1 件多く読んで、切り詰めが起きたかを判定する
    stmt = stmt.order_by(Article.published_at.desc(), Article.id.desc()).limit(HEADLINES_MAX + 1)
    rows = (await session.execute(stmt)).all()
    items = [HeadlineOut.model_validate(row._asdict()) for row in rows[:HEADLINES_MAX]]
    return HeadlinesResponse(items=items, truncated=len(rows) > HEADLINES_MAX)


@router.get("/articles/recommended", response_model=PaginatedArticles)
async def get_recommended_articles(
    sort: str = Query("score", pattern="^(score|date)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    """Return unread articles ranked by tag frequency overlap with saved articles."""
    import json as _json

    # Tag frequency map from saved articles: {tag_name: count}
    freq_stmt = (
        select(Tag.name, func.count(ArticleTag.article_id).label("freq"))
        .join(ArticleTag, Tag.id == ArticleTag.tag_id)
        .join(Article, ArticleTag.article_id == Article.id)
        .where(Article.is_saved == True)  # noqa: E712
        .group_by(Tag.name)
    )
    tag_freq: dict[str, int] = {
        row[0]: row[1] for row in (await session.execute(freq_stmt))
    }
    if not tag_freq:
        return PaginatedArticles(items=[], total=0, offset=offset, limit=limit)

    # Total saved articles — IDF denominator to penalize high-coverage tags
    n_saved: int = (
        await session.scalar(
            select(func.count()).select_from(Article).where(Article.is_saved == True)  # noqa: E712
        )
    ) or 1

    # カバレッジが閾値を超えるタグは除外（例: 全保存記事の 50% 超に付いているタグ）
    coverage_cutoff = n_saved * _HIGH_COVERAGE_THRESHOLD
    scoreable_freq = {t: f for t, f in tag_freq.items() if f <= coverage_cutoff}
    if not scoreable_freq:
        return PaginatedArticles(items=[], total=0, offset=offset, limit=limit)

    # Unread unsaved articles with pre-computed tag suggestions
    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .where(
            Article.is_read == False,  # noqa: E712
            Article.is_saved == False,  # noqa: E712
            Article.dismissed_at.is_(None),
            Article.tag_suggestions.isnot(None),
        )
    )
    rows = (await session.execute(stmt)).all()

    # Frequency-weighted score
    scored: list[tuple[float, Article, str]] = []
    for row in rows:
        article, feed_title = row[0], row[1]
        suggestions = set(_json.loads(article.tag_suggestions))
        # カバレッジ除外されたタグは「好みを判別できない」という判断なので本数に数えない
        matched = [t for t in suggestions if t in scoreable_freq]
        if len(matched) < _RECOMMEND_MIN_MATCHED_TAGS:
            continue
        score = sum(
            math.log1p(scoreable_freq[t]) * math.log(n_saved / scoreable_freq[t] + 1)
            for t in matched
        )
        scored.append((score, article, feed_title))

    def _pub_ts(a: Article) -> float:
        try:
            return datetime.fromisoformat(a.published_at).timestamp() if a.published_at else 0.0
        except (ValueError, TypeError):
            return 0.0

    if sort == "score":
        scored.sort(key=lambda x: (-x[0] if order == "desc" else x[0], -_pub_ts(x[1])))
    else:
        scored.sort(key=lambda x: (-_pub_ts(x[1]) if order == "desc" else _pub_ts(x[1])))

    total = len(scored)
    page = scored[offset: offset + limit]

    items = []
    for score, article, feed_title in page:
        out = ArticleOut.model_validate(article)
        out.feed_title = feed_title
        out.rec_score = score
        items.append(out)
    return PaginatedArticles(items=items, total=total, offset=offset, limit=limit)


@router.get("/articles/unrecommended", response_model=PaginatedArticles)
async def get_unrecommended_articles(
    sort: str = Query("date", pattern="^(date)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    """Return unread articles with zero overlap with saved article tags."""
    import json as _json

    freq_stmt = (
        select(Tag.name)
        .join(ArticleTag, Tag.id == ArticleTag.tag_id)
        .join(Article, ArticleTag.article_id == Article.id)
        .where(Article.is_saved == True)  # noqa: E712
        .distinct()
    )
    saved_tag_names: set[str] = set((await session.execute(freq_stmt)).scalars())

    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .where(
            Article.is_read == False,  # noqa: E712
            Article.is_saved == False,  # noqa: E712
            Article.dismissed_at.is_(None),
            Article.tag_suggestions.isnot(None),
        )
    )
    rows = (await session.execute(stmt)).all()

    def _pub_ts(a: Article) -> float:
        try:
            return datetime.fromisoformat(a.published_at).timestamp() if a.published_at else 0.0
        except (ValueError, TypeError):
            return 0.0

    unmatched: list[tuple[Article, str]] = []
    for row in rows:
        article, feed_title = row[0], row[1]
        suggestions = set(_json.loads(article.tag_suggestions))
        if not suggestions & saved_tag_names:
            unmatched.append((article, feed_title))

    unmatched.sort(key=lambda x: -_pub_ts(x[0]) if order == "desc" else _pub_ts(x[0]))

    total = len(unmatched)
    page = unmatched[offset: offset + limit]

    items = []
    for article, feed_title in page:
        out = ArticleOut.model_validate(article)
        out.feed_title = feed_title
        items.append(out)
    return PaginatedArticles(items=items, total=total, offset=offset, limit=limit)


@router.get("/articles/extract-failed", response_model=list[ArticleOut])
async def list_extract_failed(session: AsyncSession = Depends(get_session)):
    """本文取得に失敗した記事一覧。

    `extract_status` が NULL でない記事を返す。ただし "skipped" は
    ユーザーが明示的に諦めて要約のみへ回した状態なので、ここには含めない。
    失敗種別 (not_found / forbidden / error / empty) で優先ソート。
    """
    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .where(
            Article.extract_status.isnot(None),
            Article.extract_status != "skipped",
        )
        .order_by(Article.extract_status, Article.published_at.desc())
    )
    rows = (await session.execute(stmt)).all()
    items: list[ArticleOut] = []
    for row in rows:
        article, feed_title = row[0], row[1]
        out = ArticleOut.model_validate(article)
        out.feed_title = feed_title
        items.append(out)
    return items


@router.post("/articles/{article_id}/extract-action", response_model=dict)
async def extract_action(
    article_id: int,
    body: ExtractActionRequest,
    session: AsyncSession = Depends(get_session),
):
    """取得失敗記事に対する手動アクション: retry / skip / delete。"""
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    if body.action == "retry":
        # extract_status を NULL に戻し、Phase 0 の一時 skip もクリア。
        article.extract_status = None
        from app.services import background_processor as _bp
        _bp._extract_skip_until.pop(article_id, None)
        await session.commit()
        return {"status": "retry_queued", "article_id": article_id}

    if body.action == "skip":
        # 本文抽出は諦め、RSS summary から LLM 要約を生成する状態にする。
        article.extract_status = "skipped"
        await session.commit()
        return {"status": "skipped", "article_id": article_id}

    if body.action == "delete":
        await session.delete(article)
        await session.commit()
        return {"status": "deleted", "article_id": article_id}

    raise HTTPException(status_code=400, detail="Invalid action")


@router.get("/articles/{article_id}/related", response_model=list[ArticleOut])
async def get_related_articles(
    article_id: int,
    limit: int = Query(3, ge=1, le=10),
    session: AsyncSession = Depends(get_session),
):
    """類似タグを持つ Saved 記事をランダムに返す。

    - 参照記事に手動タグが付いていればそれを使う
    - 付いていなければ `tag_suggestions` (AI 候補) をフォールバックに使う
    - 一致は「タグ名が 1 つ以上重複」で十分とする（多様性重視）
    - ORDER BY RANDOM() で抽選し、自分自身は除外
    """
    import json as _json

    source = await session.get(Article, article_id)
    if not source:
        raise HTTPException(status_code=404, detail="Article not found")

    # Collect tag names (manual first, then AI suggestions fallback)
    manual_names: list[str] = list(
        (
            await session.execute(
                select(Tag.name)
                .join(ArticleTag, Tag.id == ArticleTag.tag_id)
                .where(ArticleTag.article_id == article_id)
            )
        ).scalars()
    )
    tag_names: list[str] = manual_names
    if not tag_names and source.tag_suggestions:
        try:
            tag_names = _json.loads(source.tag_suggestions) or []
        except (ValueError, TypeError):
            tag_names = []

    if tag_names:
        stmt = (
            select(Article, Feed.title.label("feed_title"))
            .join(Feed)
            .where(
                Article.is_saved == True,  # noqa: E712
                Article.id != article_id,
                Article.id.in_(
                    select(ArticleTag.article_id)
                    .join(Tag, Tag.id == ArticleTag.tag_id)
                    .where(Tag.name.in_(tag_names))
                ),
            )
            .order_by(func.random())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
    else:
        rows = []

    if not rows:
        # タグマッチ0件のフォールバック1: 同じフィードの Saved 記事を返す
        stmt = (
            select(Article, Feed.title.label("feed_title"))
            .join(Feed)
            .where(
                Article.is_saved == True,  # noqa: E712
                Article.id != article_id,
                Article.feed_id == source.feed_id,
            )
            .order_by(func.random())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()

    if not rows:
        # フォールバック2: 全フィードからランダムに Saved 記事を返す
        stmt = (
            select(Article, Feed.title.label("feed_title"))
            .join(Feed)
            .where(
                Article.is_saved == True,  # noqa: E712
                Article.id != article_id,
            )
            .order_by(func.random())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
    items: list[ArticleOut] = []
    for row in rows:
        article, feed_title = row[0], row[1]
        out = ArticleOut.model_validate(article)
        out.feed_title = feed_title
        items.append(out)
    return items


@router.get("/articles/{article_id}", response_model=ArticleDetail)
async def get_article(article_id: int, session: AsyncSession = Depends(get_session)):
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    if not article.content and article.url and not article.url.startswith("snoreader://"):
        from app.services.content_extractor import extract_content
        content, _status = await extract_content(article.url)
        if content:
            article.content = content
            await session.commit()

    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .options(selectinload(Article.tags))
        .where(Article.id == article_id)
    )
    result = await session.execute(stmt)
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Article not found")
    detail = ArticleDetail.model_validate(row[0])
    detail.feed_title = row[1]
    return detail


async def _auto_attach_matching_tags(session: AsyncSession, article: Article) -> int:
    """Scan existing tags against title/body and attach any matches that aren't
    already on the article. Returns the number of tags attached."""
    from app.ai.tag_matcher import match_existing_tags

    attached_result = await session.execute(
        select(ArticleTag.tag_id).where(ArticleTag.article_id == article.id)
    )
    attached_ids = set(attached_result.scalars().all())

    all_tags: list[Tag] = list((await session.execute(select(Tag))).scalars())
    if not all_tags:
        return 0

    body_text = article.content or article.ai_summary or article.summary or ""
    # Auto-tag は付与の暴走を防ぐため 1 記事あたり 3 タグまで。
    # suggest 側は候補表示なので引き続き 10 件取得する。
    matched = match_existing_tags(all_tags, article.title, body_text)

    added = 0
    for tag in matched:
        if tag.id in attached_ids:
            continue
        session.add(ArticleTag(article_id=article.id, tag_id=tag.id))
        added += 1
        if added >= 3:
            break
    return added


@router.patch("/articles/{article_id}", response_model=ArticleOut)
async def update_article(
    article_id: int,
    body: ArticleUpdate,
    session: AsyncSession = Depends(get_session),
):
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    now = datetime.now(timezone.utc).isoformat()

    if body.is_read is not None:
        article.is_read = body.is_read
        article.read_at = now if body.is_read else None

    newly_saved = False
    if body.is_saved is not None:
        newly_saved = body.is_saved and not article.is_saved
        article.is_saved = body.is_saved
        article.saved_at = now if body.is_saved else None
        if newly_saved:
            # 非表示ビューや検索から「これは残す」と保存する救出動線を塞がないよう、
            # 非表示を解除する。解除しないと Saved ビュー/カウントに出てこなくなる。
            article.dismissed_at = None

    # 保存時に既存タグを自動付与することはしない。同じキーワードマッチ結果は
    # リーダーの「Suggested:」チップに出ていて 1 タップで付けられる一方、
    # 自動付与は「未タグの記事を保存した直後」= まさに手動でタグを付けようと
    # している場面で必ず発動し、しかも PATCH の応答に tags が無いため
    # 次の再取得まで見えない。付けた覚えのないタグが後から現れる形になっていた。
    # 明示操作の一括付与 (POST /articles/auto-tag-saved) はそのまま残す。

    await session.commit()
    await session.refresh(article)
    out = ArticleOut.model_validate(article)
    # フロントは応答を既存キャッシュへ {...old, ...result} でマージするため、
    # feed_title が null のままだとリーダーのフィード名が既読化・保存のたびに消える。
    feed = await session.get(Feed, article.feed_id)
    out.feed_title = feed.title if feed else None
    return out


@router.post("/articles/auto-tag-saved", response_model=dict)
async def auto_tag_saved_articles(session: AsyncSession = Depends(get_session)):
    """Saved 記事の自動タグ付け。

    - 0 タグ: 既存タグのキーワードマッチで付与（最大 3 件）
    - 1〜3 タグ: スキップ
    - 4 タグ以上: 既存タグを全て剥がしてから再マッチ（最大 3 件） — 過去のタグ汚染を一掃する
    """
    stmt = (
        select(Article)
        .options(selectinload(Article.tags))
        .where(Article.is_saved == True)  # noqa: E712
    )
    saved_articles = (await session.execute(stmt)).scalars().all()

    processed = 0
    attached_total = 0
    for article in saved_articles:
        current_count = len(article.tags or [])
        if 1 <= current_count <= 3:
            continue
        if current_count >= 4:
            # ORM の関係代入に任せて article_tags の DELETE を生成させる。
            # 直接 delete() すると ORM の関係キャッシュと食い違い StaleDataError になる。
            article.tags = []
            await session.flush()
        added = await _auto_attach_matching_tags(session, article)
        if added:
            attached_total += added
            processed += 1
    await session.commit()
    return {"processed": processed, "attached": attached_total}


@router.post("/articles/mark-all-read", response_model=dict)
async def mark_all_read(
    body: MarkAllReadRequest,
    session: AsyncSession = Depends(get_session),
):
    now = datetime.now(timezone.utc).isoformat()
    # 非表示記事は既読化しない（既読化すると article_cleanup の自動削除保護が外れる）。
    # 全体 / feed_id 指定の経路もここで塞ぐ（genre 指定は下でさらに絞る）。
    stmt = select(Article).where(
        Article.is_read == False,  # noqa: E712
        Article.dismissed_at.is_(None),
    )
    if body.feed_id is not None:
        stmt = stmt.where(Article.feed_id == body.feed_id)
    if body.genre is not None:
        from app.services.genre_scope import genre_keys

        # 一括 dismiss が保存済みを保護する以上、genre 一括だけ保護しないのは非対称
        keys = await genre_keys(session, body.genre, exact=body.genre_exact)
        stmt = stmt.where(
            Article.genre.in_(keys),
            Article.is_saved == False,  # noqa: E712
        )

    result = await session.execute(stmt)
    articles = result.scalars().all()
    count = 0
    for article in articles:
        article.is_read = True
        article.read_at = now
        count += 1
    await session.commit()
    return {"marked": count}


@router.post("/articles/mark-read", response_model=dict)
async def mark_read(
    body: MarkReadRequest,
    session: AsyncSession = Depends(get_session),
):
    """id を指定して既読・未読をまとめて切り替える。返す ids は実際に値が変わった記事だけ。

    Undo はこの ids を is_read=false で送り直すので、もともと既読だった記事を
    未読に戻してしまうことがない。FTS トリガーで UPDATE のたびに本文が再索引されるため、
    ORM で記事を読み込まず、値が変わる行だけを 1 回の UPDATE で更新する。
    非表示記事は対象外（既読化すると article_cleanup の自動削除保護が外れる）。
    """
    changed = (
        await session.execute(
            select(Article.id).where(
                Article.id.in_(body.ids),
                Article.is_read != body.is_read,
                Article.dismissed_at.is_(None),
            )
        )
    ).scalars().all()
    changed = sorted(changed)
    if changed:
        read_at = datetime.now(timezone.utc).isoformat() if body.is_read else None
        await session.execute(
            update(Article)
            .where(Article.id.in_(changed))
            .values(is_read=body.is_read, read_at=read_at)
        )
        await session.commit()
    return {"updated": len(changed), "ids": changed}


def _dismiss_targets(body: DismissRequest, *, restoring: bool, keys: list[str] | None):
    """dismiss / undismiss の対象を絞る WHERE 条件を組む。

    keys は genre を子孫まで展開したキー一覧（genre 指定が無ければ None）。
    """
    conds = []
    if body.ids:
        conds.append(Article.id.in_(body.ids))
    elif keys:
        conds.append(Article.genre.in_(keys))
        if not restoring:
            # UI の確認ダイアログは「未読 N 件」の unread_count を見せているので、
            # 実処理も未読に限定しないと確認件数と実処理件数がずれる（既読混入で桁違いになる）
            conds.append(Article.is_read == False)  # noqa: E712
    if restoring:
        conds.append(Article.dismissed_at.isnot(None))
    else:
        # 保存済みは常に保護する。誤って束で捨てても資料が消えないようにするため
        conds.append(Article.is_saved == False)  # noqa: E712
        conds.append(Article.dismissed_at.is_(None))
    return conds


@router.post("/articles/dismiss", response_model=dict)
async def dismiss_articles(
    body: DismissRequest, session: AsyncSession = Depends(get_session)
):
    """記事を一覧から外す。is_read は変えないので自動削除の対象にならない。"""
    if not body.ids and not body.genre:
        raise HTTPException(status_code=422, detail="Either genre or ids is required")

    from app.services.genre_scope import genre_keys

    keys = (
        await genre_keys(session, body.genre, exact=body.genre_exact)
        if body.genre
        else None
    )
    now = datetime.now(timezone.utc).isoformat()
    articles = (
        await session.execute(
            select(Article).where(*_dismiss_targets(body, restoring=False, keys=keys))
        )
    ).scalars().all()
    for article in articles:
        article.dismissed_at = now
    await session.commit()
    # Undo (undismiss) がこの操作だけを取り消せるよう、対象 id を返す
    return {"dismissed": len(articles), "ids": [a.id for a in articles]}


@router.post("/articles/undismiss", response_model=dict)
async def undismiss_articles(
    body: DismissRequest, session: AsyncSession = Depends(get_session)
):
    """一度非表示にした記事を通常の一覧に戻す。"""
    if not body.ids and not body.genre:
        raise HTTPException(status_code=422, detail="Either genre or ids is required")

    from app.services.genre_scope import genre_keys

    keys = (
        await genre_keys(session, body.genre, exact=body.genre_exact)
        if body.genre
        else None
    )
    articles = (
        await session.execute(
            select(Article).where(*_dismiss_targets(body, restoring=True, keys=keys))
        )
    ).scalars().all()
    for article in articles:
        article.dismissed_at = None
    await session.commit()
    return {"restored": len(articles)}


@router.post("/articles/dedup", response_model=DedupResponse)
async def dedup_articles_endpoint(
    body: DedupRequest,
    session: AsyncSession = Depends(get_session),
):
    """フィード横断の重複記事を検出して削除する（はてなブックマーク由来を優先削除）。"""
    result = await dedup_articles(session, dry_run=body.dry_run, refresh_keys=True)
    return DedupResponse(**result)


@router.post("/articles/{article_id}/extract", response_model=ArticleDetail)
async def extract_article_content(
    article_id: int,
    session: AsyncSession = Depends(get_session),
):
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    from app.services.feed_digest import DIGEST_GUID_PREFIX

    # まとめ記事の url はサイトの入口。取り直すとリストが入口の本文に置き換わって戻せない
    if article.guid.startswith(DIGEST_GUID_PREFIX):
        raise HTTPException(status_code=409, detail="Digest articles cannot be re-extracted")

    from app.services.content_extractor import extract_content

    content, _status = await extract_content(article.url)
    if content:
        article.content = content

        from app.ai.processor import summarize_and_tag
        from app.ai.task_queue import PRIORITY_FOREGROUND
        existing = await session.execute(select(Tag.name))
        existing_names = list(existing.scalars())
        text = content or article.summary or ""
        summary, pairs = await summarize_and_tag(
            article.title, text, existing_tags=existing_names, priority=PRIORITY_FOREGROUND
        )
        if summary:
            article.ai_summary = summary
            if pairs:
                import json as _json
                article.tag_suggestions = _json.dumps([en for en, _ in pairs])

        await session.commit()

    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .options(selectinload(Article.tags))
        .where(Article.id == article_id)
    )
    result = await session.execute(stmt)
    row = result.one()
    detail = ArticleDetail.model_validate(row[0])
    detail.feed_title = row[1]
    return detail


@router.post("/articles/{article_id}/summarize", response_model=ArticleDetail)
async def summarize_article(
    article_id: int,
    session: AsyncSession = Depends(get_session),
):
    """Generate AI summary for an article."""
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    from app.ai.summarizer import summarize_article as _summarize
    from app.ai.task_queue import PRIORITY_FOREGROUND

    text = article.content or article.summary or ""
    summary = await _summarize(article.title, text, priority=PRIORITY_FOREGROUND)
    if summary is None:
        raise HTTPException(status_code=503, detail="LLM server unavailable")

    article.ai_summary = summary
    await session.commit()

    stmt = (
        select(Article, Feed.title.label("feed_title"))
        .join(Feed)
        .options(selectinload(Article.tags))
        .where(Article.id == article_id)
    )
    result = await session.execute(stmt)
    row = result.one()
    detail = ArticleDetail.model_validate(row[0])
    detail.feed_title = row[1]
    return detail


@router.post("/articles/{article_id}/suggest-tags", response_model=list[TagSuggestion])
async def suggest_article_tags(
    article_id: int,
    session: AsyncSession = Depends(get_session),
):
    """Return tag suggestions merged from existing-tag keyword match + LLM candidates."""
    import json as _json
    from app.ai.tag_matcher import match_existing_tags

    stmt = (
        select(Article)
        .options(selectinload(Article.tags))
        .where(Article.id == article_id)
    )
    article = (await session.execute(stmt)).scalar_one_or_none()
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    body_text = article.content or article.ai_summary or article.summary or ""

    all_tags: list[Tag] = list((await session.execute(select(Tag))).scalars())
    tag_by_name: dict[str, Tag] = {t.name: t for t in all_tags}

    matched = match_existing_tags(all_tags, article.title, body_text)

    llm_names: list[str] = []
    if article.tag_suggestions:
        try:
            llm_names = _json.loads(article.tag_suggestions)
        except (ValueError, TypeError):
            llm_names = []

    attached_ids = {t.id for t in (article.tags or [])}
    seen: set[str] = set()
    out: list[TagSuggestion] = []

    for t in matched:
        if t.id in attached_ids or t.name in seen:
            continue
        seen.add(t.name)
        out.append(TagSuggestion(name=t.name, name_ja=t.name_ja))

    for en in llm_names:
        if en in seen:
            continue
        seen.add(en)
        existing = tag_by_name.get(en)
        if existing and existing.id in attached_ids:
            continue
        out.append(TagSuggestion(
            name=en,
            name_ja=existing.name_ja if existing else None,
        ))

    if out:
        return out

    # Fallback: LLM で新規生成
    from app.ai.processor import summarize_and_tag
    from app.ai.task_queue import PRIORITY_FOREGROUND

    existing_names = [t.name for t in all_tags]
    _, pairs = await summarize_and_tag(
        article.title, body_text, existing_tags=existing_names, priority=PRIORITY_FOREGROUND
    )
    if not pairs:
        raise HTTPException(status_code=503, detail="LLM server unavailable or no tags generated")
    return [TagSuggestion(name=en, name_ja=ja) for en, ja in pairs]


_CHAT_SYSTEM_PROMPT = (
    "You are a helpful assistant answering questions about a specific news article. "
    "The article below is your primary context. When the answer is not in the article, "
    "answer anyway using the web search results provided (if any) and your own general "
    "knowledge — do not refuse just because the article does not cover it.\n"
    "Rules:\n"
    "- State explicitly when information comes from outside the article, so the user can "
    "tell the article apart from background knowledge.\n"
    "- Never present an uncertain fact as if it were certain; say you are unsure instead.\n"
    "- Answer in conversational prose (complete sentences), NOT bullet points or lists, "
    "unless the user explicitly asks for a list.\n"
    "- Do NOT output template headers like 'SUMMARY:', 'TAGS:', or similar.\n"
    "- Do NOT start lines with '・', '-', '*', or numbered markers.\n"
    "- Answer in the user's language (Japanese if the user writes in Japanese).\n"
    # 生成トークン数が応答時間をそのまま決める（プロンプト長はほぼ効かない）。
    # 1-3 段落 = 200-300 tok で約 9 秒かかっていたのを、2-4 文 = 130 tok 前後に絞って半減させる
    "- Keep answers to 2-4 sentences. Only go longer if the user explicitly asks for detail."
)
_CHAT_CONTEXT_LIMIT = 4000  # 記事本文をプロンプトに埋め込む際の文字数上限
_CHAT_SEARCH_USAGE = (
    "Additional web search results (use these to supplement the article "
    "when the answer is not in the article itself)."
)
_CHAT_SEARCH_FORCED_USAGE = (
    "Web search results for the user's question. The article and your own knowledge may "
    "be out of date or silent on this, so treat these results as the primary evidence "
    "for anything beyond the article, and do not contradict them from memory."
)
_CHAT_HISTORY_LIMIT = 10    # クライアント履歴の最大保持ターン数
# 同じ一文を max_tokens まで繰り返す暴走を抑える。0.5 は実測で回答長の中央値を
# 211 -> 186 字に変えるだけで内容に影響しなかった値（大きくすると脱線が増える）
_CHAT_FREQUENCY_PENALTY = 0.5


@router.post("/articles/{article_id}/chat", response_model=ArticleChatResponse)
async def chat_about_article(
    article_id: int,
    body: ArticleChatRequest,
    session: AsyncSession = Depends(get_session),
):
    """Article-scoped Q&A. Optionally performs a web search when the user asks for it."""
    from app.ai.llm_client import chat_completion
    from app.ai.task_queue import PRIORITY_FOREGROUND
    from app.services import web_search

    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    # 本文ソース優先順: content > ai_summary > summary
    context_text = (article.content or article.ai_summary or article.summary or "")[:_CHAT_CONTEXT_LIMIT]

    system_content = (
        f"{_CHAT_SYSTEM_PROMPT}\n\n"
        f"Article title: {article.title}\n\n"
        f"Article content:\n{context_text}"
    )

    # Web 検索トリガー判定 → ヒットすればクエリを記事タイトル + ユーザー発言で投げる
    search_used = False
    sources: list[ChatSource] = []
    if body.force_web_search or web_search.needs_web_search(body.message):
        # 通常トリガー時は記事タイトルを混ぜない（ユーザーが記事外の話題を調べたがっていることが多い）。
        # 強制検索は「この件はいつから？」のような指示語だけの質問でも当たるよう、
        # タイトル・会話・質問から LLM で検索語を作る（失敗時はタイトル + 質問）
        query = body.message
        if body.force_web_search:
            from app.ai.search_query import build_search_query

            query = await build_search_query(article.title, body.message, body.history)
        results = await web_search.search(query)
        if results:
            search_used = True
            sources = [ChatSource(title=r["title"], url=r["url"]) for r in results]
            # 強制検索はニュースなど記事にも学習データにも無い話題が前提。
            # 補足扱いだとモデルが検索結果を無視して記憶で答えるので、主な根拠として使わせる
            usage = _CHAT_SEARCH_FORCED_USAGE if body.force_web_search else _CHAT_SEARCH_USAGE
            system_content += (
                "\n\n"
                f"{usage} Cite sources inline by the bracketed number when you use them:\n\n"
                f"{web_search.format_results_for_llm(results)}"
            )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
    for m in body.history[-_CHAT_HISTORY_LIMIT:]:
        messages.append({"role": m.role, "content": m.content})
    messages.append({"role": "user", "content": body.message})

    reply = await chat_completion(
        messages,
        max_tokens=2048,
        temperature=0.3,
        priority=PRIORITY_FOREGROUND,
        frequency_penalty=_CHAT_FREQUENCY_PENALTY,
    )
    if reply is None:
        raise HTTPException(status_code=503, detail="LLM server unavailable")
    return ArticleChatResponse(
        message=reply.strip(),
        search_used=search_used,
        sources=sources,
    )


@router.get("/articles/{article_id}/chat-suggestions", response_model=ChatSuggestionsResponse)
async def get_chat_suggestions(
    article_id: int,
    generate: bool = Query(False, description="未生成なら LLM で生成する"),
    session: AsyncSession = Depends(get_session),
):
    """Suggested follow-up questions for the article chat panel.

    Cached in ``Article.chat_suggestions``. The default (``generate=false``) never
    calls the LLM, so simply opening an article costs nothing — generation is an
    explicit user action.
    """
    import json as _json

    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    if article.chat_suggestions:
        try:
            cached = _json.loads(article.chat_suggestions)
        except ValueError:
            cached = []
        if cached:
            return ChatSuggestionsResponse(questions=cached, generated=False)

    if not generate:
        return ChatSuggestionsResponse(questions=[], generated=False)

    from app.ai.question_suggester import suggest_questions
    from app.ai.task_queue import PRIORITY_FOREGROUND

    text_source = article.content or article.ai_summary or article.summary or ""
    questions = await suggest_questions(
        article.title, text_source, priority=PRIORITY_FOREGROUND
    )
    if not questions:
        raise HTTPException(status_code=503, detail="LLM server unavailable")

    article.chat_suggestions = _json.dumps(questions, ensure_ascii=False)
    await session.commit()
    return ChatSuggestionsResponse(questions=questions, generated=True)


@router.post("/articles/{article_id}/chat-suggestions", response_model=ChatSuggestionsResponse)
async def refresh_chat_suggestions(
    article_id: int,
    body: ChatFollowupRequest,
    session: AsyncSession = Depends(get_session),
):
    """Next questions to ask, given the conversation so far.

    Deliberately **not** cached on the article: these depend on the conversation,
    and storing them would make ``chat_suggestions`` — the per-article opening
    questions served by the GET above — reflect one reader's chat session.
    """
    article = await session.get(Article, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    from app.ai.question_suggester import suggest_followup_questions
    from app.ai.task_queue import PRIORITY_FOREGROUND

    text_source = article.content or article.ai_summary or article.summary or ""
    questions = await suggest_followup_questions(
        article.title,
        text_source,
        [m.model_dump() for m in body.history],
        priority=PRIORITY_FOREGROUND,
    )
    if not questions:
        raise HTTPException(status_code=503, detail="LLM server unavailable")
    return ChatSuggestionsResponse(questions=questions, generated=True)


_BULK_TAG_BATCH = 10  # max articles per batch


@router.post("/articles/ai-tag-saved", response_model=dict)
async def ai_tag_saved_articles(
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
):
    """Run AI tag suggestions on saved articles without tags and auto-assign them (max 10 per call)."""
    stmt = select(Article).where(Article.is_saved == True).options(selectinload(Article.tags))  # noqa: E712
    result = await session.execute(stmt)
    untagged_ids = [a.id for a in result.scalars() if not a.tags]
    batch = untagged_ids[:_BULK_TAG_BATCH]
    if batch:
        background_tasks.add_task(_bulk_tag_job, batch)
    return {"queued": len(batch), "remaining": len(untagged_ids) - len(batch)}


async def _bulk_tag_job(article_ids: list[int]) -> None:
    """Background task: batch-assign AI tags to saved articles."""
    from app.ai.tagger import suggest_tags
    from app.database import async_session

    async with async_session() as session:
        # Fetch existing tags once and share across all articles
        existing_result = await session.execute(select(Tag))
        existing_names = [t.name for t in existing_result.scalars()]

        for article_id in article_ids:
            article = await session.get(Article, article_id)
            if not article:
                continue
            text = article.content or article.summary or ""
            pairs = await suggest_tags(article.title, text, existing_tags=existing_names)
            for tag_name, tag_name_ja in pairs:
                result = await session.execute(select(Tag).where(Tag.name == tag_name))
                tag = result.scalar_one_or_none()
                if not tag:
                    tag = Tag(name=tag_name, name_ja=tag_name_ja)
                    session.add(tag)
                    await session.flush()
                elif tag_name_ja and not tag.name_ja:
                    tag.name_ja = tag_name_ja
                dup = await session.execute(
                    select(ArticleTag).where(
                        ArticleTag.article_id == article_id,
                        ArticleTag.tag_id == tag.id,
                    )
                )
                if not dup.scalar_one_or_none():
                    session.add(ArticleTag(article_id=article_id, tag_id=tag.id))
            await session.commit()


@router.post("/articles/regenerate-tag-suggestions", response_model=dict)
async def regenerate_tag_suggestions(
    session: AsyncSession = Depends(get_session),
):
    """既存の tag_suggestions を NULL に戻し、background processor の Phase 2 に再生成させる。

    Issue #11: 初期プロンプトで付与された汎用タグ (ai/technology/news など) を
    修正後のプロンプトで生成し直すための管理用エンドポイント。
    """
    result = await session.execute(
        update(Article)
        .where(Article.tag_suggestions.isnot(None))
        .values(tag_suggestions=None)
    )
    await session.commit()
    return {"cleared": result.rowcount or 0}


@router.post("/articles/regenerate-summaries", response_model=dict)
async def regenerate_summaries(
    session: AsyncSession = Depends(get_session),
):
    """既存の ai_summary を NULL に戻し、background processor の Phase 1 に再生成させる。

    AIサマリー改善（タイトル重複排除・結論必須・1〜9項目化）のプロンプト変更を
    既存記事にも反映するための管理用エンドポイント。

    副作用: Phase 1 は summarize_and_tag で要約とタグを同時生成するため、
    対象記事の tag_suggestions も併せて上書きされる（許容済み）。
    """
    result = await session.execute(
        update(Article)
        .where(Article.ai_summary.isnot(None))
        .values(ai_summary=None)
    )
    await session.commit()
    return {"cleared": result.rowcount or 0}


@router.post("/articles/reclassify-genres", response_model=dict)
async def reclassify_genres(session: AsyncSession = Depends(get_session)):
    """辞書を直接いじった後などに全件を分類し直す。"""
    from app.services.genre_classifier import reclassify_all

    changed = await reclassify_all(session)
    await session.commit()
    return {"reclassified": changed}


@router.get("/ai/status")
async def ai_status(session: AsyncSession = Depends(get_session)):
    """Check LLM availability and background processing queue depth."""
    from app.ai.llm_client import is_available
    from app.ai.task_queue import queue_depth
    from app.services.background_processor import is_running

    available = await is_available()
    pending_summary = await session.scalar(
        select(func.count()).select_from(Article).where(Article.ai_summary.is_(None))
    )
    pending_tags = await session.scalar(
        select(func.count()).select_from(Article).where(
            Article.ai_summary.isnot(None), Article.tag_suggestions.is_(None)
        )
    )
    pending_questions = await session.scalar(
        select(func.count()).select_from(Article).where(
            Article.ai_summary.isnot(None), Article.chat_suggestions.is_(None)
        )
    )
    return {
        "available": available,
        "base_url": settings.llm_base_url,
        "running": is_running(),
        "queue_depth": queue_depth(),
        "pending_summary": pending_summary,
        "pending_tags": pending_tags,
        "pending_questions": pending_questions,
    }


def _like_pattern(token: str) -> str:
    """LIKE のメタ文字 (% _ \\) をエスケープして部分一致用パターンを返す。"""
    escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/search", response_model=PaginatedArticles)
async def search_articles(
    q: str = Query(..., min_length=1),
    feed_id: int | None = None,
    is_saved: bool | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
):
    tokens = [t for t in q.split() if t]
    if not tokens:
        return PaginatedArticles(items=[], total=0, offset=offset, limit=limit)

    # 全文検索は articles_fts への LIKE で実装する。
    # trigram トークナイザは LIKE 検索を内部のトリグラムインデックスで高速化し、
    # かつ MATCH と異なり 2 文字以下のクエリ（「睡眠」「日本」など）や FTS5 の
    # 演算子記号 (/ + : 等) を含むクエリでも安全に動作する。
    where_clauses: list[str] = []
    params: dict[str, str] = {}
    for idx, token in enumerate(tokens):
        key = f"q{idx}"
        params[key] = _like_pattern(token)
        where_clauses.append(
            f"(title LIKE :{key} ESCAPE '\\' "
            f"OR summary LIKE :{key} ESCAPE '\\' "
            f"OR content LIKE :{key} ESCAPE '\\')"
        )
    sql = f"SELECT rowid FROM articles_fts WHERE {' AND '.join(where_clauses)}"
    fts_result = await session.execute(text(sql), params)
    matching_ids = [row[0] for row in fts_result]

    if not matching_ids:
        return PaginatedArticles(items=[], total=0, offset=offset, limit=limit)

    stmt = select(Article, Feed.title.label("feed_title")).join(Feed).where(Article.id.in_(matching_ids))
    count_stmt = select(func.count()).select_from(Article).where(Article.id.in_(matching_ids))

    if feed_id is not None:
        stmt = stmt.where(Article.feed_id == feed_id)
        count_stmt = count_stmt.where(Article.feed_id == feed_id)
    if is_saved is not None:
        stmt = stmt.where(Article.is_saved == is_saved)
        count_stmt = count_stmt.where(Article.is_saved == is_saved)

    total = (await session.execute(count_stmt)).scalar() or 0
    # 新しい記事から順に並べる。公開日が無い記事は fetched_at で代替し
    # （article_cleanup と同じ扱い）、同時刻は id 降順で順序を安定させる。
    stmt = stmt.order_by(
        func.coalesce(Article.published_at, Article.fetched_at).desc(),
        Article.id.desc(),
    )
    stmt = stmt.offset(offset).limit(limit)
    result = await session.execute(stmt)

    items = []
    for row in result:
        article = row[0]
        out = ArticleOut.model_validate(article)
        out.feed_title = row[1]
        items.append(out)

    return PaginatedArticles(items=items, total=total, offset=offset, limit=limit)


@router.get("/stats", response_model=list[dict])
async def get_stats(session: AsyncSession = Depends(get_session)):
    stmt = (
        select(
            Feed.id,
            Feed.title,
            func.count().label("total"),
            func.sum(case((Article.is_read == False, 1), else_=0)).label("unread"),  # noqa: E712
        )
        .join(Article, isouter=True)
        .group_by(Feed.id)
    )
    result = await session.execute(stmt)
    return [
        {"feed_id": row[0], "feed_title": row[1], "total": row[2] or 0, "unread": row[3] or 0}
        for row in result
    ]
