# Feed Digest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** For feeds the owner designates, fold each closed 6-hour window's items into one article containing a list of linked titles, and never show a folded item again.

**Architecture:** A per-feed `digest_interval_hours` setting diverts that feed's new entries from `articles` into a small `digest_items` staging table (whose primary key also remembers folded items so hourly re-fetches cannot resurrect them). `fetch_all_feeds()` then calls `build_digests()`, which inserts one ordinary `Article` per closed JST-aligned window and marks the items folded. The digest article is pre-filled so none of the background LLM phases select it.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, SQLite; React 19 + TanStack Query + TypeScript.

**Spec:** `docs/superpowers/specs/2026-11-30-feed-digest-design.md`

## Global Constraints

- Branch `feat/feed-digest` (already created, spec committed). Never commit to `main`; follow `AGENTS.md` (PR → `--no-ff` merge → version → tag → READMEs → push → restart LaunchAgent). Commit messages and PR text in English, Conventional Commits, no AI attribution lines.
- Default window 6 hours; allowed lengths divide 24: `{1, 2, 3, 4, 6, 8, 12, 24}`; anything else is HTTP 422.
- Windows are aligned to JST (UTC+9), based on `fetched_at`, never `published_at`. Only windows with end ≤ now are digested. Empty windows create nothing.
- Digest `Article`: `guid = "digest:<feed_id>:<window_start UTC ISO>"` (`:2`, `:3`, … if that guid exists), `extract_status = None`, `content` set, `ai_summary` = `"N 件のまとめ"`, `tag_suggestions = "[]"`, `chat_suggestions = "[]"`. Never edited after creation.
- No LLM calls in this feature; tests need no LLM mock. Never let a test touch a live server or network.
- Every UPDATE on `articles` re-runs FTS triggers: this feature only INSERTs articles.
- Backend tests: `cd backend && .venv/bin/python -m pytest`. Frontend check: `cd frontend && npx tsc --noEmit`. Use `uv` for Python deps (none added).
- Version bump to `0.18.0` in `backend/pyproject.toml` and `frontend/package.json`, regenerate `backend/uv.lock` (`uv lock`) and `frontend/package-lock.json` (`npm install --package-lock-only`), tag `v0.18.0`.
- Run Bash commands one at a time (no long `&&` chains mixing push/merge/deploy); an earlier chained command was refused by the auto-mode classifier.

## Review Focus

- Re-fetch after folding: the same feed entry fetched again must not reappear as an article or in a second digest (Task 2 test).
- A day-stamped feed (all items share one midnight `published_at`) must still split into windows by `fetched_at` (Task 3 test).
- Straggler committed after its window was digested gets a new `:2` digest, not an edit of the first (Task 3 test).
- Digest article must not be selected by Phases 0–3 (Task 3 test calls each selector and asserts no LLM call).
- Turning the feed off: new items return to `articles`, staged unfolded items still get folded (Task 3 test).
- Deleting a digest feed deletes its `digest_items` (cascade) (Task 1 test).

---

### Task 1: Data model, migration, API field

**Files:**
- Modify: `backend/app/models.py` (add `Feed.digest_interval_hours`, new `DigestItem`)
- Modify: `backend/app/main.py` (lifespan migration, `feeds` section)
- Modify: `backend/app/schemas.py` (`FeedOut`, `FeedUpdate`)
- Modify: `backend/app/routers/feeds.py` (`update_feed`)
- Test: `backend/tests/test_feed_digest_setting.py`

**Interfaces:**
- Produces: `Feed.digest_interval_hours: Mapped[int | None]`; `class DigestItem` with columns `feed_id` (FK `feeds.id` ON DELETE CASCADE, PK part), `guid` (PK part), `url`, `title`, `published_at: str | None`, `fetched_at: str`, `digest_article_id: int | None`; `FeedOut.digest_interval_hours: int | None`; `PUT /api/feeds/{id}` accepting `{"digest_interval_hours": 6 | null}`; module constant `app.services.feed_digest.ALLOWED_DIGEST_HOURS` is defined in Task 3, so here validate with a local `_ALLOWED_DIGEST_HOURS = {1, 2, 3, 4, 6, 8, 12, 24}` in `schemas.py` via a pydantic validator and have Task 3 import it from there.

