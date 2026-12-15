"""gist / story 系の列と stories 表が、旧スキーマの既存 DB にも足されること。"""

from __future__ import annotations

import importlib
import re
import sqlite3
from pathlib import Path

import pytest

GIST_COLUMNS = ("gist", "story_id", "gist_version")


def _article_columns(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {row[1] for row in con.execute("PRAGMA table_info(articles)")}
    finally:
        con.close()


def _tables(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


@pytest.mark.asyncio
async def test_lifespan_adds_gist_columns_to_existing_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SNOREADER_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")

    from app import config as config_module

    config_module.settings = config_module.Settings()  # type: ignore[assignment]

    async def _run_lifespan() -> None:
        from app import database as database_module

        importlib.reload(database_module)
        from app import main as main_module

        importlib.reload(main_module)
        async with main_module.lifespan(main_module.app):
            pass
        await database_module.engine.dispose()

    # 現行スキーマの DB を作り、その articles の CREATE 文から gist 系の列と外部キー制約を
    # 取り除いた旧スキーマを、別の DB に articles だけ作る。
    # （SQLite は外部キー制約に使われている列を DROP COLUMN できないため、列を落とす方式は使えない）
    await _run_lifespan()
    con = sqlite3.connect(db_path)
    try:
        (create_sql,) = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='articles'"
        ).fetchone()
    finally:
        con.close()
    old_sql = re.sub(r",\s*(gist|story_id|gist_version)\s+[^,\n]+", "", create_sql)
    old_sql = re.sub(r",\s*FOREIGN KEY\(story_id\)[^,\n]*", "", old_sql)
    old_path = tmp_path / "old.db"
    con = sqlite3.connect(old_path)
    try:
        con.execute(old_sql)
        con.commit()
    finally:
        con.close()
    assert not set(GIST_COLUMNS) & _article_columns(old_path)

    # 旧スキーマの DB に対して lifespan が列と stories 表を足すこと
    monkeypatch.setenv("SNOREADER_DATABASE_URL", f"sqlite+aiosqlite:///{old_path}")
    config_module.settings = config_module.Settings()  # type: ignore[assignment]
    await _run_lifespan()
    assert set(GIST_COLUMNS) <= _article_columns(old_path)
    assert "stories" in _tables(old_path)
