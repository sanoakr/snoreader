"""Continuous background processor for AI article enrichment.

Replaces the APScheduler-based _summarize_job. Runs as persistent asyncio tasks:
one Phase 0 (extraction) loop, _PHASE1_WORKERS concurrent Phase 1 (summary+tags)
loops on the task_queue "bulk" lane, one Phase 2 (tag backfill) loop on the
"reserved" lane shared with foreground requests, and one Phase 3 (chat question
suggestions) loop back on the "bulk" lane at PRIORITY_IDLE, one Phase 4 (reference
summaries of Saved articles for kioku) loop on the "reserved" lane, and one Phase 5 (headline
gist line + story bundle for unread articles) loop on the "bulk" lane — see app/ai/task_queue.py
for why this split exists (slab-llm's Ollama backend handles a couple of concurrent
chat completions well but foreground responsiveness still needs a guaranteed-free lane).

Uses a single combined LLM call (summarize_and_tag) because the local model
can only generate tag pairs reliably as part of a structured SUMMARY+TAGS output.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select

logger = logging.getLogger(__name__)

_SLEEP_IDLE = 10
_SKIP_DURATION = 300  # seconds to skip an article after failure
_SHORT_CONTENT_THRESHOLD = 100  # summary shorter than this triggers auto-extraction
_PHASE1_WORKERS = 2  # matches task_queue's "bulk" lane worker count
_STOP_TIMEOUT = 5.0  # 停止を待つ上限秒数（無期限に待たない）

_processor_tasks: list[asyncio.Task[None]] = []
# Phase 0 (本文抽出) と Phase 1/2 (LLM) の skip 辞書を分離する。
# 以前は 1 つの dict を共有しており、本文抽出で 5 分 skip された記事が
# LLM 要約側でも同時に抑制されてしまい、RSS summary で要約できる記事が
# 永久にスタックしてしまう問題があった。
_extract_skip_until: dict[int, float] = {}
_llm_skip_until: dict[int, float] = {}
# Phase 4（参照用要約）専用。他フェーズの失敗と互いに止め合わない。
_reference_skip_until: dict[int, float] = {}
# 検証に落ち続ける記事で Phase 4 が先頭に張り付かないよう、失敗のたびにバックオフを倍にする。
_reference_failures: dict[int, int] = {}
_REFERENCE_MAX_SKIP = 86400  # バックオフの上限（秒）= 1 日。入力が使えない記事にも使う
_SQL_WHITESPACE = " \t\r\n"  # SQLite の trim は既定だと半角スペースしか落とさない
# Phase 5（見出し用の判断 1 行と話題の束）専用。他フェーズの失敗と互いに止め合わない。
_gist_skip_until: dict[int, float] = {}
# 検証に落ち続ける記事（gist が長すぎる・タイトルと同じ等）が 5 分ごとに LLM を呼び続けないよう、
# 失敗のたびにバックオフを倍にする（Phase 4 と同じ。成功したら消す）
_gist_failures: dict[int, int] = {}
_GIST_MAX_SKIP = 86400  # バックオフの上限（秒）= 1 日
# 話題の束の候補にする範囲。記事自身の公開日時の前後この時間内に、所属記事がある話題だけを候補にする
_STORY_WINDOW_HOURS = 72
_MAX_STORY_CANDIDATES = 30
_STORY_SAMPLE_TITLES = 3
_OTHER_GENRE = "other"  # genres に行を持たない予約キー。NULL（未分類）と同じ束の範囲として扱う
# 複数の Phase 1 ループが同じ記事を同時に取得しないための in-flight リスト。
_phase1_in_flight: list[int] = []


async def _extract_one() -> bool:
    """Phase 0: auto-extract full content for articles with short/truncated summaries.

    Runs independently of LLM availability (pure HTTP + trafilatura).
    """
    from app.database import async_session
    from app.models import Article
    from app.services.content_extractor import extract_content

    now = time.monotonic()
    skip_ids = [aid for aid, until in _extract_skip_until.items() if until > now]

    async with async_session() as session:
        stmt = (
            select(Article)
            .where(
                Article.content.is_(None),
                func.coalesce(func.length(Article.summary), 0) < _SHORT_CONTENT_THRESHOLD,
                # 永続失敗 (not_found / forbidden) と ユーザー skipped 指定は対象外。
                # null = 未試行, "error" = 一時的障害 (_extract_skip_until で 5 分 backoff)
                Article.extract_status.is_(None) | (Article.extract_status == "error"),
            )
            .order_by(Article.is_saved.desc(), Article.is_read.asc(), Article.published_at.desc())
        )
        if skip_ids:
            stmt = stmt.where(Article.id.not_in(skip_ids))
        stmt = stmt.limit(1)
        article = (await session.execute(stmt)).scalars().first()
        if not article:
            return False
        article_id = article.id
        url = article.url

    content, status = await extract_content(url)

    async with async_session() as session:
        article = await session.get(Article, article_id)
        if not article:
            return True
        article.extract_attempts = (article.extract_attempts or 0) + 1
        if content:
            article.content = content
            article.extract_status = None
            logger.debug("Auto-extracted content for article %d", article_id)
        elif status == "error":
            # 一時的障害: UI 表示用に "error" を記録しつつ、5 分 backoff で再試行。
            article.extract_status = "error"
            _extract_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
        elif status is None:
            # HTTP 200 だが trafilatura が空を返したケース（JS-heavy SPA / PDF など）。
            # 同じ URL を何度叩いても結果は同じなので恒久失敗扱いにして
            # Phase 1 の RSS summary フォールバックへ回す。
            article.extract_status = "empty"
        else:
            # not_found / forbidden は恒久失敗 → WHERE で以後除外される
            article.extract_status = status
        await session.commit()

    return True


async def _process_phase1_one() -> bool:
    """Phase 1: summary + tags for one article needing both (combined LLM call).

    Runs on the task_queue "bulk" lane, safe to call concurrently from multiple
    loops — an article is added to _phase1_in_flight before the first await so
    two concurrent loops never claim the same one.
    """
    import json as _json

    from app.ai.processor import summarize_and_tag
    from app.ai.task_queue import PRIORITY_BACKGROUND
    from app.database import async_session
    from app.models import Article, Tag
    from app.services.genre_classifier import classify, load_rules

    now = time.monotonic()
    skip_ids = [aid for aid, until in _llm_skip_until.items() if until > now]
    skip_ids += _phase1_in_flight

    async with async_session() as session:
        existing_names = list((await session.execute(select(Tag.name))).scalars())

        # 候補:
        #   a) 本文取得済み (content IS NOT NULL)
        #   b) 恒久抽出失敗 (not_found / forbidden / skipped / empty)
        #   c) 未抽出 (extract_status IS NULL) だが RSS summary がある
        #      → Phase 0 は summary >= 100 を対象外にするので、RSS summary だけの記事は
        #        ここで処理しないと永遠にスタックする。
        # extract_status = "error" は一時的障害なので Phase 0 再試行まで除外。
        stmt = (
            select(Article)
            .where(
                Article.ai_summary.is_(None),
                (Article.content.isnot(None))
                | (Article.extract_status.in_(["not_found", "forbidden", "skipped", "empty"]))
                | (
                    Article.extract_status.is_(None)
                    & Article.content.is_(None)
                    & Article.summary.isnot(None)
                ),
            )
            .order_by(Article.is_saved.desc(), Article.is_read.asc(), Article.published_at.desc())
        )
        if skip_ids:
            stmt = stmt.where(Article.id.not_in(skip_ids))
        stmt = stmt.limit(1)
        article = (await session.execute(stmt)).scalars().first()
        if not article:
            return False
        article_id = article.id
        title = article.title
        text = article.content or article.summary or ""

    _phase1_in_flight.append(article_id)
    try:
        try:
            summary, pairs = await summarize_and_tag(
                title, text, existing_tags=existing_names, priority=PRIORITY_BACKGROUND, lane="bulk"
            )
        except Exception as e:
            logger.warning("LLM call failed (phase 1, article %d): %s", article_id, e)
            _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
            return True

        if not summary and not pairs:
            # LLM unavailable or model returned nothing parseable
            _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
            return True

        async with async_session() as session:
            article = await session.get(Article, article_id)
            if not article:
                return True
            if summary:
                article.ai_summary = summary
            if pairs:
                tags = [en for en, _ja in pairs]
                article.tag_suggestions = _json.dumps(tags)
                # tag_suggestions と同じトランザクション・同じタグ列で genre も決める
                rules = await load_rules(session)
                article.genre = classify(tags, rules)
            # summary succeeded but no tags: leave tag_suggestions unset,
            # Phase 2 will backfill it later
            await session.commit()

        logger.debug("Phase1 processed article %d: %s", article_id, title[:50])
        return True
    finally:
        _phase1_in_flight.remove(article_id)


async def _process_phase2_one() -> bool:
    """Phase 2: backfill tags for articles that already have a summary.

    Runs on the task_queue "reserved" lane, shared with foreground calls.
    """
    import json as _json

    from app.ai.processor import summarize_and_tag
    from app.ai.task_queue import PRIORITY_BACKGROUND
    from app.database import async_session
    from app.models import Article, Tag
    from app.services.genre_classifier import classify, load_rules

    now = time.monotonic()
    skip_ids = [aid for aid, until in _llm_skip_until.items() if until > now]

    async with async_session() as session:
        existing_names = list((await session.execute(select(Tag.name))).scalars())
        stmt = select(Article).where(
            Article.ai_summary.isnot(None), Article.tag_suggestions.is_(None)
        )
        if skip_ids:
            stmt = stmt.where(Article.id.not_in(skip_ids))
        stmt = stmt.order_by(Article.is_saved.desc(), Article.published_at.desc()).limit(1)
        article = (await session.execute(stmt)).scalars().first()
        if not article:
            return False
        article_id = article.id
        title = article.title
        # Use existing summary as context so combined call improves accuracy
        text = article.ai_summary or article.content or article.summary or ""

    try:
        # Combined call is reused here too — never overwrites the existing summary.
        _, pairs = await summarize_and_tag(
            title, text, existing_tags=existing_names, priority=PRIORITY_BACKGROUND, lane="reserved"
        )
    except Exception as e:
        logger.warning("LLM call failed (phase 2, article %d): %s", article_id, e)
        _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
        return True

    if not pairs:
        _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
        return True

    async with async_session() as session:
        article = await session.get(Article, article_id)
        if not article:
            return True
        tags = [en for en, _ja in pairs]
        article.tag_suggestions = _json.dumps(tags)
        # tag_suggestions と同じトランザクション・同じタグ列で genre も決める
        rules = await load_rules(session)
        article.genre = classify(tags, rules)
        await session.commit()

    logger.debug("Phase2 processed article %d: %s", article_id, title[:50])
    return True


async def _process_phase3_one() -> bool:
    """Phase 3: pre-generate chat question suggestions for one summarized article.

    Runs on the "bulk" lane at PRIORITY_IDLE, so it only consumes capacity that
    Phase 1 is not asking for. Ordering puts unread first (chat is opened on
    articles the user has not read yet), then saved, then newest.
    """
    import json as _json

    from app.ai.question_suggester import suggest_questions
    from app.ai.task_queue import PRIORITY_IDLE
    from app.database import async_session
    from app.models import Article

    now = time.monotonic()
    skip_ids = [aid for aid, until in _llm_skip_until.items() if until > now]

    async with async_session() as session:
        stmt = select(Article).where(
            Article.ai_summary.isnot(None), Article.chat_suggestions.is_(None)
        )
        if skip_ids:
            stmt = stmt.where(Article.id.not_in(skip_ids))
        stmt = stmt.order_by(
            Article.is_read.asc(), Article.is_saved.desc(), Article.published_at.desc()
        ).limit(1)
        article = (await session.execute(stmt)).scalars().first()
        if not article:
            return False
        article_id = article.id
        title = article.title
        text = article.content or article.ai_summary or article.summary or ""

    try:
        questions = await suggest_questions(
            title, text, priority=PRIORITY_IDLE, lane="bulk"
        )
    except Exception as e:
        logger.warning("LLM call failed (phase 3, article %d): %s", article_id, e)
        _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
        return True

    if not questions:
        # 空を保存すると「生成済み」と区別できなくなるので書かずに backoff する。
        # UI 側は候補が空のあいだ「質問候補を生成」ボタンを出したままにする。
        _llm_skip_until[article_id] = time.monotonic() + _SKIP_DURATION
        return True

    async with async_session() as session:
        article = await session.get(Article, article_id)
        if not article:
            return True
        article.chat_suggestions = _json.dumps(questions, ensure_ascii=False)
        await session.commit()

    logger.debug("Phase3 processed article %d: %s", article_id, title[:50])
    return True


def _back_off_reference(article_id: int) -> None:
    """失敗した記事を _SKIP_DURATION から倍々で（上限 _REFERENCE_MAX_SKIP）飛ばす。"""
    failures = _reference_failures.get(article_id, 0) + 1
    _reference_failures[article_id] = failures
    delay = min(_SKIP_DURATION * 2 ** (failures - 1), _REFERENCE_MAX_SKIP)
    _reference_skip_until[article_id] = time.monotonic() + delay


async def _process_phase4_one() -> bool:
    """Phase 4: Saved 記事の参照用要約（kioku が引くための要約）を 1 件作る。

    対象の順（すべて Saved のみ。新しく Saved にした記事から先）:
      1. reference_summary が未生成
      2. 抜粋由来（excerpt）で作ったが、本文が取れるようになった記事
      3. プロンプトの版が古い記事（モデル名の違いだけでは作り直さない）
    入力は本文（extract_status が NULL のとき）か、なければフィードの抜粋。どちらも空なら対象外。
    """
    from app.ai.reference_summarizer import (
        current_version_suffix,
        generate_reference_summary,
        reference_version,
    )
    from app.ai.summary_rules import html_to_text
    from app.ai.task_queue import PRIORITY_BACKGROUND
    from app.config import settings
    from app.database import async_session
    from app.models import Article

    now = time.monotonic()
    skip_ids = [aid for aid, until in _reference_skip_until.items() if until > now]

    has_content = and_(
        Article.extract_status.is_(None),
        Article.content.isnot(None),
        func.trim(Article.content, _SQL_WHITESPACE) != "",
    )
    has_excerpt = and_(
        Article.summary.isnot(None), func.trim(Article.summary, _SQL_WHITESPACE) != ""
    )
    stages = (
        Article.reference_summary.is_(None),
        and_(Article.reference_basis == "excerpt", has_content),
        and_(
            Article.reference_summary.isnot(None),
            or_(
                Article.reference_summary_version.is_(None),
                Article.reference_summary_version.not_like(f"%{current_version_suffix()}"),
            ),
        ),
    )

    async with async_session() as session:
        article = None
        for stage in stages:
            stmt = select(Article).where(
                Article.is_saved.is_(True), stage, or_(has_content, has_excerpt)
            )
            if skip_ids:
                stmt = stmt.where(Article.id.not_in(skip_ids))
            stmt = stmt.order_by(Article.saved_at.desc()).limit(1)
            article = (await session.execute(stmt)).scalars().first()
            if article:
                break
        if not article:
            return False
        article_id = article.id
        title = article.title
        published_at = article.published_at
        # SQL 側は「空白だけ」までしか弾けない。タグだけの本文（<p></p> や <img> のみ）は
        # HTML を除いたあとで空になるので、ここで判定してタイトルだけの要約を作らない。
        content_text = (
            html_to_text(article.content or "") if article.extract_status is None else ""
        )
        excerpt_text = html_to_text(article.summary or "")
        if content_text:
            basis, text = "content", article.content
        elif excerpt_text:
            basis, text = "excerpt", article.summary
        else:
            _reference_skip_until[article.id] = time.monotonic() + _REFERENCE_MAX_SKIP
            return True

    try:
        reference = await generate_reference_summary(
            title, text, published_at, priority=PRIORITY_BACKGROUND, lane="reserved"
        )
    except Exception as e:
        logger.warning("LLM call failed (phase 4, article %d): %s", article_id, e)
        _back_off_reference(article_id)
        return True

    if not reference:
        _back_off_reference(article_id)
        return True

    async with async_session() as session:
        article = await session.get(Article, article_id)
        # 生成中に消えた・Saved を外された記事には書かない
        if not article or not article.is_saved:
            return True
        # 記事 1 件につき UPDATE は 1 回（4 列まとめて。FTS トリガーが本文を再インデックスするため）
        article.reference_summary = reference
        article.reference_summary_at = datetime.now(timezone.utc).isoformat()
        article.reference_summary_version = reference_version(settings.llm_model)
        article.reference_basis = basis
        await session.commit()
    _reference_failures.pop(article_id, None)

    logger.debug("Phase4 processed article %d: %s", article_id, title[:50])
    return True


def _back_off_gist(article_id: int) -> None:
    """失敗した記事を _SKIP_DURATION から倍々で（上限 _GIST_MAX_SKIP）飛ばす。"""
    failures = _gist_failures.get(article_id, 0) + 1
    _gist_failures[article_id] = failures
    delay = min(_SKIP_DURATION * 2 ** (failures - 1), _GIST_MAX_SKIP)
    _gist_skip_until[article_id] = time.monotonic() + delay


async def _story_candidates(
    session, genre: str | None, around: datetime
) -> list:
    """束の候補（同じ親ジャンルで、around の前後 _STORY_WINDOW_HOURS 以内に所属記事がある話題）。

    候補は所属記事の「現在の」ジャンルから引く（stories.genre は作成時の参考値）ので、
    reclassify_all でジャンルが変わっても話題が見えなくならない。親ジャンルで比べるのは、
    同じ出来事が兄弟の子ジャンル（ai_llm と ai_claude など）に分かれても束ねるため。
    """
    from app.ai.gist_writer import StoryCandidate
    from app.models import Article, Genre, Story
    from app.services.genre_scope import genre_keys

    include_null = False
    if genre is None or genre == _OTHER_GENRE:
        keys = [_OTHER_GENRE]
        include_null = True
    else:
        row = (
            await session.execute(select(Genre.parent_id).where(Genre.key == genre))
        ).first()
        top_key = genre
        if row is not None and row[0] is not None:
            parent_key = (
                await session.execute(select(Genre.key).where(Genre.id == row[0]))
            ).scalar_one_or_none()
            top_key = parent_key or genre
        keys = await genre_keys(session, top_key)

    member_time = func.coalesce(Article.published_at, Article.fetched_at)
    low = (around - timedelta(hours=_STORY_WINDOW_HOURS)).isoformat()
    high = (around + timedelta(hours=_STORY_WINDOW_HOURS)).isoformat()
    genre_cond = Article.genre.in_(keys)
    if include_null:
        genre_cond = or_(genre_cond, Article.genre.is_(None))
    latest = func.max(member_time).label("latest")
    stories = (
        await session.execute(
            select(Story.id, Story.label, latest)
            .join(Article, Article.story_id == Story.id)
            .where(genre_cond, member_time >= low, member_time <= high)
            .group_by(Story.id, Story.label)
            .order_by(latest.desc())
            .limit(_MAX_STORY_CANDIDATES)
        )
    ).all()

    candidates = []
    for story_id, label, _latest in stories:
        titles = (
            await session.execute(
                select(Article.title)
                .where(Article.story_id == story_id)
                .order_by(member_time.desc())
                .limit(_STORY_SAMPLE_TITLES)
            )
        ).scalars().all()
        candidates.append(StoryCandidate(id=story_id, label=label, titles=list(titles)))
    return candidates


def _article_time(published_at: str | None, fetched_at: str | None) -> datetime:
    """束の候補の範囲の中心にする時刻。パースできなければ現在。"""
    for value in (published_at, fetched_at):
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


async def _process_phase5_one() -> bool:
    """Phase 5: 未読・要約済みの記事 1 件に、見出し用の判断 1 行と話題の束を付ける。

    LLM 呼び出しは 1 件ずつ（ループも 1 本）。並べると「新しい話題」を同じ出来事で
    二重に作ってしまうため。結果は一度書いたら作り直さない（束が組み替わらないように）。
    """
    from app.ai.gist_writer import GIST_PROMPT_VERSION, write_gist
    from app.ai.task_queue import PRIORITY_BACKGROUND
    from app.database import async_session
    from app.models import Article, Story
    from app.services.feed_digest import DIGEST_GUID_PREFIX

    now = time.monotonic()
    skip_ids = [aid for aid, until in _gist_skip_until.items() if until > now]

    async with async_session() as session:
        # 本文（content）は読まない。必要な列だけ取る
        stmt = select(
            Article.id,
            Article.title,
            Article.ai_summary,
            Article.genre,
            Article.published_at,
            Article.fetched_at,
        ).where(
            Article.ai_summary.isnot(None),
            Article.ai_summary != "",
            # ジャンルはタグ候補から決まる。Phase 1 が要約だけ書いてタグを書けなかった記事は、
            # Phase 2 のタグ付けを待つ（束は組み替えないので、ジャンル未決のまま束ねない）
            Article.tag_suggestions.isnot(None),
            Article.gist.is_(None),
            # まとめ表示フィードのまとめ記事はリンクの一覧なので、1 行も束も意味がない
            ~Article.guid.startswith(DIGEST_GUID_PREFIX),
            Article.is_read.is_(False),
            Article.dismissed_at.is_(None),
        )
        if skip_ids:
            stmt = stmt.where(Article.id.not_in(skip_ids))
        row = (
            await session.execute(
                stmt.order_by(Article.published_at.desc(), Article.id.desc()).limit(1)
            )
        ).first()
        if row is None:
            return False
        article_id, title, ai_summary, genre, published_at, fetched_at = row
        around = _article_time(published_at, fetched_at)
        candidates = await _story_candidates(session, genre, around)

    try:
        result = await write_gist(
            title, ai_summary, candidates, priority=PRIORITY_BACKGROUND, lane="bulk"
        )
    except Exception as e:
        logger.warning("LLM call failed (phase 5, article %d): %s", article_id, e)
        _back_off_gist(article_id)
        return True

    if result is None:
        _back_off_gist(article_id)
        return True
    _gist_failures.pop(article_id, None)

    article_time = around.isoformat()
    async with async_session() as session:
        article = await session.get(Article, article_id)
        if article is None:
            # LLM の実行中に削除された。話題だけ作って孤児にしない
            return True
        story_id = result.story_id
        if result.new_label is not None:
            story = Story(label=result.new_label, genre=genre, last_article_at=article_time)
            session.add(story)
            await session.flush()
            story_id = story.id
        elif story_id is not None:
            story = await session.get(Story, story_id)
            if story is None:
                story_id = None
            elif story.last_article_at is None or article_time > story.last_article_at:
                story.last_article_at = article_time
        # 1 記事 1 UPDATE（articles の UPDATE は FTS トリガーで本文が再索引されるため高い）
        article.gist = result.gist
        article.story_id = story_id
        article.gist_version = GIST_PROMPT_VERSION
        await session.commit()

    logger.debug("Phase5 processed article %d: %s", article_id, title[:50])
    return True


async def _extract_loop() -> None:
    """Phase 0: content extraction. LLM-independent, runs on its own."""
    while True:
        try:
            if not await _extract_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (extract) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


async def _phase1_loop() -> None:
    from app.ai.llm_client import is_available

    while True:
        try:
            if not await is_available():
                await asyncio.sleep(_SLEEP_IDLE * 3)
                continue
            if not await _process_phase1_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (phase1) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


async def _phase2_loop() -> None:
    from app.ai.llm_client import is_available

    while True:
        try:
            if not await is_available():
                await asyncio.sleep(_SLEEP_IDLE * 3)
                continue
            if not await _process_phase2_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (phase2) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


async def _phase3_loop() -> None:
    from app.ai.llm_client import is_available

    while True:
        try:
            if not await is_available():
                await asyncio.sleep(_SLEEP_IDLE * 3)
                continue
            if not await _process_phase3_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (phase3) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


async def _phase4_loop() -> None:
    from app.ai.llm_client import is_available

    while True:
        try:
            if not await is_available():
                await asyncio.sleep(_SLEEP_IDLE * 3)
                continue
            if not await _process_phase4_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (phase4) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


async def _phase5_loop() -> None:
    from app.ai.llm_client import is_available

    while True:
        try:
            if not await is_available():
                await asyncio.sleep(_SLEEP_IDLE * 3)
                continue
            if not await _process_phase5_one():
                await asyncio.sleep(_SLEEP_IDLE)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Background processor (phase5) unexpected error: %s", e)
            await asyncio.sleep(_SLEEP_IDLE)


def start() -> None:
    global _processor_tasks
    loop = asyncio.get_event_loop()
    _processor_tasks = [
        loop.create_task(_extract_loop(), name="background-processor-extract"),
        *(
            loop.create_task(_phase1_loop(), name=f"background-processor-phase1-{i}")
            for i in range(_PHASE1_WORKERS)
        ),
        loop.create_task(_phase2_loop(), name="background-processor-phase2"),
        loop.create_task(_phase3_loop(), name="background-processor-phase3"),
        loop.create_task(_phase4_loop(), name="background-processor-phase4"),
        loop.create_task(_phase5_loop(), name="background-processor-phase5"),
    ]
    logger.info("Background AI processor started (%d tasks)", len(_processor_tasks))


async def stop() -> None:
    global _processor_tasks
    tasks = [task for task in _processor_tasks if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=_STOP_TIMEOUT
            )
        except (TimeoutError, asyncio.TimeoutError):
            logger.warning(
                "Background AI processor did not stop within %.1fs", _STOP_TIMEOUT
            )
    _processor_tasks = []
    logger.info("Background AI processor stopped")


def is_running() -> bool:
    return any(not task.done() for task in _processor_tasks)