- [ ] **Step 1: Write failing tests** in `test_feed_digest_setting.py` (copy the `client` fixture from `tests/test_patch_feed_title.py`; create feeds through `async_session` as `tests/test_source_coverage.py::_make_feed` does):
  - `test_put_sets_and_clears_digest_interval`: PUT `{"digest_interval_hours": 6}` → 200 and body `digest_interval_hours == 6`; then PUT `{"digest_interval_hours": null}` → body `None`; then PUT `{"title": "x"}` alone leaves it unchanged (set it to 6 first, assert still 6).
  - `test_put_rejects_window_that_does_not_divide_a_day`: parametrize `[0, 5, 7, 25, -1]` → 422.
  - `test_feed_list_includes_digest_interval`: `GET /api/feeds` items contain `digest_interval_hours`.
  - `test_deleting_feed_deletes_its_digest_items`: insert a `DigestItem` for a feed, `DELETE /api/feeds/{id}` → 204, then `select(DigestItem)` is empty (needs `PRAGMA foreign_keys` which `database.py` already enforces).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_feed_digest_setting.py -v` → FAIL (missing column/model).
- [ ] **Step 3: Implement.** `DigestItem` in `models.py` with `__tablename__ = "digest_items"` and a composite primary key. In `main.py` lifespan, next to the `genres` migration, add the `feeds` migration: read `PRAGMA table_info(feeds)` and `ALTER TABLE feeds ADD COLUMN digest_interval_hours INTEGER` when missing (`create_all` creates `digest_items`). `FeedUpdate.digest_interval_hours: int | None = None` with a validator rejecting values outside `_ALLOWED_DIGEST_HOURS` unless `None`. In `update_feed`, apply it only when `"digest_interval_hours" in body.model_fields_set` (so an explicit `null` clears it and an omitted field is left alone).
- [ ] **Step 4: Run** the new tests and the full suite → PASS.
- [ ] **Step 5: Commit** `feat: add per-feed digest setting and staging table`.

### Task 2: Divert digest-feed entries into staging

**Files:**
- Modify: `backend/app/services/feed_fetcher.py` (`fetch_feed`, the per-entry loop)
- Test: `backend/tests/test_feed_digest_ingest.py`

**Interfaces:**
- Consumes: `Feed.digest_interval_hours`, `DigestItem` (Task 1).
- Produces: behaviour — for a feed with `digest_interval_hours` not `None`, each new entry is inserted into `digest_items` (`ON CONFLICT DO NOTHING` on `(feed_id, guid)`), not `articles`; `fetch_feed`'s return value counts newly staged items. Exclude patterns and the quote-feed host skip still apply first. An entry whose `(feed_id, guid)` already exists in `digest_items` (staged or folded) is not re-inserted.

- [ ] **Step 1: Write failing tests** (reuse the `_patch_http` / `_rss` / `_make_feed` helpers pattern from `tests/test_source_coverage.py`, copied into the new file):
  - `test_digest_feed_entries_go_to_staging_not_articles`: feed with `digest_interval_hours=6`, RSS with 2 entries → `fetch_feed` returns 2; `articles` for that feed empty; `digest_items` has 2 rows with `digest_article_id IS NULL`.
  - `test_non_digest_feed_unchanged`: feed with `digest_interval_hours=None` → entries land in `articles`, `digest_items` empty.
  - `test_refetching_a_folded_item_does_not_resurrect_it` (Review Focus 1): stage an item, set its `digest_article_id = 999` directly, fetch the same RSS again → returns 0, no `articles` row, row count in `digest_items` still 1.
  - `test_exclude_pattern_still_applies_to_digest_feed`: an excluded URL is in neither table.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the branch inside the existing loop in `fetch_feed`: after the exclude/skip checks, when `feed.digest_interval_hours is not None` do a `sqlite_upsert(DigestItem).values(feed_id, guid, url, title, published_at=_parse_date(entry), fetched_at=now).on_conflict_do_nothing(index_elements=["feed_id", "guid"])` and `continue` after counting; otherwise the current article path is untouched.
- [ ] **Step 4: Run** new tests and the full suite → PASS.
- [ ] **Step 5: Commit** `feat: stage digest-feed entries outside articles`.

### Task 3: Build digests and hook into the fetch cycle

**Files:**
- Create: `backend/app/services/feed_digest.py`
- Modify: `backend/app/services/feed_fetcher.py` (`fetch_all_feeds`, after the story-clustering block, before `cleanup_old_articles`)
- Test: `backend/tests/test_feed_digest_build.py`

**Interfaces:**
- Consumes: `DigestItem`, `Feed.digest_interval_hours`, `ALLOWED` set from `app.schemas._ALLOWED_DIGEST_HOURS`.
- Produces:
  - `def window_bounds(fetched_at: datetime, interval_hours: int) -> tuple[datetime, datetime]` — JST-aligned `[start, end)` containing `fetched_at`, both returned as aware UTC datetimes.
  - `async def build_digests(session: AsyncSession, now: datetime) -> int` — creates digest articles for every feed with unfolded `digest_items` whose window end ≤ `now`; returns the number of digest articles created; commits once per digest article (article insert + `digest_article_id` update on its items in the same transaction). Works for feeds whose `digest_interval_hours` is now `NULL` too (staged items from before it was switched off use the feed's last known interval — fall back to 6 when `NULL`).
  - `fetch_all_feeds()` calls it inside `try/except Exception: logger.exception(...)` with its own session, like the genre-split refresh.

- [ ] **Step 1: Write failing tests** (insert `Feed`/`DigestItem` rows directly; call `build_digests(session, now)` with explicit `now`):
  - `test_window_bounds_aligned_to_jst` (parametrize): with interval 6, UTC `2026-11-29T21:30` (= JST 11/30 06:30) → JST 06:00–12:00, i.e. UTC `2026-11-29T21:00` to `2026-11-30T03:00`; UTC `2026-11-29T14:59` (JST 23:59) → JST 18:00–24:00; interval 24 → JST calendar day.
  - `test_open_window_is_not_digested`: items fetched in the current window, `now` inside it → returns 0, items unfolded, no article.
  - `test_closed_window_becomes_one_article_with_linked_titles`: 3 items in a closed window → returns 1; one `Article` on that feed with `guid == "digest:<id>:<start ISO>"`, title containing the feed title and `3件`, `content` containing 3 `<a href="…">` links in `fetched_at` order, `published_at` equal to the window end; all 3 items have `digest_article_id == article.id`.
  - `test_html_in_titles_is_escaped`: title `<script>x</script>` appears escaped in `content`.
  - `test_windows_split_by_fetched_at_not_published_at` (Review Focus 2): 4 items with identical `published_at='2026-11-28T15:00:00+00:00'` but `fetched_at` in two different windows → 2 digests of 2 items each.
  - `test_empty_window_creates_nothing_and_rerun_is_idempotent`: second `build_digests` call with the same `now` returns 0 and creates no extra article.
  - `test_straggler_gets_suffixed_digest` (Review Focus 3): after digesting a window, insert one more unfolded item with `fetched_at` in that same window → next run creates guid ending `:2` and leaves the first article's `content` unchanged.
  - `test_digest_article_is_invisible_to_llm_phases` (Review Focus 4): after creating a digest, patch `app.ai.llm_client.chat_completion`, `app.ai.processor.summarize_and_tag` and `app.services.content_extractor.extract_content` to raise `AssertionError`, then `await` `_extract_one()`, `_process_phase1_one()`, `_process_phase2_one()`, `_process_phase3_one()` from `app.services.background_processor`; each returns `False` (nothing selected). Use a DB with only the digest article.
  - `test_feed_switched_off_still_folds_staged_items` (Review Focus 5): staged items for a feed whose `digest_interval_hours` was set to `None` are folded (interval 6); subsequent `fetch_feed` entries go to `articles` (covered by Task 2's non-digest test, assert only the folding here).
  - `test_fetch_all_feeds_survives_digest_failure`: monkeypatch `app.services.feed_digest.build_digests` to raise; `fetch_all_feeds()` (with `fetch_feed` patched to a no-op) completes without raising.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** `window_bounds` (convert to JST, floor the hour to a multiple of `interval_hours`, convert back to UTC) and `build_digests` per the Global Constraints: group unfolded items by `(feed_id, window start)`, skip windows whose end > `now`, build the HTML with `html.escape` on titles and URLs and `target="_blank" rel="noopener noreferrer"`, title format `"<feed.title or feed.url>（<M/D> HH:00–HH:00・N件）"` in JST, `url = feed.site_url or feed.url`, choose the guid by counting existing articles on that feed whose guid starts with the base guid. Wire into `fetch_all_feeds`.
- [ ] **Step 4: Run** new tests and the full suite → PASS.
- [ ] **Step 5: Commit** `feat: fold digest-feed windows into one linked-title article`.

### Task 4: Sidebar toggle (frontend)

**Files:**
- Modify: `frontend/src/types/index.ts` (`Feed.digest_interval_hours: number | null`)
- Modify: `frontend/src/api/client.ts` (new `updateFeed`)
- Modify: `frontend/src/hooks/useFeeds.ts` (new `useUpdateFeed`)
- Modify: `frontend/src/components/layout/FeedSidebar.tsx` (feed row hover buttons, between ↻ and ×)

**Interfaces:**
- Produces: `updateFeed(id: number, patch: { digest_interval_hours?: number | null; title?: string }): Promise<Feed>` (PUT `/feeds/{id}`); `useUpdateFeed()` mutation that invalidates `['feeds']` and `['articles']`.

- [ ] **Step 1: Implement** the types, API function and hook following `deleteFeed` / `useDeleteFeed`.
- [ ] **Step 2: Implement** the toggle button in the hover group: `📰` that is highlighted when `feed.digest_interval_hours != null`, `title` text `"まとめ表示: ON（6 時間ごと）。クリックで OFF"` / `"まとめ表示: OFF。クリックで 6 時間ごとのまとめにする"`, click sends `digest_interval_hours: feed.digest_interval_hours == null ? 6 : null`. When ON, show the 📰 persistently (not only on hover) so digest feeds are recognisable.
- [ ] **Step 3: Run** `cd frontend && npx tsc --noEmit` → no errors; `npm run lint` must report no new problems in the touched files (the repo has 24 pre-existing).
- [ ] **Step 4: Verify in the browser** (`make dev` or after deploy): toggle on a test feed, reload, state persists; articles list refreshes.
- [ ] **Step 5: Commit** `feat: add digest toggle to feed rows`.

### Task 5: Docs, release, deploy, enable on production feeds

**Files:**
- Modify: `README.md`, `README.ja.md` (Features line + a short "Feed digest" subsection under AI/feeds, plus the `models`/`services` tree line for `feed_digest.py`)
- Modify: `backend/pyproject.toml`, `frontend/package.json`, `backend/uv.lock`, `frontend/package-lock.json` (0.18.0)

- [ ] **Step 1: Write README sections** (English canonical, Japanese mirror): the setting, JST-aligned windows by fetch time, staging table and no-repeat guarantee, digest articles skip the LLM, Zero Wire is intentionally not digested.
- [ ] **Step 2: Run** full backend tests and `npx tsc --noEmit` → pass. Commit docs + version bump (`chore:`/`feat:` per AGENTS.md).
- [ ] **Step 3: Release** (one command at a time): `git push -u origin feat/feed-digest`; `gh pr create`; merge `--no-ff` into `main`; `git tag -a v0.18.0`; push `main` then the tag; delete the branch (local and remote).
- [ ] **Step 4: Deploy**: `make deploy`, then `launchctl kickstart -k "gui/$(id -u)/com.ccxa.snoreader"`; poll `http://localhost:8000/api/feeds` until 200; confirm the new PID and that `feeds` JSON now has `digest_interval_hours`.
- [ ] **Step 5: Enable on feeds 18 and 19** via `PUT /api/feeds/18` and `/19` with `{"digest_interval_hours": 6}` (the owner asked for these; leave feed 17, Zero Wire, off). After the next fetch cycle plus one closed window, confirm a digest article exists and `digest_items` has `digest_article_id` set; report the first digest's title and count.
