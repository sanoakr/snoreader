"""FastAPI application entry point."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.database import async_session, engine
from app.models import Article, Base
from app.ai import task_queue
from app.routers import articles, exclude_patterns, exports, feeds, genres, imports, opml, tags
from app.services.background_processor import start as start_bg_processor
from app.services.background_processor import stop as stop_bg_processor
from app.services.deduplicator import normalize_url
from app.services.scheduler import start_scheduler, stop_scheduler

logger = logging.getLogger(__name__)

# trigram トークナイザは CJK の部分一致検索に対応する（unicode61 では空白で
# 区切られない日本語が 1 トークン化されてしまい部分一致できない）
FTS_TOKENIZER = "trigram"

FTS_SETUP = f"""
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    title, summary, content,
    content='articles',
    content_rowid='id',
    tokenize='{FTS_TOKENIZER}'
);
"""

FTS_TRIGGER_NAMES = ("articles_fts_ai", "articles_fts_au", "articles_fts_ad")

FTS_TRIGGERS = [
    """CREATE TRIGGER IF NOT EXISTS articles_fts_ai AFTER INSERT ON articles BEGIN
        INSERT INTO articles_fts(rowid, title, summary, content)
        VALUES (new.id, new.title, new.summary, new.content);
    END;""",
    """CREATE TRIGGER IF NOT EXISTS articles_fts_au AFTER UPDATE ON articles BEGIN
        INSERT INTO articles_fts(articles_fts, rowid, title, summary, content)
        VALUES ('delete', old.id, old.title, old.summary, old.content);
        INSERT INTO articles_fts(rowid, title, summary, content)
        VALUES (new.id, new.title, new.summary, new.content);
    END;""",
    """CREATE TRIGGER IF NOT EXISTS articles_fts_ad AFTER DELETE ON articles BEGIN
        INSERT INTO articles_fts(articles_fts, rowid, title, summary, content)
        VALUES ('delete', old.id, old.title, old.summary, old.content);
    END;""",
]


async def _backfill_normalized_urls() -> None:
    """既存記事のうち normalized_url 未設定のものを埋める（新規カラム追加時のみ実質処理あり）。"""
    from sqlalchemy import select, update

    async with async_session() as session:
        rows = (
            await session.execute(
                select(Article.id, Article.url).where(Article.normalized_url.is_(None))
            )
        ).all()
        updates = [{"id": aid, "normalized_url": normalize_url(url)} for aid, url in rows]
        for i in range(0, len(updates), 1000):
            await session.execute(update(Article), updates[i : i + 1000])
        if updates:
            await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        # 既存 DB に追加カラムがなければ ALTER TABLE で足す（create_all は追加しないため）
        col_rows = await conn.execute(text("PRAGMA table_info(articles)"))
        existing_article_cols = {row[1] for row in col_rows.fetchall()}
        if "extract_status" not in existing_article_cols:
            await conn.execute(text("ALTER TABLE articles ADD COLUMN extract_status TEXT"))
        if "extract_attempts" not in existing_article_cols:
            await conn.execute(
                text("ALTER TABLE articles ADD COLUMN extract_attempts INTEGER DEFAULT 0")
            )
        if "normalized_url" not in existing_article_cols:
            await conn.execute(text("ALTER TABLE articles ADD COLUMN normalized_url TEXT"))
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_articles_normalized_url "
                "ON articles(normalized_url)"
            )
        )
        if "genre" not in existing_article_cols:
            await conn.execute(text("ALTER TABLE articles ADD COLUMN genre TEXT"))
        if "dismissed_at" not in existing_article_cols:
            await conn.execute(text("ALTER TABLE articles ADD COLUMN dismissed_at TEXT"))
        if "chat_suggestions" not in existing_article_cols:
            await conn.execute(text("ALTER TABLE articles ADD COLUMN chat_suggestions TEXT"))
        for reference_col in (
            "reference_summary",
            "reference_summary_at",
            "reference_summary_version",
            "reference_basis",
        ):
            if reference_col not in existing_article_cols:
                await conn.execute(
                    text(f"ALTER TABLE articles ADD COLUMN {reference_col} TEXT")
                )
        for gist_col, gist_decl in (
            ("gist", "TEXT"),
            ("story_id", "INTEGER REFERENCES stories(id) ON DELETE SET NULL"),
            ("gist_version", "TEXT"),
        ):
            if gist_col not in existing_article_cols:
                await conn.execute(
                    text(f"ALTER TABLE articles ADD COLUMN {gist_col} {gist_decl}")
                )
        await conn.execute(
            text("CREATE INDEX IF NOT EXISTS idx_articles_story_id ON articles(story_id)")
        )
        await conn.execute(
            text("CREATE INDEX IF NOT EXISTS idx_articles_genre ON articles(genre)")
        )

        # feeds のまとめ表示設定（digest_items は create_all が作る）
        feed_col_rows = await conn.execute(text("PRAGMA table_info(feeds)"))
        existing_feed_cols = {row[1] for row in feed_col_rows.fetchall()}
        if "digest_interval_hours" not in existing_feed_cols:
            await conn.execute(text("ALTER TABLE feeds ADD COLUMN digest_interval_hours INTEGER"))

        # genres の親子階層（create_all は既存テーブルに列を足さない）
        genre_col_rows = await conn.execute(text("PRAGMA table_info(genres)"))
        existing_genre_cols = {row[1] for row in genre_col_rows.fetchall()}
        if "parent_id" not in existing_genre_cols:
            await conn.execute(text("ALTER TABLE genres ADD COLUMN parent_id INTEGER"))

        # 既存 FTS テーブルが古いトークナイザのまま残っていれば作り直す
        existing = await conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='articles_fts'")
        )
        existing_sql = (existing.scalar() or "").lower()
        needs_rebuild = False
        if existing_sql and FTS_TOKENIZER not in existing_sql:
            for trigger_name in FTS_TRIGGER_NAMES:
                await conn.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name}"))
            await conn.execute(text("DROP TABLE IF EXISTS articles_fts"))
            needs_rebuild = True
        elif not existing_sql:
            needs_rebuild = True

        await conn.execute(text(FTS_SETUP))
        for trigger_sql in FTS_TRIGGERS:
            await conn.execute(text(trigger_sql))

        if needs_rebuild:
            # 既存 articles を新しいトークナイザで再インデックス化
            await conn.execute(
                text("INSERT INTO articles_fts(articles_fts) VALUES('rebuild')")
            )

    # ジャンル定義のシードは genre のバックフィルより必ず先に実行する。
    # 逆順だと空のルールで全件が genre="other" に確定し、
    # 「genre IS NULL」を条件とする以後のバックフィルで二度と拾えなくなる
    from app.services.genre_seed import seed_genres

    async with async_session() as session:
        created = await seed_genres(session)
        if created:
            await session.commit()
            logger.info("Seeded %d genres", created)

    # 未分類の記事にジャンルを埋める（シードの後でなければならない）
    from app.services.genre_classifier import reclassify_all

    async with async_session() as session:
        filled = await reclassify_all(session)
        if filled:
            await session.commit()
            logger.info("Backfilled genre for %d articles", filled)

    await _backfill_normalized_urls()

    task_queue.start()
    start_scheduler()
    start_bg_processor()
    yield
    await stop_bg_processor()
    stop_scheduler()
    await task_queue.stop()


app = FastAPI(title="SnoReader", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(feeds.router, prefix="/api")
app.include_router(articles.router, prefix="/api")
app.include_router(tags.router, prefix="/api")
app.include_router(opml.router, prefix="/api")
app.include_router(imports.router, prefix="/api")
app.include_router(exports.router, prefix="/api")
app.include_router(exclude_patterns.router, prefix="/api")
app.include_router(genres.router, prefix="/api")

# Serve frontend build in production (when frontend/dist exists)
_frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _frontend_dist.is_dir():
    from starlette.responses import FileResponse
    from starlette.staticfiles import StaticFiles

    _assets_dir = _frontend_dist / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="static-assets")

    @app.get("/{path:path}")
    async def spa(path: str):
        file_path = (_frontend_dist / path).resolve()
        if file_path.is_file() and str(file_path).startswith(str(_frontend_dist.resolve())):
            return FileResponse(file_path)
        return FileResponse(_frontend_dist / "index.html")
